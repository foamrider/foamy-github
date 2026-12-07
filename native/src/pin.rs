//! Pinned repositories, identities and the two sandboxes.
//!
//! A path can be renamed or swapped between a check and the Git commands
//! that follow, so the worktree and Git directories are opened once, the
//! identity is taken from those open directories, and every Git command of
//! that check runs in a private mount namespace (bubblewrap) where the
//! expected paths are bound to exactly those directories. Read commands of
//! untrusted repositories are further restricted (Landlock) to executing
//! only Git and its ELF interpreter.

use std::ffi::OsString;
use std::fs::File;
use std::io::{Read, Seek, Write};
use std::os::fd::{AsFd, AsRawFd, OwnedFd, RawFd};
use std::os::unix::ffi::OsStringExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};

use foamy_helper::sandbox::{Bwrap, ExecOnly};
use rustix::fs::{AtFlags, FileType, Mode, OFlags, StatxFlags};

use crate::error::{Error, Result, WithPath};
use crate::paths;
use crate::pystr;

// ---- the plugin cache ---------------------------------------------------------------

/// `$XDG_CACHE_HOME/foamy-github` (default `~/.cache/foamy-github`), created.
pub fn cache_dir() -> Result<Vec<u8>> {
    let base = match std::env::var_os("XDG_CACHE_HOME") {
        Some(value) if !value.is_empty() => value.into_vec(),
        _ => [paths::home(), b"/.cache".to_vec()].concat(),
    };
    let path = paths::join(&paths::normalize(&base), b"foamy-github");
    std::fs::create_dir_all(paths::os(&path)).at(&path)?;
    Ok(path)
}

/// A directory below the cache, created 0700 (`mkdir(mode=0o700, exist_ok=True)`).
pub fn private_dir(parent: &[u8], name: &[u8]) -> Result<Vec<u8>> {
    let path = paths::join(parent, name);
    match std::fs::DirBuilder::new()
        .mode(0o700)
        .create(paths::os(&path))
    {
        Ok(()) => Ok(path),
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(path),
        Err(error) => Err(Error::os(error, Some(&path))),
    }
}

fn random_suffix() -> Vec<u8> {
    const LETTERS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    let mut bytes = [0u8; 8];
    if File::open("/dev/urandom")
        .and_then(|mut file| file.read_exact(&mut bytes))
        .is_err()
    {
        let seed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.as_nanos() as u64)
            ^ std::process::id() as u64;
        bytes = seed.to_le_bytes();
    }
    bytes
        .iter()
        .map(|b| LETTERS[*b as usize % LETTERS.len()])
        .collect()
}

// ---- sandboxes ----------------------------------------------------------------------

static BWRAP: OnceLock<Option<Bwrap>> = OnceLock::new();

/// github_status's namespace (probed once): the whole filesystem read-only,
/// a fresh minimal /dev, its own PID (with /proc), IPC and UTS namespaces,
/// the network shared, dying with the helper. `None` without a working
/// bubblewrap.
pub fn bwrap() -> Option<&'static Bwrap> {
    BWRAP
        .get_or_init(|| Bwrap::find().map(Bwrap::readonly_host).filter(Bwrap::works))
        .as_ref()
}

static PULL_BWRAP: OnceLock<Option<Bwrap>> = OnceLock::new();

/// The namespace of a Pull all step's `git pull` in a trusted repository:
/// the host as it is (writable, devices included, as in a terminal), with
/// the pinned directories bound over their paths, so the pull reaches
/// exactly the checkout that was checked and nothing swapped in by name.
fn pull_bwrap() -> Option<&'static Bwrap> {
    PULL_BWRAP
        .get_or_init(|| {
            Bwrap::find()
                .map(|bwrap| bwrap.arg("--dev-bind").arg("/").arg("/").die_with_parent())
                .filter(Bwrap::works)
        })
        .as_ref()
}

/// Whether a trusted pull's namespace can be set up here.
pub fn pull_sandbox_works() -> bool {
    pull_bwrap().is_some()
}

/// Git restricted to executing itself (Landlock).
pub struct Sandbox {
    pub git: PathBuf,
    pub only: ExecOnly,
}

static LANDLOCK: OnceLock<Option<Sandbox>> = OnceLock::new();

/// The exec restriction for Git, probed once on first use; `None` where
/// Landlock is unavailable or doesn't bite (then the snapshot overrides
/// and the namespace overlay remain).
pub fn exec_only() -> Option<&'static Sandbox> {
    LANDLOCK
        .get_or_init(|| {
            ExecOnly::probe("git", &["--version"]).map(|(git, only)| Sandbox { git, only })
        })
        .as_ref()
}

static SELF_EXE: OnceLock<(OsString, Option<OwnedFd>)> = OnceLock::new();

/// How Git's trampoline (this helper's `exec-only`) is executed inside the
/// namespace: through an fd of this very executable, so an updated or
/// removed binary on disk doesn't matter.
pub fn trampoline() -> (OsString, Option<RawFd>) {
    let (path, fd) = SELF_EXE.get_or_init(|| {
        match rustix::fs::open(
            "/proc/self/exe",
            OFlags::RDONLY | OFlags::CLOEXEC,
            Mode::empty(),
        ) {
            Ok(fd) => (
                OsString::from(format!("/proc/self/fd/{}", fd.as_raw_fd())),
                Some(fd),
            ),
            Err(_) => (
                std::env::current_exe()
                    .map(PathBuf::into_os_string)
                    .unwrap_or_default(),
                None,
            ),
        }
    });
    (path.clone(), fd.as_ref().map(AsRawFd::as_raw_fd))
}

// ---- ssh_config.d inside the namespace --------------------------------------------

const SSH_INCLUDES: &str = "/etc/ssh/ssh_config.d";

type SshState = Vec<(Vec<u8>, i128, u64)>;

static SSH_COPY: Mutex<Option<(SshState, Vec<u8>)>> = Mutex::new(None);
static SSH_COPIES: Mutex<Vec<Vec<u8>>> = Mutex::new(Vec::new());

/// Removes every ssh_config.d copy this process made (at exit).
pub fn remove_ssh_copies() {
    let copies = std::mem::take(&mut *SSH_COPIES.lock().unwrap_or_else(|p| p.into_inner()));
    for copy in copies {
        let _ = std::fs::remove_dir_all(paths::os(&copy));
    }
}

/// A copy of /etc/ssh/ssh_config.d owned by the user, mounted over it.
///
/// The namespace maps only the user's own UID, so root-owned files show up
/// as owned by `nobody`, and ssh refuses any Include'd config that isn't
/// owned by root or the user: every ssh fetch failed. The copy holds the
/// same content (symlinks followed), so ssh reads the system's settings.
fn ssh_config_mounts() -> Result<Vec<OsString>> {
    let Ok(entries) = std::fs::read_dir(SSH_INCLUDES) else {
        return Ok(Vec::new());
    };
    let mut names: Vec<Vec<u8>> = Vec::new();
    for entry in entries {
        let Ok(entry) = entry else {
            return Ok(Vec::new());
        };
        let name = entry.file_name().into_vec();
        if name.ends_with(b".conf") {
            names.push(name);
        }
    }
    names.sort();
    let mut state = SshState::new();
    for name in &names {
        let path = [SSH_INCLUDES.as_bytes(), b"/", name].concat();
        let Ok(meta) = std::fs::metadata(paths::os(&path)) else {
            return Ok(Vec::new());
        };
        state.push((
            name.clone(),
            meta.mtime() as i128 * 1_000_000_000 + meta.mtime_nsec() as i128,
            meta.size(),
        ));
    }
    let mut cached = SSH_COPY.lock().unwrap_or_else(|p| p.into_inner());
    let fresh = cached.as_ref().is_some_and(|(seen, copy)| {
        *seen == state && std::fs::metadata(paths::os(copy)).is_ok_and(|m| m.is_dir())
    });
    if !fresh {
        let base = match std::env::var_os("XDG_RUNTIME_DIR") {
            Some(value) if !value.is_empty() => value.into_vec(),
            _ => cache_dir()?,
        };
        let base = private_dir(&base, b"foamy-github-ssh")?;
        let copy = make_temp_dir(&base, "ssh_config.d-")?;
        SSH_COPIES
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .push(copy.clone());
        for name in &names {
            let source = [SSH_INCLUDES.as_bytes(), b"/", name].concat();
            let mut data = Vec::new();
            match File::open(paths::os(&source)) {
                Ok(file) => {
                    if file.take(1 << 20).read_to_end(&mut data).is_err() {
                        continue;
                    }
                }
                Err(_) => continue, // unreadable for the user: ssh can't read it either
            }
            let target = [&copy[..], b"/", name].concat();
            let mut file = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o644)
                .open(paths::os(&target))
                .at(&target)?;
            file.write_all(&data).at(&target)?;
        }
        *cached = Some((state, copy)); // an older copy may still be in use: removed at exit
    }
    let copy = cached
        .as_ref()
        .map(|(_, copy)| copy.clone())
        .unwrap_or_default();
    Ok(vec![
        "--ro-bind".into(),
        OsString::from_vec(copy),
        SSH_INCLUDES.into(),
    ])
}

#[cfg(test)]
pub(crate) fn test_directory(prefix: &str) -> PathBuf {
    let owned = make_temp_dir(paths::bytes(&std::env::temp_dir()), prefix).unwrap();
    paths::os(&owned).to_path_buf()
}

/// `tempfile.mkdtemp(prefix=…, dir=…)`: a new 0700 directory.
fn make_temp_dir(directory: &[u8], prefix: &str) -> Result<Vec<u8>> {
    for _ in 0..100 {
        let path = [directory, b"/", prefix.as_bytes(), &random_suffix()].concat();
        match std::fs::DirBuilder::new()
            .mode(0o700)
            .create(paths::os(&path))
        {
            Ok(()) => return Ok(path),
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(Error::os(error, Some(&path))),
        }
    }
    Err(Error::os(
        std::io::Error::from_raw_os_error(libc::EEXIST),
        Some(directory),
    ))
}

// ---- identities ----------------------------------------------------------------------

// Linux btrfs_ioctl_fs_info_args is 1024 bytes. FS_INFO returns the filesystem
// UUID at offset 16, including for a directory in the top-level subvolume.
fn btrfs_uuid(fd: &OwnedFd) -> std::io::Result<u128> {
    let mut info = [0_u8; 1024];
    let request = libc::_IOR::<[u8; 1024]>(0x94, 31);
    // SAFETY: the kernel writes the fixed-size FS_INFO result to this buffer.
    if unsafe { libc::ioctl(fd.as_raw_fd(), request, info.as_mut_ptr()) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    let mut uuid = [0; 16];
    uuid.copy_from_slice(&info[16..32]);
    Ok(u128::from_be_bytes(uuid))
}

// STATX_SUBVOL (Linux 6.10) identifies the containing Btrfs tree. Its
// inode numbers and birth times can be identical in another snapshot.
const SUBVOL: u32 = 0x8000;

fn directory_identity(fd: &OwnedFd, legacy: bool) -> Result<String> {
    let flags = StatxFlags::BTIME | StatxFlags::INO | StatxFlags::from_bits_retain(SUBVOL);
    let stat = match rustix::fs::statx(fd, c"", AtFlags::EMPTY_PATH, flags) {
        Ok(stat) => stat,
        Err(rustix::io::Errno::NOSYS | rustix::io::Errno::OPNOTSUPP) => return Ok(String::new()),
        Err(error) => return Err(error.into()),
    };
    let uuid = if !legacy
        && i128::from(rustix::fs::fstatfs(fd)?.f_type) == i128::from(libc::BTRFS_SUPER_MAGIC)
    {
        match btrfs_uuid(fd) {
            Ok(uuid) => Some(uuid),
            // An ioctl may be unavailable under user-mode emulation.
            // Keep read-only status usable without offering a device-based pin.
            Err(e)
                if matches!(
                    e.raw_os_error(),
                    Some(libc::ENOTTY | libc::EOPNOTSUPP | libc::ENOSYS)
                ) =>
            {
                return Ok(String::new());
            }
            Err(e) => return Err(Error::os(e, None)),
        }
    } else {
        None
    };
    Ok(stat_identity(&stat, uuid))
}

fn stat_identity(stat: &rustix::fs::Statx, uuid: Option<u128>) -> String {
    let required = (StatxFlags::BTIME | StatxFlags::INO).bits();
    let born =
        i128::from(stat.stx_btime.tv_sec) * 1_000_000_000 + i128::from(stat.stx_btime.tv_nsec);
    if stat.stx_mask & required != required || born <= 0 {
        return String::new();
    }
    let volume = if let Some(uuid) = uuid {
        if stat.stx_mask & SUBVOL == 0 || stat.stx_subvol == 0 || uuid == 0 {
            return String::new();
        }
        format!("b{uuid:032x}.{}", stat.stx_subvol)
    } else {
        rustix::fs::makedev(stat.stx_dev_major, stat.stx_dev_minor).to_string()
    };
    format!("{volume}:{}:{born}", stat.stx_ino)
}

fn combined_identity(parts: Vec<String>) -> String {
    if !parts.is_empty() && parts.iter().all(|part| !part.is_empty()) {
        parts.join("|")
    } else {
        String::new()
    }
}

/// At most `limit` bytes of a regular file; links, FIFOs and devices read empty.
pub fn read_bounded(path: &[u8], limit: usize) -> Vec<u8> {
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let Ok(fd) = rustix::fs::open(paths::os(path), flags, Mode::empty()) else {
        return Vec::new();
    };
    if !rustix::fs::fstat(&fd)
        .is_ok_and(|stat| FileType::from_raw_mode(stat.st_mode) == FileType::RegularFile)
    {
        return Vec::new();
    }
    read_once(&fd, limit).unwrap_or_default()
}

fn read_once(fd: &OwnedFd, limit: usize) -> Result<Vec<u8>> {
    let mut buffer = vec![0u8; limit];
    let n = loop {
        match rustix::io::read(fd, &mut buffer) {
            Ok(n) => break n,
            Err(rustix::io::Errno::INTR) => continue,
            Err(errno) => return Err(errno.into()),
        }
    };
    buffer.truncate(n);
    Ok(buffer)
}

/// The repository's Git dir and common dir, read from files (no Git process).
pub fn git_directories(repo: &[u8]) -> Vec<Vec<u8>> {
    let dot_git = paths::join(repo, b".git");
    let is_dir = std::fs::metadata(paths::os(&dot_git)).is_ok_and(|m| m.is_dir());
    let is_link =
        std::fs::symlink_metadata(paths::os(&dot_git)).is_ok_and(|m| m.file_type().is_symlink());
    let git_dir = if is_dir && !is_link {
        dot_git
    } else {
        let data = read_bounded(&dot_git, crate::git::MAX_METADATA_BYTES);
        let first = data.split(|&b| b == b'\n').next().unwrap_or_default();
        let Some(rest) = first.strip_prefix(b"gitdir: ") else {
            return Vec::new();
        };
        paths::realpath(&paths::normalize(&paths::join(
            repo,
            &pystr::strip_bytes(rest),
        )))
    };
    let mut directories = vec![git_dir.clone()];
    let common = pystr::strip_bytes(&read_bounded(
        &paths::join(&git_dir, b"commondir"),
        crate::git::MAX_METADATA_BYTES,
    ));
    if !common.is_empty() {
        directories.push(paths::realpath(&paths::normalize(&paths::join(
            &git_dir, &common,
        ))));
    }
    directories
}

/// Re-open the path with the same directory checks used when the job started.
pub fn repository_identity(repo: &[u8]) -> String {
    match pin_readonly(repo) {
        Ok(Some(pin)) => pin.identity,
        _ => String::new(),
    }
}

// ---- pins ----------------------------------------------------------------------------

/// A repository's directories, opened once (see the module doc).
#[derive(Clone)]
pub struct Pin {
    /// (open directory, the path it is bound to); [0] is the worktree.
    binds: Vec<(Arc<OwnedFd>, Vec<u8>)>,
    /// Whether the Git and common directories are bound writable (fetch and
    /// trusted checks) or read-only (untrusted status, watch and identity).
    writable_git: bool,
    /// A trusted pull ([`Pin::for_pull`]): the worktree bound writable too,
    /// in the writable host namespace.
    pull: bool,
    pub identity: String,
    /// Frozen file contents and mount destinations, after the directory binds.
    extra: Vec<(Arc<[u8]>, Vec<u8>)>,
    /// Entries without mountpoints: directory index in binds and basename.
    absent: Vec<(usize, &'static [u8])>,
    /// GIT_DIR, GIT_COMMON_DIR, GIT_WORK_TREE: Git never rediscovers.
    env: Vec<(&'static str, Vec<u8>)>,
}

pub(crate) fn open_directory_at(dir: Option<&OwnedFd>, path: &[u8]) -> Result<OwnedFd> {
    let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
    let result = match dir {
        Some(dir) => rustix::fs::openat(dir, paths::os(path), flags, Mode::empty()),
        None => rustix::fs::open(paths::os(path), flags, Mode::empty()),
    };
    result.at(path)
}

/// Bubblewrap 0.9 cannot set up a bind destination below an absolute symlink.
fn metadata_directory(base: &[u8], pointer: &[u8]) -> Result<(OwnedFd, Vec<u8>)> {
    let path = paths::normpath(&paths::join(base, pointer));
    // Keep the leaf for the no-follow open; use the same physical parent for
    // that open, the fd mount destination, and Git's environment.
    let parent = paths::parent(&path);
    let parent = std::fs::canonicalize(paths::os(&parent)).at(&parent)?;
    let path = paths::join(&parent.into_os_string().into_vec(), &paths::name(&path));
    let fd = open_directory_at(None, &path)?;
    Ok((fd, path))
}

/// A small regular file inside an open directory, never following a link;
/// `None` when it doesn't exist.
pub fn read_at(dir: &OwnedFd, name: &[u8], limit: usize) -> Result<Option<Vec<u8>>> {
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let fd = match rustix::fs::openat(dir, paths::os(name), flags, Mode::empty()) {
        Ok(fd) => fd,
        Err(rustix::io::Errno::NOENT) => return Ok(None),
        Err(errno) => {
            return Err(Error::Os {
                errno: errno.raw_os_error(),
                path: Some(name.to_vec()),
            });
        }
    };
    let stat = rustix::fs::fstat(&fd)?;
    if FileType::from_raw_mode(stat.st_mode) != FileType::RegularFile {
        let mut message = b"Unexpected ".to_vec();
        message.extend_from_slice(name);
        message.extend_from_slice(b". Open the repository in lazygit.");
        return Err(Error::Inspection(message));
    }
    Ok(Some(read_once(&fd, limit)?))
}

/// Opens the worktree and its Git directories once and freezes how Git
/// finds them; `None` without bubblewrap (callers then fail closed).
pub fn pin_repository(repo: &[u8]) -> Result<Option<Pin>> {
    pin_with(repo, true)
}

/// Like [`pin_repository`], with the Git and common directories bound
/// read-only (`--ro-bind-fd`) for untrusted read-only commands.
pub fn pin_readonly(repo: &[u8]) -> Result<Option<Pin>> {
    pin_with(repo, false)
}

fn pin_with(repo: &[u8], writable_git: bool) -> Result<Option<Pin>> {
    if bwrap().is_none() {
        return Ok(None);
    }
    let mut opened: Vec<(Arc<OwnedFd>, Vec<u8>)> = Vec::new();
    let mut extra = Vec::new();
    let worktree = Arc::new(open_directory_at(None, repo)?);
    opened.push((worktree.clone(), repo.to_vec()));
    let (git_dir, git_path) = match open_directory_at(Some(&worktree), b".git") {
        Ok(fd) => (fd, paths::join(repo, b".git")),
        Err(error) if error.errno() == Some(libc::ENOTDIR) => {
            // A .git file (linked worktree, separate Git dir).
            let pointer =
                read_at(&worktree, b".git", crate::git::MAX_METADATA_BYTES)?.unwrap_or_default();
            let first = pointer.split(|&b| b == b'\n').next().unwrap_or_default();
            let Some(rest) = first.strip_prefix(b"gitdir: ") else {
                return Err(Error::inspection(
                    "Could not find the repository's Git directory. Open it in lazygit.",
                ));
            };
            let (fd, git_path) = metadata_directory(repo, &pystr::strip_bytes(rest))?;
            extra.push((Arc::from(pointer), paths::join(repo, b".git")));
            (fd, git_path)
        }
        Err(error) => return Err(error),
    };
    let git_dir = Arc::new(git_dir);
    opened.push((git_dir.clone(), git_path.clone()));
    let mut common_path = git_path.clone();
    if let Some(commondir) = read_at(&git_dir, b"commondir", crate::git::MAX_METADATA_BYTES)? {
        let (common, path) = metadata_directory(&git_path, pystr::strip_ascii(&commondir))?;
        common_path = path;
        opened.push((Arc::new(common), common_path.clone()));
        extra.push((Arc::from(commondir), paths::join(&git_path, b"commondir")));
    }
    let identity = combined_identity(
        opened
            .iter()
            .map(|(fd, _)| directory_identity(fd, false))
            .collect::<Result<Vec<_>>>()?,
    );
    let env = vec![
        ("GIT_DIR", git_path),
        ("GIT_COMMON_DIR", common_path),
        ("GIT_WORK_TREE", repo.to_vec()),
    ];
    Ok(Some(Pin {
        binds: opened,
        writable_git,
        pull: false,
        identity,
        extra,
        env,
        absent: Vec::new(),
    }))
}

impl Pin {
    /// Only migration compares the old device-based identity. Both forms
    /// describe the same open directories, even if their paths are replaced.
    pub fn matches_legacy(&self, identity: &str) -> Result<bool> {
        let parts = self
            .binds
            .iter()
            .map(|(fd, _)| directory_identity(fd, true))
            .collect::<Result<Vec<_>>>()?;
        Ok(combined_identity(parts) == identity)
    }

    /// Overlay config in the exact directories bwrap will mount. A writable
    /// common directory allows bwrap to create the main config mountpoint.
    pub fn with_config(&self, data: Vec<u8>) -> Result<Pin> {
        let mut overlay = self.clone();
        let common = self.binds.len() - 1;
        overlay.config_mount(common, b"config", data.into(), self.writable_git)?;
        for index in 1..self.binds.len() {
            overlay.config_mount(index, b"config.worktree", Arc::from([]), false)?;
        }
        Ok(overlay)
    }

    fn config_mount(
        &mut self,
        index: usize,
        name: &'static [u8],
        data: Arc<[u8]>,
        create: bool,
    ) -> Result<()> {
        if self.entry_exists(index, name)? || create {
            self.extra
                .push((data, paths::join(&self.binds[index].1, name)));
        } else {
            self.absent.push((index, name));
        }
        Ok(())
    }

    fn entry_exists(&self, index: usize, name: &[u8]) -> Result<bool> {
        let (dir, path) = &self.binds[index];
        match rustix::fs::statat(dir, paths::os(name), AtFlags::SYMLINK_NOFOLLOW) {
            Ok(_) => Ok(true),
            Err(rustix::io::Errno::NOENT) => Ok(false),
            Err(errno) => Err(Error::os(errno, Some(&paths::join(path, name)))),
        }
    }

    pub fn verify_absent(&self) -> Result<()> {
        for &(index, name) in &self.absent {
            if self.entry_exists(index, name)? {
                return Err(Error::inspection(
                    "The repository changed during the check. Try Refresh again.",
                ));
            }
        }
        Ok(())
    }

    /// The open Git and common directories (each once).
    pub fn git_fds(&self) -> Vec<&OwnedFd> {
        let mut seen: Vec<RawFd> = Vec::new();
        let mut out = Vec::new();
        for (fd, _) in &self.binds[1..] {
            if !seen.contains(&fd.as_raw_fd()) {
                seen.push(fd.as_raw_fd());
                out.push(fd.as_ref());
            }
        }
        out
    }

    /// Directory binds, ancestors first (a later bind of a parent would hide
    /// an earlier child, e.g. <common>/worktrees/<name> below <common>). The
    /// worktree is always bound read-only; the Git and common directories are
    /// writable only when `writable_git` is set. A pull's pin binds all of
    /// them writable.
    pub fn mounts(&self) -> Result<Vec<(&'static str, RawFd, Vec<u8>)>> {
        mounts(
            &self
                .binds
                .iter()
                .map(|(fd, path)| (fd.as_raw_fd(), path.clone()))
                .collect::<Vec<_>>(),
            self.writable_git,
            self.pull,
        )
    }

    /// `bwrap <namespace> <ssh copy> <binds> <files> --`.
    pub fn prefix(&self, data_files: &mut Vec<File>) -> Result<Vec<OsString>> {
        self.verify_absent()?;
        let bwrap = if self.pull { pull_bwrap() } else { bwrap() };
        let bwrap = bwrap.ok_or_else(|| Error::inspection("Automatic fetch needs bubblewrap (bwrap) to run safely. Fetch this repository in lazygit."))?;
        let mut argv = bwrap.argv::<[&str; 0], &str>([]);
        argv.extend(ssh_config_mounts()?);
        for (option, fd, path) in self.mounts()? {
            argv.push(option.into());
            argv.push(fd.to_string().into());
            argv.push(OsString::from_vec(path));
        }
        // Each bwrap consumes its own descriptor from offset zero. The kernel
        // releases it at close, including on SIGKILL and failed launches.
        for (data, destination) in &self.extra {
            let fd = rustix::fs::memfd_create("foamy-git", rustix::fs::MemfdFlags::CLOEXEC)?;
            let mut file = File::from(fd);
            file.write_all(data).at(destination)?;
            file.rewind().at(destination)?;
            argv.extend([
                "--perms".into(),
                "0600".into(),
                "--ro-bind-data".into(),
                file.as_raw_fd().to_string().into(),
                OsString::from_vec(destination.clone()),
            ]);
            data_files.push(file);
        }
        if let Some(dir) = self.chdir() {
            argv.push("--chdir".into());
            argv.push(OsString::from_vec(dir.to_vec()));
        }
        argv.push("--".into());
        Ok(argv)
    }

    /// For a pull in a repository whose Git directory is a plain `.git`
    /// inside the worktree: the worktree path bubblewrap changes into, right
    /// after binding the pinned directories there. Git then finds `.git`
    /// from its current directory, the pinned worktree, with no `-C`,
    /// `GIT_DIR`, `GIT_COMMON_DIR` or `GIT_WORK_TREE` naming the path, so a
    /// rename of the checkout during the pull doesn't redirect it. Linked
    /// worktrees and separate Git directories keep the names (`None`).
    pub fn chdir(&self) -> Option<&[u8]> {
        let plain = self.binds.len() == 2
            && self.extra.is_empty()
            && self.binds[1].1 == paths::join(&self.binds[0].1, b".git");
        (self.pull && plain).then_some(self.binds[0].1.as_slice())
    }

    /// The worktree and Git directory a pull in this pin must work in, as
    /// Git names them (symlinks resolved; bubblewrap binds through them).
    pub fn work_paths(&self) -> (Vec<u8>, Vec<u8>) {
        (
            paths::realpath(&self.binds[0].1),
            paths::realpath(&self.binds[1].1),
        )
    }

    pub fn fds(&self) -> Vec<RawFd> {
        self.binds
            .iter()
            .map(|(fd, _)| fd.as_fd().as_raw_fd())
            .collect()
    }

    pub fn env(&self) -> Vec<(&'static str, OsString)> {
        self.env
            .iter()
            .map(|(key, value)| (*key, OsString::from_vec(value.clone())))
            .collect()
    }

    /// A view of this pin whose Git and common directories are also read-only.
    pub fn read_only(&self) -> Pin {
        Pin {
            writable_git: false,
            pull: false,
            ..self.clone()
        }
    }

    /// A view of this pin for `git pull` in a trusted repository: the same
    /// opened directories, all writable, in the writable host namespace.
    pub fn for_pull(&self) -> Pin {
        Pin {
            writable_git: true,
            pull: true,
            ..self.clone()
        }
    }
}

fn mounts(
    binds: &[(RawFd, Vec<u8>)],
    writable_git: bool,
    writable_worktree: bool,
) -> Result<Vec<(&'static str, RawFd, Vec<u8>)>> {
    let mut entries: Vec<(&'static str, RawFd, Vec<u8>)> = binds
        .iter()
        .enumerate()
        .map(|(index, (fd, path))| {
            (
                if (index == 0 && !writable_worktree) || (index > 0 && !writable_git) {
                    "--ro-bind-fd"
                } else {
                    "--bind-fd"
                },
                *fd,
                path.clone(),
            )
        })
        .collect();
    entries.sort_by_key(|entry| paths::part_count(&entry.2)); // stable: keeps each mode
    for later in 0..entries.len() {
        for earlier in 0..later {
            if entries[later].2 != entries[earlier].2
                && paths::is_relative_to(&entries[earlier].2, &entries[later].2)
            {
                return Err(Error::inspection(
                    "Could not pin the repository's directories. Open it in lazygit.",
                ));
            }
        }
    }
    Ok(entries)
}

/// The identity of the repository at `path` now, from a fresh pin ("").
pub fn current_identity(path: &[u8]) -> String {
    if path.first() != Some(&b'/') {
        return String::new();
    }
    repository_identity(&paths::realpath(path))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mounts_are_ancestor_first_and_respect_read_only_mode() {
        let binds = vec![
            (10, b"/r/wt".to_vec()),
            (11, b"/r/main/.git/worktrees/wt".to_vec()),
            (12, b"/r/main/.git".to_vec()),
        ];
        let entries = mounts(&binds, true, false).unwrap();
        let order: Vec<&[u8]> = entries.iter().map(|entry| entry.2.as_slice()).collect();
        assert_eq!(
            order,
            [&b"/r/wt"[..], b"/r/main/.git", b"/r/main/.git/worktrees/wt"]
        );
        assert_eq!(entries[0].0, "--ro-bind-fd");
        assert_eq!(entries[1].0, "--bind-fd");
        assert_eq!(entries[2].0, "--bind-fd");
        let ro_entries = mounts(&binds, false, false).unwrap();
        assert!(
            ro_entries.iter().all(|entry| entry.0 == "--ro-bind-fd"),
            "read-only pins must mount worktree, commondir and gitdir with --ro-bind-fd"
        );
        let pull_entries = mounts(&binds, true, true).unwrap();
        assert!(
            pull_entries.iter().all(|entry| entry.0 == "--bind-fd"),
            "a pull's pin must mount the worktree and its Git directories writable"
        );
    }

    #[test]
    fn btrfs_trust_survives_device_renumbering_but_not_a_different_tree() {
        let mut stat =
            rustix::fs::statx(rustix::fs::CWD, ".", AtFlags::empty(), StatxFlags::BTIME).unwrap();
        stat.stx_mask = (StatxFlags::BTIME | StatxFlags::INO).bits() | SUBVOL;
        stat.stx_btime.tv_sec = 42;
        stat.stx_ino = 100;
        stat.stx_subvol = 257;
        stat.stx_dev_minor = 54;
        let approved = stat_identity(&stat, Some(1));
        assert!(!approved.is_empty());
        stat.stx_dev_minor = 55;
        assert_eq!(
            stat_identity(&stat, Some(1)),
            approved,
            "remount invalidated approval"
        );
        assert_ne!(stat_identity(&stat, Some(2)), approved);
        stat.stx_subvol += 1;
        assert_ne!(stat_identity(&stat, Some(1)), approved);
        stat.stx_mask &= !SUBVOL;
        assert!(stat_identity(&stat, Some(1)).is_empty());
    }

    #[test]
    fn identity_needs_a_birth_time_in_every_part() {
        assert_eq!(
            combined_identity(vec!["1:2:3".into(), "4:5:6".into()]),
            "1:2:3|4:5:6"
        );
        assert_eq!(combined_identity(vec!["1:2:3".into(), String::new()]), "");
        assert_eq!(combined_identity(Vec::new()), "");
    }

    #[test]
    fn hostile_files_read_as_nothing_and_never_block() {
        // Untrusted repositories choose what `.gitattributes`, `.lfsconfig`,
        // the `.git` pointer and `commondir` are: a FIFO must not stop the
        // scan, and an endless file must not fill memory.
        let dir = test_directory("foamy-github-read-");
        std::fs::write(dir.join("file"), b"0123456789").unwrap();
        std::os::unix::fs::symlink(dir.join("file"), dir.join("link")).unwrap();
        rustix::fs::mkfifoat(rustix::fs::CWD, dir.join("fifo"), Mode::RUSR | Mode::WUSR).unwrap();
        let base = paths::bytes(&dir).to_vec();
        // On its own thread: an open without O_NONBLOCK waits for a writer
        // forever, and the test must fail, not hang.
        let (done, wait) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let at = |name: &str| [&base[..], b"/", name.as_bytes()].concat();
            let fd = open_directory_at(None, &base).unwrap();
            let _ = done.send((
                [
                    read_bounded(&at("file"), 4),
                    read_bounded(&at("file"), 64),
                    read_bounded(&at("link"), 64),
                    read_bounded(&at("fifo"), 64),
                    read_bounded(&at("missing"), 64),
                    read_bounded(b"/dev/zero", 64),
                ],
                read_at(&fd, b"file", 4).unwrap(),
                read_at(&fd, b"missing", 4).unwrap(),
                read_at(&fd, b"link", 4).is_err(),
                read_at(&fd, b"fifo", 4).is_err(),
            ));
        });
        let (bounded, file, missing, link_refused, fifo_refused) =
            match wait.recv_timeout(std::time::Duration::from_secs(5)) {
                Ok(results) => results,
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => panic!("reading a FIFO blocked"),
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                    panic!("the reader thread panicked (see above)")
                }
            };
        assert_eq!(bounded[0], b"0123");
        assert_eq!(bounded[1], b"0123456789");
        for (name, data) in ["link", "fifo", "missing", "/dev/zero"]
            .iter()
            .zip(&bounded[2..])
        {
            assert!(data.is_empty(), "{name}");
        }
        assert_eq!(file.as_deref(), Some(&b"0123"[..]));
        assert_eq!(missing, None);
        assert!(link_refused, "read_at followed a symlink");
        assert!(fifo_refused, "read_at read a FIFO");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
