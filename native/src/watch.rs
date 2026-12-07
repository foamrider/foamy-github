//! `watch`: stream status after filesystem changes (inotify).
//!
//! Every repository's worktree (without ignored trees) and Git directories
//! are watched, plus the configured folders for repositories appearing or
//! going. Events are coalesced in a fixed 0.3 s window; only repositories
//! whose directories changed are checked again, and a topology change
//! (directories, .gitignore, config, attributes) rebuilds that
//! repository's watch plan. A line on stdin rescans everything; EOF on
//! stdin ends the watcher (exit 0).
//!
//! `--repo-watch-limit N` (off at 0) keeps one large repository from using
//! the whole watch limit: a repository whose plan needs more than N
//! directories gets no watches. It keeps its status row, is named in the
//! payload's `timedRepositories`, and is checked again only on the stdin
//! line `poll` (its status, and one bounded plan per poll so it returns to
//! live monitoring once it fits) or a full rescan.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::io::Write;
use std::ops::Bound::{Excluded, Unbounded};
use std::os::fd::{AsFd, AsRawFd, OwnedFd};
use std::os::unix::fs::MetadataExt;
use std::time::{Duration, Instant};

use rustix::event::{PollFd, PollFlags, Timespec, poll};
use rustix::fs::inotify::{self, CreateFlags, WatchFlags};
use rustix::fs::{FileType, Mode, OFlags, fstat, openat};
use rustix::io::Errno;

use crate::error::{Error, Result};
use crate::git;
use crate::json::{Json, Obj};
use crate::paths;
use crate::pin::{Pin, open_directory_at};
use crate::status::{self, Folder, Repository, Row, ScanBudget, Trust};

pub const DEFAULT_WATCHES: usize = 8192;
pub const MAX_WATCH_LIMIT: usize = 16384;
// Fixed bounds; `--watch-limit` raises only the number of watches.
const MAX_DISCOVERY_WATCHES: usize = 8192;
const MAX_IGNORED_DIRECTORIES: usize = 8192;
pub const MAX_WATCH_LINKS: usize = 32768;
const DEBOUNCE: Duration = Duration::from_millis(300);

const MODIFY: u32 = 0x2;
const ATTRIB: u32 = 0x4;
const CLOSE_WRITE: u32 = 0x8;
const MOVED_FROM: u32 = 0x40;
const MOVED_TO: u32 = 0x80;
const CREATE: u32 = 0x100;
const DELETE: u32 = 0x200;
const DELETE_SELF: u32 = 0x400;
const MOVE_SELF: u32 = 0x800;
const OVERFLOW: u32 = 0x4000;
const IGNORED: u32 = 0x8000;
const ISDIR: u32 = 0x4000_0000;
const TOPOLOGY: u32 = MOVED_FROM | MOVED_TO | CREATE | DELETE | DELETE_SELF | MOVE_SELF;
const MASK: u32 = MODIFY | ATTRIB | CLOSE_WRITE | TOPOLOGY;

fn directory_moved(mask: u32) -> bool {
    mask & MOVE_SELF != 0 || (mask & ISDIR != 0 && mask & (MOVED_FROM | MOVED_TO) != 0)
}

fn watch_limit() -> Error {
    Error::inspection(
        "Directory watch limit reached. Adjust the monitoring limits in Settings or select narrower repository folders.",
    )
}

/// `--watch-limit` and `--repo-watch-limit`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Limits {
    /// Watches in total: every live repository plus folder discovery.
    pub total: usize,
    /// Directories one repository may watch; 0 turns the limit off.
    pub repository: usize,
}

impl Default for Limits {
    fn default() -> Limits {
        Limits {
            total: DEFAULT_WATCHES,
            repository: 0,
        }
    }
}

impl Limits {
    /// The most directories one plan may hold.
    fn plan(&self) -> usize {
        if self.repository > 0 {
            self.repository.min(self.total)
        } else {
            self.total
        }
    }
}

/// Why planning stopped. `Over` is a count, never a failure, so it cannot
/// hide an error and no error can be taken for it.
#[derive(Debug)]
enum Stop {
    Over,
    Failed(Error),
}

impl From<Error> for Stop {
    fn from(error: Error) -> Stop {
        Stop::Failed(error)
    }
}

type Planned<T> = std::result::Result<T, Stop>;

/// How a repository is kept current.
enum Coverage {
    Live(WatchPlan),
    /// Over the repository limit: no watches, status on `poll` only.
    Timed,
}

impl Coverage {
    fn live(&self) -> Option<&WatchPlan> {
        match self {
            Coverage::Live(plan) => Some(plan),
            Coverage::Timed => None,
        }
    }
}

/// Linux gives all names for the same directory one watch descriptor.
struct Registration {
    identity: (u64, u64),
    paths: Vec<Vec<u8>>,
}

/// One inotify instance and its installed watches.
pub struct Inotify {
    fd: OwnedFd,
    watches: HashMap<i32, Registration>,
    recheck_paths: bool,
}

/// A kernel event: its watch descriptor, entry name and mask.
pub type Event = (i32, Vec<u8>, u32);

impl Inotify {
    pub fn new() -> Result<Inotify> {
        let fd = inotify::init(CreateFlags::NONBLOCK | CreateFlags::CLOEXEC).map_err(|errno| {
            Error::Inspection(
                format!(
                    "[Errno {}] Could not start filesystem monitoring",
                    errno.raw_os_error()
                )
                .into_bytes(),
            )
        })?;
        Ok(Inotify {
            fd,
            watches: HashMap::new(),
            recheck_paths: false,
        })
    }

    pub fn fd(&self) -> &OwnedFd {
        &self.fd
    }

    /// Watches exactly `paths` (adding and removing watches).
    pub fn reconcile(&mut self, wanted: &BTreeSet<Vec<u8>>, limit: usize) -> Result<()> {
        let mut missing: BTreeSet<_> = wanted.iter().collect();
        // Children of a moved directory get no MOVE_SELF of their own.
        // Check retained names after a move before allocating new watches.
        for watch in self.watches.values_mut() {
            for i in (0..watch.paths.len()).rev() {
                let path = &watch.paths[i];
                let keep = if !wanted.contains(path) {
                    false
                } else if self.recheck_paths {
                    match std::fs::symlink_metadata(paths::os(path)) {
                        Ok(meta) => (meta.dev(), meta.ino()) == watch.identity,
                        Err(e) if e.raw_os_error().is_some_and(status::skips_directory) => false,
                        Err(e) => return Err(Error::os(e, Some(path))),
                    }
                } else {
                    true
                };
                if keep {
                    missing.remove(path);
                } else {
                    watch.paths.swap_remove(i);
                }
            }
        }
        self.recheck_paths = false;
        for (wd, _) in self.watches.extract_if(|_, watch| watch.paths.is_empty()) {
            // Linux may already have removed a deleted directory's watch.
            match inotify::remove_watch(&self.fd, wd) {
                Ok(()) | Err(Errno::INVAL) => {}
                Err(errno) => return Err(errno.into()),
            }
        }
        if self.watches.len() > limit {
            return Err(watch_limit());
        }
        if missing.is_empty() {
            return Ok(());
        }
        let mut installed: HashMap<_, _> = self
            .watches
            .iter()
            .map(|(&wd, w)| (w.identity, wd))
            .collect();
        for path in missing {
            // Pin the leaf so the identity charged to the limit and the inode
            // given to inotify agree even during a concurrent replacement.
            let directory = match open_directory_at(None, path) {
                Ok(directory) => directory,
                Err(e) if e.errno().is_some_and(status::skips_directory) => continue,
                Err(e) => return Err(e),
            };
            let stat = fstat(&directory)?;
            let identity = (stat.st_dev, stat.st_ino);
            if let Some(watch) = installed
                .get(&identity)
                .and_then(|wd| self.watches.get_mut(wd))
            {
                watch.paths.push(path.clone());
                continue;
            }
            if self.watches.len() >= limit {
                return Err(watch_limit());
            }
            let target = format!("/proc/self/fd/{}", directory.as_raw_fd());
            let flags = WatchFlags::from_bits_retain(MASK) | WatchFlags::ONLYDIR;
            match inotify::add_watch(&self.fd, target.as_str(), flags) {
                Ok(wd) => {
                    installed.insert(identity, wd);
                    self.watches.insert(
                        wd,
                        Registration {
                            identity,
                            paths: vec![path.clone()],
                        },
                    );
                }
                Err(errno) if status::skips_directory(errno.raw_os_error()) => continue,
                Err(errno) => {
                    let code = errno.raw_os_error();
                    let mut text = format!("[Errno {code}] Cannot monitor ").into_bytes();
                    text.extend_from_slice(path);
                    text.extend_from_slice(
                        format!(": {}", crate::error::strerror(code)).as_bytes(),
                    );
                    return Err(Error::Inspection(text));
                }
            }
        }
        // Keep the planned-path bound for skipped directories. Only proven
        // aliases can share a slot, even when some watches could not be installed.
        if wanted.len() > limit {
            let aliases: usize = self
                .watches
                .values()
                .map(|watch| watch.paths.len() - 1)
                .sum();
            if wanted.len() - aliases > limit {
                return Err(watch_limit());
            }
        }
        Ok(())
    }

    /// At most four reads of 256 KiB: returns after a bounded batch, even
    /// during a storm.
    pub fn read(&mut self) -> Result<Vec<Event>> {
        let mut events = Vec::new();
        let mut buffer = vec![0u8; 256 * 1024];
        for _ in 0..4 {
            let n = match rustix::io::read(&self.fd, &mut buffer) {
                Ok(n) => n,
                Err(Errno::AGAIN) => break,
                Err(Errno::INTR) => continue,
                Err(errno) => return Err(errno.into()),
            };
            Self::parse(&buffer[..n], &mut events);
        }
        Ok(events)
    }

    fn parse(data: &[u8], events: &mut Vec<Event>) {
        let mut offset = 0;
        while offset + 16 <= data.len() {
            let field = |at: usize| {
                u32::from_ne_bytes(
                    data[offset + at..offset + at + 4]
                        .try_into()
                        .unwrap_or([0; 4]),
                )
            };
            let (wd, mask, length) = (field(0) as i32, field(4), field(12) as usize);
            offset += 16;
            let end = (offset + length).min(data.len());
            let raw = &data[offset..end];
            let name = raw[..raw.iter().position(|&b| b == 0).unwrap_or(raw.len())].to_vec();
            offset = end;
            events.push((wd, name, mask));
        }
    }
}

/// Worktree directories with tracked or non-ignored paths, and Git status
/// inputs in the per-worktree and common Git directories.
fn repository_directories(
    repo: &Repository,
    trust: &Trust,
    limits: Limits,
    previous: Option<&WatchPlan>,
) -> Result<Coverage> {
    // Couldn't pin (moved, deleted, broken .git pointer): plan hardened,
    // like an untrusted repository, and keep watching the rest.
    let pin = status::trusted_pin(&repo.path, trust).ok().flatten();
    let (policy, config_pin) = match pin {
        Some(pin) => {
            let pin = std::sync::Arc::new(pin);
            (crate::config::Policy::trusted(pin.clone()), Some(pin))
        }
        None => match status::untrusted_status_policy(&repo.path) {
            Ok(policy) => policy,
            Err(error) if error.is_inspection() => {
                // If external metadata disappeared, keep watching for its return.
                let mut recovery = WatchPlan::default();
                if let Some(previous) = previous {
                    recovery
                        .external_git_dirs
                        .clone_from(&previous.external_git_dirs);
                    recovery.watch_git_parents()?;
                }
                return Ok(Coverage::Live(recovery));
            }
            Err(error) => return Err(error),
        },
    };
    let coverage = match plan(&repo.path, &policy, config_pin.as_deref(), limits.plan()) {
        Ok(plan) => Coverage::Live(plan),
        Err(Stop::Over) if limits.repository > 0 => Coverage::Timed,
        Err(Stop::Over) => return Err(watch_limit()),
        Err(Stop::Failed(error)) => return Err(error),
    };
    if let Some(pin) = &policy.pin {
        pin.verify_absent()?;
    }
    Ok(coverage)
}

fn plan(
    root: &[u8],
    policy: &crate::config::Policy,
    config_pin: Option<&Pin>,
    limit: usize,
) -> Planned<WatchPlan> {
    // Git names ignored trees in one call; never recurse into dependency or
    // build trees, but keep directories holding tracked files.
    let mut ignored: HashSet<Vec<u8>> = HashSet::new();
    let mut ignore = |record: &[u8]| {
        if record.ends_with(b"/") {
            let end = record.iter().rposition(|&b| b != b'/').map_or(0, |i| i + 1);
            ignored.insert(paths::normalize(&paths::join(root, &record[..end])));
            if ignored.len() > MAX_IGNORED_DIRECTORIES {
                return Err(Error::inspection(
                    "Ignored directory limit reached. Use timed refresh or select narrower repository folders.",
                ));
            }
        }
        Ok(())
    };
    let run = policy
        .run(
            root,
            &[
                b"ls-files",
                b"--others",
                b"--ignored",
                b"--exclude-standard",
                b"--directory",
                b"-z",
            ],
        )
        .timeout(15);
    git::git_records(&run, &mut ignore)?;
    let mut inputs = configured_inputs(root, policy, config_pin)?;
    let mut git_dirs = BTreeSet::new();
    for option in [&b"--git-dir"[..], b"--git-common-dir"] {
        let path = git::checked_text(
            &policy.run(root, &[b"rev-parse", b"--path-format=absolute", option]),
            &[],
        )?;
        git_dirs.insert(paths::normalize(&path));
    }
    let mut coverage = MetadataCoverage {
        module_stores: git_dirs
            .iter()
            .map(|dir| paths::join(dir, b"modules"))
            .collect(),
        modules: BTreeSet::new(),
        full: inputs.on_branch || inputs.unresolved,
    };
    // The worktree walk sees submodule pointers before metadata pruning starts.
    let budget = &mut ScanBudget::new();
    let mut found = BTreeSet::new();
    walk(
        root,
        Tree::Worktree,
        &ignored,
        &mut found,
        budget,
        &mut coverage,
        limit,
    )?;
    let mut plan = WatchPlan {
        on_branch: inputs.on_branch,
        indirect_input: inputs.unresolved,
        ..WatchPlan::default()
    };
    for dir in &git_dirs {
        for name in [
            &b"config"[..],
            b"config.worktree",
            b"info/attributes",
            b"info/exclude",
        ] {
            inputs.files.insert(paths::join(dir, name));
        }
    }
    for (file, config) in inputs
        .files
        .iter()
        .map(|f| (f, true))
        .chain(coverage.modules.iter().map(|f| (f, false)))
    {
        let git_root = git_dirs
            .iter()
            .filter(|d| paths::is_relative_to(file, d))
            .max_by_key(|d| d.len());
        let base = git_root.map_or(root, |d| d.as_slice());
        if plan.watch_input(base, file, git_root.is_some(), &found, budget, limit)? {
            coverage.full = true;
            plan.indirect_input |= config;
        }
    }
    found.append(&mut plan.directories);
    for path in &git_dirs {
        walk(
            path,
            Tree::Git,
            &ignored,
            &mut found,
            budget,
            &mut coverage,
            limit,
        )?;
    }
    plan.directories = found;
    plan.external_git_dirs = git_dirs
        .into_iter()
        .filter(|dir| !paths::is_relative_to(dir, root))
        .collect();
    plan.watch_git_parents()?;
    if plan.directories.len() > limit {
        return Err(Stop::Over);
    }
    Ok(plan)
}

#[derive(Default)]
struct WatchPlan {
    directories: BTreeSet<Vec<u8>>,
    external_git_dirs: Vec<Vec<u8>>,
    // A parent watched only for these entries must ignore unrelated siblings.
    parent_entries: BTreeMap<Vec<u8>, BTreeSet<Vec<u8>>>,
    inputs: BTreeSet<Vec<u8>>,
    on_branch: bool,
    // An input with no known physical name can change the ignore set on any watched edit.
    indirect_input: bool,
}

#[derive(Default)]
struct ConfiguredInputs {
    files: BTreeSet<Vec<u8>>,
    on_branch: bool,
    unresolved: bool,
}

/// Read raw path settings and their origins before the hardened overlay.
/// Active includes are Git's decision. An inactive path need not expand.
fn configured_inputs(
    root: &[u8],
    policy: &crate::config::Policy,
    pin: Option<&Pin>,
) -> Result<ConfiguredInputs> {
    let mut inputs = ConfiguredInputs::default();
    if policy.sandboxed
        && !policy.snapshot.iter().any(|entry| {
            entry.key == b"include.path"
                || entry.key.starts_with(b"includeif.")
                || matches!(
                    entry.key.as_slice(),
                    b"core.excludesfile" | b"core.attributesfile"
                )
        })
    {
        return Ok(inputs);
    }
    let readonly = pin.map(Pin::read_only);
    let run = git::Run::new(
        root,
        &[
            b"config",
            b"--includes",
            b"--show-origin",
            b"-z",
            b"--get-regexp",
            br"^(include\.path|includeif\..*\.path|core\.(excludesfile|attributesfile))$",
        ],
    )
    .sandbox(true)
    .pin(readonly.as_ref());
    let result = git::run_git(&run)?;
    if result.code == 1 && result.stdout.is_empty() && result.stderr.is_empty() {
        return Ok(inputs);
    }
    let invalid = "Could not read the repository's Git config. Open it in lazygit.";
    if !result.success() {
        return Err(Error::inspection(git::concise_error(
            Some(&result),
            invalid,
        )));
    }
    let data = result
        .stdout
        .strip_suffix(&[0])
        .ok_or_else(|| Error::inspection(invalid))?;
    let mut fields = data.split(|&b| b == 0);
    while let Some(origin) = fields.next() {
        let setting = fields.next().ok_or_else(|| Error::inspection(invalid))?;
        let Some(at) = setting.iter().position(|&b| b == b'\n') else {
            continue;
        };
        let (key, value) = (&setting[..at], &setting[at + 1..]);
        // Git's optional pathname prefix applies to these file settings.
        // Include paths use the spelling literally, even on the same Git version.
        let value = if matches!(key, b"core.excludesfile" | b"core.attributesfile") {
            value.strip_prefix(b":(optional)").unwrap_or(value)
        } else {
            value
        };
        inputs.on_branch |= key.starts_with(b"includeif.onbranch:");
        if value.is_empty() {
            continue;
        }
        // Leave named-user and runtime-prefix interpolation to Git. The
        // bounded metadata walk covers these paths without probing other homes.
        if (value.starts_with(b"~") && !value.starts_with(b"~/")) || value.starts_with(b"%(") {
            inputs.unresolved = true;
            continue;
        }
        if indirect_parent(value) {
            inputs.unresolved = true;
            continue;
        }
        let value = paths::expanduser(value);
        let base = if key.starts_with(b"include") && !value.starts_with(b"/") {
            let Some(source) = origin.strip_prefix(b"file:") else {
                continue;
            };
            paths::parent(&paths::join(root, source))
        } else {
            root.to_vec()
        };
        let path = paths::normpath(&paths::join(&base, &value));
        // Inotify cannot register a path longer than the Linux pathname limit.
        if path.len() < libc::PATH_MAX as usize {
            inputs.files.insert(path);
        }
    }
    Ok(inputs)
}

impl WatchPlan {
    fn watch_git_parents(&mut self) -> Result<()> {
        for dir in &self.external_git_dirs {
            use std::os::unix::ffi::OsStrExt;
            let mut child = paths::os(dir);
            while let Some(parent) = child.parent() {
                let path = parent.as_os_str().as_bytes();
                match std::fs::symlink_metadata(parent) {
                    Ok(meta) if meta.is_dir() => {
                        if !self.directories.contains(path) {
                            self.parent_entries
                                .entry(path.to_vec())
                                .or_default()
                                .insert(paths::name(child.as_os_str().as_bytes()));
                        }
                        break;
                    }
                    Ok(_) => {}
                    Err(err) if err.raw_os_error().is_some_and(status::skips_directory) => {}
                    Err(err) => return Err(Error::os(err, Some(path))),
                }
                child = parent;
            }
        }
        self.directories.extend(self.parent_entries.keys().cloned());
        Ok(())
    }

    /// Watch the nearest existing parent and reclassify a missing or replaced
    /// component. A link makes the physical location ambiguous; never open it.
    fn watch_input(
        &mut self,
        base: &[u8],
        file: &[u8],
        metadata: bool,
        worktree: &BTreeSet<Vec<u8>>,
        budget: &mut ScanBudget,
        limit: usize,
    ) -> Planned<bool> {
        let Some(relative) = paths::relative_to(file, base) else {
            return Ok(false);
        };
        let mut parts = relative.split(|&b| b == b'/').peekable();
        let mut path = base.to_vec();
        let mut dir = match open_directory_at(None, base) {
            Ok(fd) => fd,
            Err(error) if error.errno().is_some_and(status::skips_directory) => return Ok(false),
            Err(error) => return Err(error.into()),
        };
        while let Some(name) = parts.next() {
            budget.check()?;
            if !metadata && !worktree.contains(&path) {
                break;
            }
            if metadata
                && !worktree.contains(&path)
                && self.directories.insert(path.clone())
                && worktree.len() + self.directories.len() > limit
            {
                return Err(Stop::Over);
            }
            path = paths::join(&path, name);
            // O_PATH can identify any entry, including a link, without opening
            // a device or following the link between inspection and descent.
            let flags = OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC;
            let entry = match openat(&dir, paths::os(name), flags, Mode::empty()) {
                Ok(fd) => fd,
                Err(errno) if status::skips_directory(errno.raw_os_error()) => {
                    self.inputs.insert(path);
                    return Ok(false);
                }
                Err(errno) => return Err(Error::os(errno, Some(&path)).into()),
            };
            let stat = fstat(&entry).map_err(Error::from)?;
            let kind = FileType::from_raw_mode(stat.st_mode);
            if parts.peek().is_none() || kind != FileType::Directory {
                self.inputs.insert(path);
                // A hard-linked file can be edited through another parent directory.
                return Ok(kind == FileType::Symlink
                    || (kind == FileType::RegularFile && stat.st_nlink > 1));
            }
            if metadata
                && !relative.starts_with(b"refs/")
                && matches!(name, b"objects" | b"logs" | b"hooks" | b"worktrees")
            {
                break;
            }
            dir = entry;
        }
        Ok(false)
    }
}

#[derive(Default)]
struct MetadataCoverage {
    module_stores: Vec<Vec<u8>>,
    modules: BTreeSet<Vec<u8>>,
    full: bool,
}

impl MetadataCoverage {
    fn observe_gitfile(&mut self, worktree: &[u8]) {
        let data =
            crate::pin::read_bounded(&paths::join(worktree, b".git"), git::MAX_METADATA_BYTES);
        let pointer = data
            .split(|&b| b == b'\n')
            .next()
            .and_then(|line| line.strip_prefix(b"gitdir: "));
        // A nonstandard submodule can keep its HEAD and refs in a cache.
        // Never open the supplied target. Keep the released walk within
        // the superproject's own Git roots when the layout is uncertain.
        self.full = !pointer.is_some_and(|pointer| {
            let pointer = crate::pystr::strip_bytes(pointer);
            if indirect_parent(&pointer) {
                return false;
            }
            let target = paths::normpath(&paths::join(worktree, &pointer));
            let standard = self.module_stores.iter().any(|store| {
                paths::relative_to(&target, store)
                    .is_some_and(|rel| !rel.split(|&b| b == b'/').any(cache_name))
            });
            if standard {
                self.modules.insert(target);
            }
            standard
        });
    }
}

// Leading parent steps start at the known directory. A later one can undo
// a symlink component, so the lexical path cannot identify the physical input.
fn indirect_parent(value: &[u8]) -> bool {
    value
        .split(|&b| b == b'/')
        .skip_while(|part| matches!(*part, b"" | b"." | b".."))
        .any(|part| part == b"..")
}

fn cache_name(name: &[u8]) -> bool {
    matches!(name, b"lfs" | b"rr-cache" | b"t3-checkpoint-indexes")
}

#[derive(Clone, Copy)]
enum Tree {
    Worktree,
    Git,
    Refs,
    Metadata,
}

fn walk(
    base: &[u8],
    tree: Tree,
    ignored: &HashSet<Vec<u8>>,
    found: &mut BTreeSet<Vec<u8>>,
    budget: &mut ScanBudget,
    coverage: &mut MetadataCoverage,
    limit: usize,
) -> Planned<()> {
    // The Git directory may lie inside the worktree. Charge each distinct
    // path when queued, even when two walks inspect it with different rules.
    found.insert(base.to_vec());
    if found.len() > limit {
        return Err(Stop::Over);
    }
    let mut pending = vec![(base.to_vec(), tree)];
    while let Some((path, mut tree)) = pending.pop() {
        budget.check()?;
        // Submodules can keep their Git directory anywhere in the metadata.
        // Recognize it before applying rules for Git's cache and ref names.
        if matches!(tree, Tree::Metadata) {
            let head = paths::join(&path, b"HEAD");
            match std::fs::symlink_metadata(paths::os(&head)) {
                Ok(meta) if !meta.is_dir() => tree = Tree::Git,
                Ok(_) => {}
                Err(error) if error.raw_os_error().is_some_and(status::skips_directory) => {}
                Err(error) => return Err(Error::os(error, Some(&head)).into()),
            }
        }
        // Deleted, replaced or unreadable since it was queued: its parent's
        // watch reports the change (scan_dir skips it).
        status::scan_dir::<Stop>(&path, budget, |name, is_dir, is_link| {
            if matches!(tree, Tree::Worktree) && name == b".git" {
                if !coverage.full && path != base && !is_dir {
                    if is_link {
                        coverage.full = true;
                    } else {
                        coverage.observe_gitfile(&path);
                    }
                }
                return Ok(());
            }
            if !is_dir {
                return Ok(());
            }
            let child_tree = match (tree, name) {
                (Tree::Worktree, _) => Tree::Worktree,
                (Tree::Refs, _) | (Tree::Git, b"refs") => Tree::Refs,
                (Tree::Git, name) if !coverage.full && cache_name(name) => return Ok(()),
                (_, b"objects" | b"logs" | b"hooks" | b"worktrees") => return Ok(()),
                // Includes, exclude/attribute files and separate Git dirs
                // have no fixed names. Keep the rest of the metadata watched.
                _ => Tree::Metadata,
            };
            let child = paths::join(&path, name);
            if !matches!(tree, Tree::Worktree) || !ignored.contains(&child) {
                found.insert(child.clone());
                if found.len() > limit {
                    return Err(Stop::Over);
                }
                pending.push((child, child_tree));
            }
            Ok(())
        })?;
    }
    Ok(())
}

/// The folders' own directories (to see repositories appear and go): each
/// folder to its depth, the nearest existing ancestor of a missing one,
/// and each folder's parent (the folder itself can be replaced).
pub fn discovery_directories(folders: &[Folder]) -> Result<BTreeSet<Vec<u8>>> {
    discovery_with(folders, &mut ScanBudget::new())
}

fn discovery_with(folders: &[Folder], budget: &mut ScanBudget) -> Result<BTreeSet<Vec<u8>>> {
    let mut found = BTreeSet::new();
    for folder in folders {
        let root = paths::realpath(&paths::normalize(&paths::expanduser(&folder.path)));
        visit(&root, folder.depth, &mut found, budget)?;
        let parent = paths::parent(&root);
        if is_dir(&parent) {
            found.insert(parent);
        }
    }
    Ok(found)
}

fn is_dir(path: &[u8]) -> bool {
    std::fs::metadata(paths::os(path)).is_ok_and(|meta| meta.is_dir())
}

fn visit(
    path: &[u8],
    depth: i64,
    found: &mut BTreeSet<Vec<u8>>,
    budget: &mut ScanBudget,
) -> Result<()> {
    budget.check()?;
    if found.len() >= MAX_DISCOVERY_WATCHES {
        return Err(Error::inspection(
            "Discovery watch limit reached. Select narrower repository folders.",
        ));
    }
    if !is_dir(path) {
        // Watch the nearest existing ancestor so a missing root can appear.
        let mut parent = paths::parent(path);
        while !is_dir(&parent) && parent != paths::parent(&parent) {
            parent = paths::parent(&parent);
        }
        found.insert(parent);
        return Ok(());
    }
    found.insert(path.to_vec());
    if std::fs::metadata(paths::os(&paths::join(path, b".git"))).is_ok() || depth == 0 {
        return Ok(());
    }
    let mut subdirectories = Vec::new();
    status::scan_dir::<Error>(path, budget, |name, is_dir, _| {
        if is_dir && !name.starts_with(b".") && name != b"node_modules" {
            subdirectories.push(paths::join(path, name));
        }
        Ok(())
    })?;
    for child in subdirectories {
        visit(&child, depth - 1, found, budget)?;
    }
    Ok(())
}

/// The watcher's state between batches.
pub struct Watcher {
    folders: Vec<Folder>,
    trust: Trust,
    limits: Limits,
    roots: Vec<Vec<u8>>,
    pub notify: Inotify,
    repositories: BTreeMap<Vec<u8>, Repository>,
    plans: HashMap<Vec<u8>, Coverage>,
    // The timed repository planned last; the next poll plans the one after it.
    replanned: Option<Vec<u8>>,
    rows: Vec<(Vec<u8>, Row)>,
    lfs: HashMap<Vec<u8>, bool>,
    discovery: BTreeSet<Vec<u8>>,
    owners: HashMap<Vec<u8>, BTreeSet<Vec<u8>>>,
}

/// Repositories marked for a status check and for a plan rebuild, and
/// whether to rediscover.
#[derive(Debug, Default, PartialEq)]
pub struct Changes {
    pub dirty: BTreeSet<Vec<u8>>,
    pub rebuild: BTreeSet<Vec<u8>>,
    pub discover: bool,
}

impl Changes {
    fn any(&self) -> bool {
        !self.dirty.is_empty() || !self.rebuild.is_empty() || self.discover
    }

    fn merge(&mut self, other: Changes) {
        self.dirty.extend(other.dirty);
        self.rebuild.extend(other.rebuild);
        self.discover |= other.discover;
    }
}

/// A request on stdin.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Request {
    /// Rescan everything: any line that is not exactly `poll`.
    Refresh,
    /// Check the timed repositories.
    Poll,
}

/// Splits stdin into requests and keeps no bytes: only how much of `poll`
/// the current line has matched, or that the rest of the line is ignored.
/// Any other text asks for a rescan at its first differing byte, as every
/// byte on stdin did before `poll` existed, so a longer line or one without
/// its newline costs no memory and still rescans.
#[derive(Debug)]
pub enum Requests {
    /// This many bytes of the line so far are the start of `poll`.
    Matching(usize),
    /// The line already asked for a rescan; skip to its end.
    Ignoring,
}

impl Default for Requests {
    fn default() -> Requests {
        Requests::Matching(0)
    }
}

impl Requests {
    const POLL: &[u8] = b"poll\n";

    pub fn feed(&mut self, bytes: &[u8], mut request: impl FnMut(Request)) {
        for &byte in bytes {
            let line_ends = byte == b'\n';
            *self = match *self {
                Requests::Matching(matched) if byte == Self::POLL[matched] => {
                    if line_ends {
                        request(Request::Poll);
                    }
                    Requests::Matching(if line_ends { 0 } else { matched + 1 })
                }
                Requests::Matching(_) => {
                    request(Request::Refresh);
                    if line_ends {
                        Requests::Matching(0)
                    } else {
                        Requests::Ignoring
                    }
                }
                Requests::Ignoring if line_ends => Requests::Matching(0),
                Requests::Ignoring => Requests::Ignoring,
            };
        }
    }
}

const REBUILD_NAMES: [&[u8]; 6] = [
    b".gitignore",
    b".git",
    b"exclude",
    b"config",
    b"config.worktree",
    b"commondir",
];

impl Watcher {
    pub fn new(folders: Vec<Folder>, trust: Trust, limits: Limits) -> Result<Watcher> {
        let roots = folders
            .iter()
            .map(|folder| paths::realpath(&paths::normalize(&paths::expanduser(&folder.path))))
            .collect();
        Ok(Watcher {
            folders,
            trust,
            limits,
            roots,
            notify: Inotify::new()?,
            repositories: BTreeMap::new(),
            plans: HashMap::new(),
            replanned: None,
            rows: Vec::new(),
            lfs: HashMap::new(),
            discovery: BTreeSet::new(),
            owners: HashMap::new(),
        })
    }

    fn refresh(&mut self, mut changes: Changes, request: Option<Request>) -> Result<Json> {
        if request == Some(Request::Refresh) {
            self.notify.recheck_paths = true;
            changes.dirty.extend(self.repositories.keys().cloned());
            changes.rebuild.extend(self.repositories.keys().cloned());
            changes.discover = true;
        }
        if changes.discover {
            self.discovery = discovery_directories(&self.folders)?;
            let current: BTreeMap<Vec<u8>, Repository> =
                status::collect_repositories(&self.folders)?
                    .into_iter()
                    .map(|repo| (repo.path.clone(), repo))
                    .collect();
            for path in current
                .keys()
                .filter(|path| !self.repositories.contains_key(*path))
            {
                changes.dirty.insert(path.clone());
                changes.rebuild.insert(path.clone());
            }
            self.repositories = current;
            let known = &self.repositories;
            self.rows.retain(|(path, _)| known.contains_key(path));
            self.plans.retain(|path, _| known.contains_key(path));
            self.lfs.retain(|path, _| known.contains_key(path));
        }
        if request == Some(Request::Poll) {
            let timed = self.timed();
            // One bounded plan per poll lets a repository that shrank return
            // to live monitoring, without walking every large tree each time.
            let next = self
                .replanned
                .as_ref()
                .and_then(|last| {
                    timed
                        .range::<Vec<u8>, _>((Excluded(last), Unbounded))
                        .next()
                })
                .or_else(|| timed.first())
                .cloned();
            if let Some(path) = &next {
                changes.rebuild.insert(path.clone());
            }
            self.replanned = next;
            // Timed rows have no events to invalidate cached LFS markers.
            // repository_status reads them alongside Git status on this poll.
            for path in &timed {
                self.lfs.remove(path);
            }
            changes.dirty.extend(timed);
        }
        for path in changes
            .rebuild
            .iter()
            .filter(|path| self.repositories.contains_key(*path))
        {
            let repo = &self.repositories[path];
            let previous = self.plans.get(path).and_then(Coverage::live);
            let coverage = repository_directories(repo, &self.trust, self.limits, previous)?;
            self.plans.insert(path.clone(), coverage);
            // Git LFS use is read on a rescan only, not on every status update.
            let lfs = status::uses_lfs(&repo.path);
            if self.lfs.get(path) != Some(&lfs) {
                self.lfs.insert(path.clone(), lfs);
                changes.dirty.insert(path.clone());
            }
            let live = || self.plans.values().filter_map(Coverage::live);
            if live().map(|p| p.directories.len()).sum::<usize>() > MAX_WATCH_LINKS
                || live().map(|p| p.inputs.len()).sum::<usize>() > MAX_WATCH_LINKS
            {
                return Err(Error::inspection(
                    "Total directory monitoring limit reached. Use timed refresh or select fewer repositories.",
                ));
            }
        }
        self.owners.clear();
        for (repo, plan) in &self.plans {
            let Some(plan) = plan.live() else {
                continue;
            };
            for directory in &plan.directories {
                self.owners
                    .entry(directory.clone())
                    .or_default()
                    .insert(repo.clone());
            }
        }
        // Install watches before computing status so edits during Git commands queue up.
        let mut wanted: BTreeSet<Vec<u8>> = self.owners.keys().cloned().collect();
        wanted.extend(self.discovery.iter().cloned());
        self.notify.reconcile(&wanted, self.limits.total)?;
        let selected: Vec<Repository> = changes
            .dirty
            .iter()
            .filter_map(|path| self.repositories.get(path))
            .cloned()
            .collect();
        let lfs = &self.lfs;
        let trust = &self.trust;
        let rows = status::parallel(&selected, |repo| {
            status::repository_status(repo, trust, lfs.get(&repo.path).copied())
        });
        for row in rows {
            match self
                .rows
                .iter_mut()
                .find(|(path, _)| *path == row.repo.path)
            {
                Some(slot) => slot.1 = row,
                None => self.rows.push((row.repo.path.clone(), row)),
            }
        }
        let rows = self.rows.iter().map(|(_, row)| row.clone()).collect();
        let mut payload = status::payload_from_rows(rows, &self.folders)?;
        // At most one path per repository (status::MAX_REPOSITORIES), sorted.
        payload.set(
            "timedRepositories",
            Json::Arr(self.timed().into_iter().map(Json::Str).collect()),
        );
        payload.set("watchRequestComplete", Json::Bool(request.is_some()));
        // Count installed descriptors: skipped directories have none and aliases can share one.
        payload.set(
            "watchUsage",
            Json::Obj(
                Obj::new()
                    .with("used", self.notify.watches.len())
                    .with("limit", self.limits.total),
            ),
        );
        Ok(Json::Obj(payload))
    }

    /// The repositories over the repository limit, which no watch covers.
    fn timed(&self) -> BTreeSet<Vec<u8>> {
        self.plans
            .iter()
            .filter(|(_, coverage)| matches!(coverage, Coverage::Timed))
            .map(|(path, _)| path.clone())
            .collect()
    }

    /// Folds a batch of events into `changes`.
    pub fn changes(&mut self, events: Vec<Event>) -> Result<Changes> {
        let mut changes = Changes::default();
        for (wd, name, mask) in events {
            if mask & OVERFLOW != 0 {
                // Lost events can include directory replacements: recreate every watch.
                self.notify = Inotify::new()?;
                let all: BTreeSet<Vec<u8>> = self.repositories.keys().cloned().collect();
                return Ok(Changes {
                    dirty: all.clone(),
                    rebuild: all,
                    discover: true,
                });
            }
            let Some(watch) = self.notify.watches.get(&wd) else {
                continue;
            };
            for path in &watch.paths {
                self.record_change(&mut changes, path, &name, mask);
            }
            if directory_moved(mask) {
                self.notify.recheck_paths = true;
            }
            if mask & IGNORED != 0 {
                self.notify.watches.remove(&wd);
            }
        }
        Ok(changes)
    }

    fn record_change(&self, changes: &mut Changes, path: &[u8], name: &[u8], mask: u32) {
        if name.ends_with(b".lock") && path.split(|&b| b == b'/').any(|part| part == b".git") {
            return;
        }
        if let Some(owners) = self.owners.get(path) {
            let topology = (mask & ISDIR != 0 && mask & TOPOLOGY != 0)
                || mask & (DELETE_SELF | MOVE_SELF | IGNORED) != 0
                || REBUILD_NAMES.contains(&name)
                || status::LFS_FILES.contains(&name);
            let file = paths::join(path, name);
            // A reftable worktree stores HEAD in its table, not a loose file.
            let head_event =
                name == b"HEAD" || (name == b"tables.list" && path.ends_with(b"/reftable"));
            for repo in owners {
                let plan = self.plans.get(repo).and_then(Coverage::live);
                if let Some(entries) = plan.and_then(|p| p.parent_entries.get(path)) {
                    if mask & (MOVE_SELF | DELETE_SELF | IGNORED) != 0
                        || (mask & TOPOLOGY != 0 && entries.contains(name))
                    {
                        changes.dirty.insert(repo.clone());
                        changes.rebuild.insert(repo.clone());
                    }
                    continue;
                }
                changes.dirty.insert(repo.clone());
                // A private metadata file can change Git's effective
                // config or ignore rules, including by atomic replacement.
                if topology
                    || plan.is_some_and(|p| {
                        p.indirect_input || p.inputs.contains(&file) || (p.on_branch && head_event)
                    })
                {
                    changes.rebuild.insert(repo.clone());
                }
            }
        }
        if self.discovery.contains(path) && mask & (TOPOLOGY | IGNORED) != 0 {
            let changed = if name.is_empty() {
                path.to_vec()
            } else {
                paths::join(path, name)
            };
            // Ancestor watches also see unrelated siblings; only rediscover configured roots.
            if self.roots.iter().any(|root| {
                paths::is_relative_to(&changed, root) || paths::is_relative_to(root, &changed)
            }) {
                changes.discover = true;
                // Discovery can find the same repository names under a replaced
                // ancestor. Their cached rows and plans belonged to the old tree.
                if directory_moved(mask) {
                    for repo in self
                        .repositories
                        .keys()
                        .filter(|repo| paths::os(repo).starts_with(paths::os(&changed)))
                    {
                        changes.dirty.insert(repo.clone());
                        changes.rebuild.insert(repo.clone());
                    }
                }
            }
        }
    }

    /// Streams the first status, then one per batch of changes, until stdin ends.
    pub fn run(&mut self) -> Result<()> {
        let emit = |payload: &Json| -> Result<()> {
            let mut text = status::encode_payload(payload)?;
            text.push(b'\n');
            let mut stdout = std::io::stdout().lock();
            stdout
                .write_all(&text)
                .and_then(|()| stdout.flush())
                .map_err(|error| Error::os(error, None))
        };
        let first = self.refresh(
            Changes {
                discover: true,
                ..Changes::default()
            },
            None,
        )?;
        emit(&first)?;
        let stdin = std::io::stdin();
        let mut requests = Requests::default();
        let mut pending = Changes::default();
        let mut request = None;
        let mut deadline: Option<Instant> = None;
        loop {
            let timeout =
                deadline.map(|deadline| deadline.saturating_duration_since(Instant::now()));
            let (input, events) = {
                let mut polled = [
                    PollFd::from_borrowed_fd(self.notify.fd().as_fd(), PollFlags::IN),
                    PollFd::from_borrowed_fd(stdin.as_fd(), PollFlags::IN),
                ];
                let wait = timeout.map(|left| Timespec {
                    tv_sec: left.as_secs() as _,
                    tv_nsec: left.subsec_nanos() as _,
                });
                match poll(&mut polled, wait.as_ref()) {
                    Ok(_) | Err(Errno::INTR) => {}
                    Err(errno) => return Err(errno.into()),
                }
                let ready = |fd: &PollFd<'_>| {
                    fd.revents()
                        .intersects(PollFlags::IN | PollFlags::HUP | PollFlags::ERR)
                };
                (ready(&polled[1]), ready(&polled[0]))
            };
            if input {
                let mut buffer = [0u8; 4096];
                let n = loop {
                    match rustix::io::read(&stdin, &mut buffer) {
                        Ok(n) => break n,
                        Err(Errno::INTR) => continue,
                        Err(_) => break 0,
                    }
                };
                if n == 0 {
                    return Ok(());
                }
                requests.feed(&buffer[..n], |command| {
                    // A full refresh also checks every timed repository.
                    if request != Some(Request::Refresh) {
                        request = Some(command);
                    }
                });
            }
            if events {
                let batch = self.notify.read()?;
                let changes = self.changes(batch)?;
                pending.merge(changes);
            }
            if (pending.any() || request.is_some()) && deadline.is_none() {
                // A fixed window coalesces save bursts without starving continuous edits.
                deadline = Some(Instant::now() + DEBOUNCE);
            }
            if deadline.is_some_and(|deadline| Instant::now() >= deadline) {
                let payload = self.refresh(std::mem::take(&mut pending), request.take())?;
                emit(&payload)?;
                deadline = None;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn event(wd: i32, mask: u32, name: &[u8]) -> Vec<u8> {
        let length = name.len().div_ceil(16) * 16;
        let mut out = Vec::new();
        out.extend_from_slice(&wd.to_ne_bytes());
        out.extend_from_slice(&mask.to_ne_bytes());
        out.extend_from_slice(&0u32.to_ne_bytes());
        out.extend_from_slice(&(length as u32).to_ne_bytes());
        out.extend_from_slice(name);
        out.resize(16 + length, 0);
        out
    }

    #[test]
    fn events_parse_and_ignored_forgets_the_watch() {
        let dir = crate::pin::test_directory("foamy-github-events-");
        let names = BTreeSet::from([paths::bytes(&dir).to_vec()]);
        let mut watcher = Watcher::new(Vec::new(), Trust::default(), Limits::default()).unwrap();
        watcher.notify.reconcile(&names, 1).unwrap();
        watcher
            .owners
            .insert(paths::bytes(&dir).to_vec(), names.clone());
        let wd = *watcher.notify.watches.keys().next().unwrap();
        let mut events = Vec::new();
        Inotify::parse(
            &[event(wd, MODIFY, b"file.txt"), event(wd, IGNORED, b"")].concat(),
            &mut events,
        );
        assert_eq!(events[0], (wd, b"file.txt".to_vec(), MODIFY));
        assert_eq!(watcher.changes(events).unwrap().rebuild, names);
        assert_eq!(
            watcher.changes(vec![(wd, b"x".to_vec(), MODIFY)]).unwrap(),
            Changes::default()
        );
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn stdin_requests_are_framed_without_buffering() {
        let requests = |chunks: &[&[u8]]| {
            let mut state = Requests::default();
            let mut seen = Vec::new();
            for chunk in chunks {
                state.feed(chunk, |request| seen.push(request));
            }
            seen
        };
        use Request::{Poll, Refresh};
        assert_eq!(requests(&[b"poll\n"]), [Poll]);
        assert_eq!(
            requests(&[b"po", b"ll", b"\n"]),
            [Poll],
            "split across reads"
        );
        assert_eq!(
            requests(&[b"poll\npoll\nrefresh\npoll\n"]),
            [Poll, Poll, Refresh, Poll]
        );
        // Every other line keeps the meaning it had: a rescan, also unterminated.
        assert_eq!(requests(&[b"refresh\n"]), [Refresh]);
        assert_eq!(requests(&[b"refresh"]), [Refresh]);
        assert_eq!(requests(&[b"\n"]), [Refresh]);
        assert_eq!(
            requests(&[b"polls\n", b"poll \n", b"POLL\n", b" poll\n"]),
            [Refresh; 4]
        );
        assert_eq!(requests(&[b"pol\npoll\n"]), [Refresh, Poll]);
        // A line of any length is one rescan, and the next line is read afresh.
        let long = vec![b'x'; 1 << 20];
        assert_eq!(
            requests(&[&long, &long, b"poll\n", b"poll\n"]),
            [Refresh, Poll]
        );
        assert_eq!(
            requests(&[b"poll"]),
            [],
            "an unfinished poll waits for its newline"
        );
    }

    #[test]
    fn overflow_recreates_the_instance_and_rescans_everything() {
        let mut watcher = Watcher::new(Vec::new(), Trust::default(), Limits::default()).unwrap();
        let repo = Repository {
            path: b"/r".to_vec(),
            name: b"r".to_vec(),
            owner: b"".to_vec(),
            label: b"r".to_vec(),
        };
        watcher.repositories.insert(b"/r".to_vec(), repo);
        watcher
            .notify
            .reconcile(&BTreeSet::from([b"/tmp".to_vec()]), 1)
            .unwrap();
        let changes = watcher.changes(vec![(-1, Vec::new(), OVERFLOW)]).unwrap();
        assert!(changes.discover);
        assert_eq!(changes.dirty, BTreeSet::from([b"/r".to_vec()]));
        assert_eq!(changes.rebuild, changes.dirty);
        assert!(watcher.notify.watches.is_empty(), "a new inotify instance");
    }

    #[test]
    fn lock_files_in_git_dirs_and_unrelated_siblings_are_quiet() {
        let mut watcher = Watcher::new(
            vec![Folder {
                path: b"/p/one".to_vec(),
                depth: 0,
            }],
            Trust::default(),
            Limits::default(),
        )
        .unwrap();
        watcher.roots = vec![b"/p/one".to_vec()];
        watcher.owners.insert(
            b"/p/one/.git".to_vec(),
            BTreeSet::from([b"/p/one".to_vec()]),
        );
        watcher.discovery.insert(b"/p".to_vec());
        let mut quiet = Changes::default();
        watcher.record_change(&mut quiet, b"/p/one/.git", b"index.lock", CREATE);
        watcher.record_change(&mut quiet, b"/p", b"other", CREATE | ISDIR);
        assert_eq!(quiet, Changes::default());
        let mut changes = Changes::default();
        watcher.record_change(&mut changes, b"/p/one/.git", b"config", MODIFY);
        assert_eq!(changes.rebuild, BTreeSet::from([b"/p/one".to_vec()]));
        let mut moved = Changes::default();
        watcher.record_change(&mut moved, b"/p", b"one", MOVED_FROM | ISDIR);
        assert!(moved.discover);
    }

    #[test]
    fn a_vanished_directory_is_skipped_and_too_many_watches_is_an_error() {
        let mut notify = Inotify::new().unwrap();
        let missing = BTreeSet::from([b"/nonexistent/foamy-github".to_vec()]);
        notify.reconcile(&missing, DEFAULT_WATCHES).unwrap(); // ENOENT is skipped
        let deep = BTreeSet::from([[&b"/"[..], &[b'd'; 4096]].concat()]);
        notify.reconcile(&deep, DEFAULT_WATCHES).unwrap(); // and so is ENAMETOOLONG
        let too_many: BTreeSet<Vec<u8>> = (0..=DEFAULT_WATCHES)
            .map(|n| format!("/d{n}").into_bytes())
            .collect();
        assert!(
            notify
                .reconcile(&too_many, DEFAULT_WATCHES)
                .unwrap_err()
                .to_string()
                .contains("watch limit")
        );
    }

    #[test]
    fn replacement_watches_stay_within_the_limit_even_on_partial_failure() {
        let dir = crate::pin::test_directory("foamy-github-peak-");
        for name in ["old-a", "old-b", "new"] {
            std::fs::create_dir(dir.join(name)).unwrap();
        }
        std::os::unix::fs::symlink("z-loop", dir.join("z-loop")).unwrap();
        let wanted = |names: [&str; 2]| {
            names
                .map(|name| paths::bytes(&dir.join(name)).to_vec())
                .into()
        };
        let mut notify = Inotify::new().unwrap();
        notify.reconcile(&wanted(["old-a", "old-b"]), 2).unwrap();
        // Stop inside the addition phase, after installing "new". Inspect the
        // kernel's watches while the inotify instance is still open.
        let error = notify
            .reconcile(&wanted(["new", "z-loop/child"]), 2)
            .unwrap_err();
        assert!(error.to_string().contains("z-loop"), "{error}");
        let info = std::fs::read_to_string(format!("/proc/self/fdinfo/{}", notify.fd.as_raw_fd()))
            .unwrap();
        assert_eq!(
            info.lines()
                .filter(|line| line.starts_with("inotify wd:"))
                .count(),
            1
        );
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn one_descriptor_reports_edits_to_every_alias_owner() {
        let dir = crate::pin::test_directory("foamy-github-alias-");
        let physical = dir.join("real/shared");
        std::fs::create_dir_all(&physical).unwrap();
        // A symlinked parent provides two names for one inode without a mount.
        std::os::unix::fs::symlink(dir.join("real"), dir.join("alias")).unwrap();
        let second = dir.join("alias/shared");
        let names = BTreeSet::from([
            paths::bytes(&physical).to_vec(),
            paths::bytes(&second).to_vec(),
        ]);
        let mut watcher = Watcher::new(Vec::new(), Trust::default(), Limits::default()).unwrap();
        for name in &names {
            watcher
                .owners
                .insert(name.clone(), BTreeSet::from([name.clone()]));
        }
        watcher.notify.reconcile(&names, 1).unwrap();
        std::fs::write(physical.join("file"), b"change").unwrap();
        let edits = watcher.notify.read().unwrap();
        assert_eq!(watcher.changes(edits).unwrap().dirty, names);
        watcher.notify.reconcile(&names, 1).unwrap();
        assert_eq!(watcher.notify.watches.len(), 1);
        let remaining = BTreeSet::from([paths::bytes(&second).to_vec()]);
        watcher.notify.reconcile(&remaining, 1).unwrap();
        std::fs::write(second.join("file"), b"next").unwrap();
        let edits = watcher.notify.read().unwrap();
        assert_eq!(watcher.changes(edits).unwrap().dirty, remaining);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn overlapping_worktree_and_git_walks_count_each_directory_once() {
        let dir = crate::pin::test_directory("foamy-github-overlap-");
        let metadata = dir.join("repo-data");
        std::fs::create_dir_all(metadata.join("refs")).unwrap();
        let mut found = BTreeSet::new();
        for (path, tree) in [(&dir, Tree::Worktree), (&metadata, Tree::Git)] {
            walk(
                paths::bytes(path),
                tree,
                &HashSet::new(),
                &mut found,
                &mut ScanBudget::new(),
                &mut MetadataCoverage::default(),
                3,
            )
            .unwrap();
        }
        assert_eq!(found.len(), 3);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn metadata_inputs_count_against_the_worktree_limit_before_further_scanning() {
        let dir = crate::pin::test_directory("foamy-github-metadata-limit-");
        let metadata = dir.join(".git");
        std::fs::create_dir_all(metadata.join("info")).unwrap();
        let worktree = BTreeSet::from([paths::bytes(&dir).to_vec()]);
        let result = WatchPlan::default().watch_input(
            paths::bytes(&metadata),
            paths::bytes(&metadata.join("info/exclude")),
            true,
            &worktree,
            &mut ScanBudget::with(1),
            1,
        );
        assert!(matches!(result, Err(Stop::Over)), "{result:?}");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn walks_skip_vanished_directories_and_respect_the_budget() {
        let mut found = BTreeSet::new();
        walk(
            b"/nonexistent/foamy-github",
            Tree::Worktree,
            &HashSet::new(),
            &mut found,
            &mut ScanBudget::new(),
            &mut MetadataCoverage::default(),
            DEFAULT_WATCHES,
        )
        .unwrap();
        assert_eq!(found.len(), 1);
        let dir = crate::pin::test_directory("foamy-github-walk-");
        for index in 0..100 {
            std::fs::create_dir_all(dir.join(format!("d{index}"))).unwrap();
        }
        let mut found = BTreeSet::new();
        let error = walk(
            paths::bytes(&dir),
            Tree::Worktree,
            &HashSet::new(),
            &mut found,
            &mut ScanBudget::with(10),
            &mut MetadataCoverage::default(),
            DEFAULT_WATCHES,
        )
        .unwrap_err();
        // The scan budget is a failure, never the directory count.
        let Stop::Failed(error) = error else {
            panic!("the scan limit was taken for the directory count");
        };
        assert!(error.to_string().contains("scan limit"));
        let mut found = BTreeSet::new();
        let over = walk(
            paths::bytes(&dir),
            Tree::Worktree,
            &HashSet::new(),
            &mut found,
            // One check for the root, then forty children take the count to 41.
            &mut ScanBudget::with(41),
            &mut MetadataCoverage::default(),
            40,
        )
        .unwrap_err();
        assert!(matches!(over, Stop::Over), "{over:?}");
        assert!(found.len() <= 41, "the walk went on past the limit");
        let error = discovery_with(
            &[Folder {
                path: paths::bytes(&dir).to_vec(),
                depth: 1,
            }],
            &mut ScanBudget::with(10),
        )
        .unwrap_err();
        assert!(error.to_string().contains("scan limit"));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
