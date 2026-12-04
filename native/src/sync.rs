//! Fetching (automatic, all repositories) and push/pull (explicit, one).

use std::ffi::OsString;
use std::sync::Arc;
use std::time::Duration;

use foamy_helper::lock::FileLock;

use crate::config::{self, LOCAL_ORIGIN, Policy};
use crate::error::{Error, Result};
use crate::git::{self, Finished, Run};
use crate::json::{Json, Obj};
use crate::paths;
use crate::pin::{self, Pin};
use crate::pystr;
use crate::status::{self, Folder, Repository, Trust};

const FETCH_TIMEOUT_SECONDS: u64 = 30;
const PULL_TIMEOUT_SECONDS: u64 = 30 * 60;
const FETCH_RETRY_DELAYS: [u64; 2] = [2, 5];
const FETCH_PATHS: [&[u8]; 17] = [
    b"objects",
    b"objects/pack",
    b"objects/info",
    b"objects/info/alternates",
    b"refs",
    b"refs/remotes",
    b"refs/remotes/origin",
    b"refs/tags",
    b"packed-refs",
    b"shallow",
    b"FETCH_HEAD",
    b"reftable",
    b"logs",
    b"logs/refs",
    b"logs/refs/remotes",
    b"logs/refs/remotes/origin",
    b"info",
];

fn failure(repo: &Repository, attempts: u64, message: &[u8]) -> Json {
    Json::Obj(
        Obj::new()
            .with("path", repo.path.clone())
            .with("name", repo.name.clone())
            .with("label", repo.label.clone())
            .with("ok", false)
            .with("operation", "fetch")
            .with("attempts", attempts)
            .with("message", pystr::truncate(message, 240)),
    )
}

/// Refuses to fetch when a path the fetch reads or writes in the Git or
/// common directory is a symlink or not the user's own (Git would follow
/// it into another repository). Untrusted repositories also may not use
/// objects/info/alternates.
fn check_fetch_paths(pin: &Pin, untrusted: bool) -> Result<()> {
    let uid = rustix::process::getuid().as_raw();
    for fd in pin.git_fds() {
        for &name in &FETCH_PATHS {
            let stat = match rustix::fs::statat(
                fd,
                paths::os(name),
                rustix::fs::AtFlags::SYMLINK_NOFOLLOW,
            ) {
                Ok(stat) => stat,
                Err(rustix::io::Errno::NOENT) => continue,
                Err(rustix::io::Errno::NOTDIR) => {
                    return Err(Error::Inspection(
                        [
                            b"Automatic fetch skipped: unexpected ",
                            name,
                            b" in the Git directory. Fetch it in lazygit.",
                        ]
                        .concat(),
                    ));
                }
                Err(errno) => {
                    return Err(Error::Os {
                        errno: errno.raw_os_error(),
                        path: Some(name.to_vec()),
                    });
                }
            };
            let is_link =
                rustix::fs::FileType::from_raw_mode(stat.st_mode) == rustix::fs::FileType::Symlink;
            if is_link || stat.st_uid != uid {
                return Err(Error::Inspection(
                    [
                        b"Automatic fetch skipped: ",
                        name,
                        b" in the Git directory is a symlink or not yours. Fetch it in lazygit.",
                    ]
                    .concat(),
                ));
            }
            if untrusted && name == b"objects/info/alternates" {
                return Err(Error::inspection(
                    "Automatic fetch skipped: the repository borrows objects from another one (objects/info/alternates). Fetch it in lazygit.",
                ));
            }
        }
    }
    Ok(())
}

fn fetch_args(policy: &Policy) -> Vec<&[u8]> {
    let mut args: Vec<&[u8]> = vec![b"fetch", b"--quiet", b"--prune"];
    args.extend(policy.fetch_args.iter().map(|a| a.as_bytes()));
    args.push(b"origin");
    args
}

/// Fetches an untrusted repository with its own config replaced: Git runs
/// in the pinned namespace with a read-only minimal config over
/// <commondir>/config (and config.worktree): the snapshot's remote URLs,
/// origin refspecs and tag option, repository format/extensions and
/// partial-clone keys. The user's own config is read natively. `Ok(None)`
/// without any origin URL in the snapshot.
fn overlay_fetch(repo: &Repository, policy: &Policy) -> Result<Option<Finished>> {
    let entries = &policy.snapshot;
    let has_origin = entries.iter().any(|entry| {
        let local = matches!(entry.scope.as_slice(), b"local" | b"worktree");
        let trusted = matches!(entry.scope.as_slice(), b"system" | b"global" | b"command");
        (local || trusted)
            && config::canonical_key(&entry.key) == b"remote.origin.url"
            && (trusted || entry.value.is_some())
    });
    if !has_origin {
        return Ok(None);
    }
    let minimal = config::overlay_config(entries, true);
    let Some(pin) = policy.pin.as_deref() else {
        return Err(Error::inspection(
            "Automatic fetch needs bubblewrap (bwrap) to run safely. Fetch this repository in lazygit.",
        ));
    };
    let overlay = pin.with_config(config::config_text(&minimal))?;
    let readonly = overlay.read_only();
    check_fetch_paths(pin, true)?;
    // The origin as Git will use it (the user's insteadOf applied): a
    // local path or file:// would read another repository on this
    // machine, chosen by the repository, so only trusted ones fetch those.
    let asked = git::run_git(
        &Run::new(&repo.path, &[b"ls-remote", b"--get-url", b"origin"])
            .sandbox(true)
            .pin(Some(&readonly)),
    )?;
    if !asked.success() {
        // Git failed or was killed before it said which origin it would
        // use: that is no local origin, and trust would not help.
        return Err(Error::Inspection(git::concise_error(
            Some(&asked),
            "Could not read the origin remote. Check it in lazygit, then refresh.",
        )));
    }
    let effective = pystr::strip_bytes(&asked.stdout);
    if effective.is_empty() || config::is_local_url(&effective) {
        return Err(Error::inspection(LOCAL_ORIGIN));
    }
    let mut env = policy.fetch_env.clone();
    if std::env::var_os("GIT_SSH_COMMAND").is_none() && std::env::var_os("GIT_SSH").is_none() {
        let configured = git::run_git(
            &Run::new(&repo.path, &[b"config", b"--get", b"core.sshCommand"])
                .sandbox(true)
                .pin(Some(&readonly)),
        )?;
        if !configured.success() || pystr::strip_bytes(&configured.stdout).is_empty() {
            // Else the user's own core.sshCommand.
            env.push(("GIT_SSH_COMMAND".into(), "ssh -o BatchMode=yes".into()));
        }
    }
    let completed = git::run_git(
        &Run::new(&repo.path, &fetch_args(policy))
            .timeout(FETCH_TIMEOUT_SECONDS)
            .config(&policy.fetch)
            .env(&env)
            .pin(Some(&overlay)),
    )?;
    if completed.success() && pin::repository_identity(&repo.path) != pin.identity {
        return Ok(Some(Finished {
            code: 1,
            stdout: Vec::new(),
            stderr: b"error: the repository was moved or replaced during the fetch; try again"
                .to_vec(),
        }));
    }
    Ok(Some(completed))
}

/// Fetches one repository; any failure becomes this repository's result.
pub fn fetch_repository(repo: &Repository, trust: &Trust) -> Json {
    match fetch_inner(repo, trust) {
        Ok(result) => result,
        Err(error) => failure(repo, 0, &error.text()),
    }
}

fn fetch_inner(repo: &Repository, trust: &Trust) -> Result<Json> {
    // Pin first; the trust check, the snapshot and every Git command then
    // go through that one pin.
    let mut pin = status::trusted_pin(&repo.path, trust)?;
    let untrusted = pin.is_none();
    if untrusted {
        pin = pin::pin_repository(&repo.path)?;
    }
    let Some(pin) = pin else {
        return Ok(failure(repo, 0, b"Automatic fetch needs bubblewrap (bwrap) to run safely. Fetch this repository in lazygit."));
    };
    let pin = Arc::new(pin);
    Ok(fetch_pinned(repo, pin, untrusted))
}

fn fetch_pinned(repo: &Repository, pin: Arc<Pin>, untrusted: bool) -> Json {
    let policy = if untrusted {
        match config::repository_policy(&repo.path, Some(pin.clone())) {
            Ok(policy) => policy,
            Err(error) => return failure(repo, 0, &error.text()),
        }
    } else {
        Policy::trusted(pin.clone())
    };
    let readonly = pin.read_only();
    let mut remote_run = policy.run(&repo.path, &[b"remote", b"get-url", b"origin"]);
    if untrusted {
        remote_run = remote_run.pin(Some(&readonly));
    }
    let remote = git::run_git(&remote_run).ok();
    if !remote.as_ref().is_some_and(Finished::success) {
        // Missing local configuration cannot be fixed by retrying a fetch.
        return failure(
            repo,
            0,
            &git::concise_error(
                remote.as_ref(),
                "Could not read the origin remote. Check it in lazygit, then refresh.",
            ),
        );
    }
    let mut completed: Option<Finished> = None;
    let mut attempts = 0u64;
    // Bounded retries inside a small pool: one flaky remote can't stall
    // every other repository or create a credential storm.
    for delay in FETCH_RETRY_DELAYS.iter().map(Some).chain([None]) {
        attempts += 1;
        let result = if policy.sandboxed {
            overlay_fetch(repo, &policy)
        } else {
            check_fetch_paths(&pin, false).and_then(|()| {
                git::run_git(
                    &Run::new(&repo.path, &fetch_args(&policy))
                        .timeout(FETCH_TIMEOUT_SECONDS)
                        .config(&policy.fetch)
                        .env(&policy.fetch_env)
                        .pin(policy.pin.as_deref()),
                )
                .map(Some)
            })
        };
        completed = match result {
            Ok(completed) => completed,
            Err(error) if error.is_inspection() => return failure(repo, attempts, &error.text()),
            Err(_) => None,
        };
        if completed.as_ref().is_some_and(Finished::success) {
            return Json::Obj(
                Obj::new()
                    .with("path", repo.path.clone())
                    .with("name", repo.name.clone())
                    .with("label", repo.label.clone())
                    .with("ok", true)
                    .with("attempts", attempts),
            );
        }
        if let Some(delay) = delay {
            std::thread::sleep(Duration::from_secs(*delay));
        }
    }
    Json::Obj(
        Obj::new()
            .with("path", repo.path.clone())
            .with("name", repo.name.clone())
            .with("label", repo.label.clone())
            .with("ok", false)
            .with("operation", "fetch")
            .with(
                "message",
                git::concise_error(completed.as_ref(), "fetch failed"),
            )
            .with("attempts", attempts),
    )
}

// ---- the sync lock and marker ----------------------------------------------------------

fn busy() -> Obj {
    Obj::new()
        .with("ok", false)
        .with("busy", true)
        .with("message", "Repository synchronization is already running")
}

fn lock() -> Result<Option<FileLock>> {
    let path = paths::join(&pin::cache_dir()?, b"sync.lock");
    FileLock::try_exclusive(paths::os(&path)).map_err(|error| Error::os(error, Some(&path)))
}

fn write_marker() -> Result<()> {
    let path = status::syncing_path()?;
    std::fs::write(paths::os(&path), format!("{}\n", std::process::id()))
        .map_err(|error| Error::os(error, Some(&path)))
}

/// Removes the `syncing` marker if it is this process's.
pub fn remove_marker() {
    if let Ok(path) = status::syncing_path()
        && let Ok(text) = std::fs::read(paths::os(&path))
        && pystr::strip_ascii(&text) == std::process::id().to_string().as_bytes()
    {
        let _ = std::fs::remove_file(paths::os(&path));
    }
}

struct Marker;

impl Drop for Marker {
    fn drop(&mut self) {
        remove_marker();
    }
}

fn now() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64)
}

/// `fetch`: every repository, at most four at a time; the result is cached
/// in sync-state.json (atomically, 0600).
pub fn synchronize(folders: &[Folder], trust: &Trust) -> Result<Obj> {
    let Some(_lock) = lock()? else {
        return Ok(busy());
    };
    write_marker()?;
    let _marker = Marker;
    let repositories = status::collect_repositories(folders)?;
    let now = now();
    let previous = status::read_sync_state()?;
    let results = status::parallel(&repositories, |repo| fetch_repository(repo, trust));
    // A stop signal kills Git before the process exits, so the fetches it
    // cut short fail at once; such failures must not replace the cache.
    git::wait_if_terminating();
    let failures: Vec<Json> = results
        .into_iter()
        .filter(|result| !matches!(result, Json::Obj(object) if object.get("ok") == Some(&Json::Bool(true))))
        .collect();
    let last_success = if failures.is_empty() {
        Json::Int(now)
    } else {
        previous.get("lastSuccess").cloned().unwrap_or(Json::Int(0))
    };
    let ok = failures.is_empty();
    let state = Obj::new()
        .with("lastAttempt", now)
        .with("lastSuccess", last_success)
        .with("mode", "fetch")
        .with(
            "folders",
            Json::Arr(folders.iter().map(Folder::json).collect()),
        )
        .with("failures", Json::Arr(failures));
    let mut text = status::encode_payload(&Json::Obj(state.clone()))?;
    text.push(b'\n');
    let path = status::state_path()?;
    foamy_helper::fs::write_atomic(paths::os(&path), &text, 0o600)
        .map_err(|error| Error::os(error, Some(&path)))?;
    let mut payload = Obj::new().with("ok", ok);
    payload.0.extend(state.0);
    Ok(payload)
}

/// A read in a pinned trusted repository: its own config, inside the pin's
/// read-only namespace, and never a lazy fetch of missing objects (which
/// would run the repository's transport); "" on any failure.
fn pinned_text(repo: &[u8], pin: &Pin, args: &[&[u8]]) -> Vec<u8> {
    let env = [(OsString::from("GIT_NO_LAZY_FETCH"), OsString::from("1"))];
    match git::run_git(&Run::new(repo, args).config(&[]).env(&env).pin(Some(pin))) {
        Ok(finished) if finished.success() => pystr::strip_bytes(&finished.stdout),
        _ => Vec::new(),
    }
}

/// Exactly two absolute paths, one per line (`rev-parse` naming a
/// worktree and a Git directory).
fn is_two_paths(output: &[u8]) -> bool {
    let Some(body) = output.strip_suffix(b"\n") else {
        return false;
    };
    let lines: Vec<&[u8]> = body.split(|&b| b == b'\n').collect();
    lines.len() == 2 && lines.iter().all(|line| line.first() == Some(&b'/'))
}

fn message(text: impl Into<Vec<u8>>, ok: bool) -> Obj {
    Obj::new().with("ok", ok).with("message", text.into())
}

/// The catalog key of a Pull all step left out because the repository isn't
/// trusted; plural, since the panel names every such repository in one text.
const NOT_TRUSTED_KEY: &str =
    "Not pulled: %1. Pull all pulls only trusted repositories; pull each from its row.";

/// `push` / `pull` of one tracked repository, after a fresh status check.
/// `pull-all` is one Pull all step: a pull that runs only in a repository
/// trusted at its current identity, since nobody chose this repository.
pub fn repository_action(
    mode: &str,
    path: &[u8],
    folders: &[Folder],
    trust: &Trust,
) -> Result<Obj> {
    let bulk = mode == "pull-all";
    let mode = if bulk { "pull" } else { mode };
    let requested = paths::realpath(path);
    let repo = status::collect_repositories(folders)?
        .into_iter()
        .find(|repo| paths::realpath(&repo.path) == requested);
    let Some(repo) = repo else {
        return Ok(message("Repository is not tracked by this panel", false));
    };
    let Some(_lock) = lock()? else {
        return Ok(busy());
    };
    write_marker()?;
    let _marker = Marker;
    let label = &repo.label;
    // A text that names the repository: in English, and as its catalog key
    // with the label, which the panel shows in its own language.
    let said = |suffix: &str, ok: bool| {
        message([label.as_slice(), suffix.as_bytes()].concat(), ok)
            .with("key", format!("%1{suffix}"))
            .with("values", vec![Json::from(label.clone())])
    };
    // `git pull` runs the repository's own config (hooks, filters, ssh and
    // credential commands). Pull all runs it only where the user trusts the
    // repository at the identity of the directories opened now; otherwise no
    // Git command runs. Every Git command of the step then goes through that
    // pin, never through the path's name again: a checkout swapped in at the
    // path is neither checked, nor pulled, nor counted.
    let pinned = if bulk {
        // Without bubblewrap there is no pin, so no identity to approve.
        if pin::bwrap().is_none() {
            return Ok(said(
                " was not pulled: Pull all needs bubblewrap (bwrap) to pull safely; pull it from its row.",
                false,
            ));
        }
        match status::trusted_pin(&repo.path, &trust.approvals()) {
            Ok(Some(pin)) => Some(Arc::new(pin)),
            Ok(None) => {
                let text = [
                    b"Not pulled: ".as_slice(),
                    label,
                    b". Pull all pulls only trusted repositories; pull it from its row.",
                ]
                .concat();
                return Ok(message(text, false)
                    .with("skipped", true)
                    .with("operation", mode)
                    .with("key", NOT_TRUSTED_KEY)
                    .with("values", vec![Json::from(label.clone())])
                    .with("count", 1u64));
            }
            Err(error) => return Ok(message(error.text(), false)),
        }
    } else {
        None
    };
    // The pull's own namespace (the host writable) can fail where the
    // read-only one works: say so before any Git command runs.
    if pinned.is_some() && !pin::pull_sandbox_works() {
        return Ok(said(
            " was not pulled: Pull all couldn't start its sandbox (bubblewrap); pull it from its row.",
            false,
        ));
    }
    let read_pin = pinned.as_deref().map(Pin::read_only);
    let pull_pin = pinned.as_deref().map(Pin::for_pull);
    // Avoid creating a mount point at a checkout that moved during the
    // sandbox probe. Check again after status, just before the pull.
    let checkout_changed = || {
        pinned
            .as_ref()
            .is_some_and(|pin| pin::repository_identity(&repo.path) != pin.identity)
    };
    let changed = || {
        message(
            "The repository changed during the check. Try Refresh again.",
            false,
        )
    };
    if checkout_changed() {
        return Ok(changed());
    }
    // Where the pull would work, asked of Git started exactly as the pull
    // starts (same namespace, binds, directory and environment): only the
    // pinned worktree and Git directory, which the checks below inspect,
    // let it go on. Any other answer, output or exit leaves it out.
    if let Some(pin) = &pull_pin {
        let check = Run::new(
            &repo.path,
            &[b"rev-parse", b"--show-toplevel", b"--absolute-git-dir"],
        )
        .config(&[])
        .pin(Some(pin));
        let (worktree, git_dir) = pin.work_paths();
        let expected = [worktree.as_slice(), b"\n", &git_dir, b"\n"].concat();
        let answer = git::run_git(&check);
        match &answer {
            Ok(done) if done.success() && done.stdout == expected => {}
            Ok(done) if done.success() && is_two_paths(&done.stdout) => {
                return Ok(said(
                    " was not pulled: Git would work in another folder than the one shown; pull it from its row.",
                    false,
                ));
            }
            _ => {
                return Ok(said(
                    " was not pulled: Pull all couldn't check which folder Git would work in; pull it from its row.",
                    false,
                ));
            }
        }
    }
    let row = match &pinned {
        Some(pin) => status::pinned_status(&repo, pin.clone()),
        None => status::repository_status(&repo, trust, None),
    };
    if !row.complete {
        return Ok(message(row.error, false));
    }
    if row.upstream.is_empty() {
        return Ok(said(" has no upstream branch", false));
    }
    let (arguments, mut commits): (Vec<&[u8]>, u64) = if mode == "push" {
        if row.ahead == 0 {
            return Ok(said(" has nothing to push", true));
        }
        if row.behind > 0 {
            return Ok(said(" has remote changes; pull or rebase first", false));
        }
        (vec![b"push"], row.ahead)
    } else {
        if row.dirty_count > 0 {
            return Ok(said(
                " has local changes; open lazygit before pulling",
                false,
            ));
        }
        if row.ahead > 0 && row.behind > 0 {
            return Ok(said(" has diverged; open lazygit to resolve it", false));
        }
        // Trust covers one repository, never its submodules: a Pull all step
        // doesn't enter them (Git's on-demand fetch, `submodule.recurse`).
        if bulk {
            (vec![b"pull", b"--ff-only", b"--no-recurse-submodules"], 0)
        } else {
            (vec![b"pull", b"--ff-only"], 0)
        }
    };
    let text = |args: &[&[u8]]| match &read_pin {
        Some(pin) => pinned_text(&repo.path, pin, args),
        None => git::command_text(&repo.path, args),
    };
    let before_head = if mode == "pull" {
        text(&[b"rev-parse", b"HEAD"])
    } else {
        Vec::new()
    };
    // Refuse when the path no longer holds the pinned checkout (a stat, no
    // Git): the user approved the repository they saw there.
    if checkout_changed() {
        return Ok(changed());
    }
    // An explicit push/pull, and a Pull all step in a trusted repository, runs
    // with the repository's own config, as in a terminal.
    let timeout = if mode == "pull" {
        PULL_TIMEOUT_SECONDS
    } else {
        FETCH_TIMEOUT_SECONDS
    };
    let result = git::run_git(
        &Run::new(&repo.path, &arguments)
            .timeout(timeout)
            .config(&[])
            .pin(pull_pin.as_ref()),
    );
    let failure = match result {
        Ok(completed) if completed.success() => None,
        Ok(completed) => Some(git::concise_error(
            Some(&completed),
            &format!("{mode} failed"),
        )),
        Err(error) => Some(error.text()),
    };
    if let Some(reason) = failure {
        return Ok(Obj::new()
            .with("ok", false)
            .with("operation", mode)
            .with("message", reason));
    }
    if mode == "pull" && !before_head.is_empty() {
        let after_head = text(&[b"rev-parse", b"HEAD"]);
        if !after_head.is_empty()
            && before_head.iter().all(u8::is_ascii_hexdigit)
            && after_head.iter().all(u8::is_ascii_hexdigit)
        {
            let range = [before_head.as_slice(), b"..", &after_head].concat();
            let pulled = text(&[b"rev-list", b"--count", &range]);
            commits = std::str::from_utf8(&pulled)
                .ok()
                .and_then(|text| text.parse().ok())
                .unwrap_or(0);
        }
    }
    let verb = if mode == "push" { "Pushed" } else { "Pulled" };
    let noun = if commits == 1 { "commit" } else { "commits" };
    let text = [
        format!("{verb} {commits} {noun} for ").as_bytes(),
        label.as_slice(),
    ]
    .concat();
    Ok(Obj::new()
        .with("ok", true)
        .with("operation", mode)
        .with("message", text)
        .with("key", format!("{verb} %1 commits for %2"))
        .with(
            "values",
            vec![Json::from(commits), Json::from(label.clone())],
        )
        .with("count", commits))
}
