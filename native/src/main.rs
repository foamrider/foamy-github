//! foamy-github-helper: inspect and safely synchronize the Git repositories
//! shown by foamy.github. It replaces github_status.py and github_watch.py
//! and keeps their contract.
//!
//! # Commands
//!
//! ```text
//! foamy-github-helper [status|fetch|push|pull|pull-all|identity] [REPOSITORY]
//!                     [--folders-json JSON] [--trusted-json JSON] [--local-trust BYTES | --trust-repository-config]
//! foamy-github-helper watch --folders-json JSON [--trusted-json JSON] [--local-trust BYTES | --trust-repository-config]
//!                           [--watch-limit N] [--repo-watch-limit N]
//! foamy-github-helper trust-store  # bounded read, init, or update request on stdin
//! foamy-github-helper pick-folder [TITLE [ACCEPT_LABEL]]
//! ```
//!
//! Options as Python's argparse took them: anywhere, `--opt=value`, unique
//! prefixes. Errors in the arguments print a usage line and exit 2. Only
//! push, pull and pull-all take a repository path (identity takes one too).
//!
//! - `--repository-json` can supply the path operand as a JSON string when
//!   a filename includes bytes that Qt cannot represent in a process argv.
//! - `--folders-json`: a JSON list of at most 32 folders, each an absolute
//!   path, `~` or `~/…` (a bare string scans 2 levels) or
//!   `{"path": …, "depth": 0..5}`; duplicates merge (larger depth). Default
//!   `[]` (no folders: nothing is scanned).
//! - `--trusted-json`: at most 256 `{"path": "/abs", "identity":
//!   "volume:ino:btime|volume:ino:btime[|volume:ino:btime]"}`; the volume
//!   is a device number or `b<filesystem UUID>.<subvolume ID>` on Btrfs. Bare strings and
//!   identities without a birth time trust nothing. Repositories trusted at
//!   that real path *and* identity run their own Git config (inside their
//!   pinned namespace). `--trust-repository-config` (legacy) trusts all and
//!   ignores `--trusted-json`.
//! - `--local-trust BYTES`: read this many bytes of approved path-and-identity
//!   pairs from stdin. Only pairs still present in the private store can be
//!   used. For Pull all the input contains only the checkout shown for the step.
//!   A watcher continues to accept refresh messages after these bytes.
//! - `--watch-limit N` (watch only): the most directories watched in total,
//!   8192 (the default) to 16384. Reaching it stops the watcher.
//! - `--repo-watch-limit N` (watch only): the most directories one
//!   repository may watch, 1 up to the watch limit; 0 (the default) is no
//!   limit of its own. A repository that needs more is not watched: see
//!   `watch` below.
//! - `trust-store`: read, migrate or compare and update approvals using a
//!   JSON request on stdin. Return the confirmed entries or a structured error.
//!
//! # Output and exit codes
//!
//! One compact JSON object on stdout (Python's `ensure_ascii` text: every
//! non-ASCII character escaped, bytes that aren't UTF-8 as `\udc80`..`\udcff`,
//! so names round-trip byte-exact), at most 8 MiB.
//!
//! - `status`: `{"ok": true, "repoCount", "affectedCount", "totals": {aheadRepos,
//!   behindRepos, dirtyRepos, failedRepos, aheadCommits, behindCommits,
//!   dirtyFiles, unavailableRepos}, "repos": [row…], "sync": {lastAttempt,
//!   lastSuccess, mode, failures, [folders], syncing, stale}}`. A row:
//!   `path, name, owner, label, branch, upstream, ahead, behind, dirty
//!   (null when unknown), dirtyCount, affected, complete, error, usesLfs,
//!   trusted, identity, syncError`; rows needing attention first, then by
//!   label. One repository's failure is its row's `error` (`complete:
//!   false`), never the scan's. `failures` and `failedRepos` hold only the
//!   cached fetch failures of repositories in `repos`. Exit 0.
//! - `fetch`: `{"ok", "lastAttempt", "lastSuccess", "mode": "fetch",
//!   "folders", "failures": [{path, name, label, ok: false, operation,
//!   attempts, message}…]}`, also written to the cache; exit 0 when nothing
//!   failed, else 1.
//! - `push`/`pull REPOSITORY`: `{"ok", ["operation"], "message", ["key",
//!   "values", ["count"]]}`; exit 0 on ok. `message` is English. A text that
//!   names the repository or a commit count also comes as `key`, its fixed
//!   English text with `%1`, `%2` holes (a catalog key), and `values`, which
//!   fill them in order; `count`, when present, picks the plural form.
//! - `pull-all REPOSITORY`: one Pull all step. As `pull`, but only in a
//!   repository a `--trusted-json` entry approves at its current (pinned)
//!   identity (`--trust-repository-config` approves nothing); else `{"ok":
//!   false, "skipped": true, "operation": "pull", "message", "key", "values",
//!   "count": 1}` and no Git command runs; exit 1. Every Git command of the
//!   step runs in the namespace of that pin (the pull in one where the rest
//!   of the host stays writable, the reads after it read-only and without
//!   lazy fetches), never at the path by name; for a plain `.git`
//!   directory the pull starts in the pinned worktree (`--chdir`) without
//!   `-C` or `GIT_DIR`. It never enters submodules (`--no-recurse-submodules`).
//!   Before its checks it asks Git, started exactly as the pull starts,
//!   where it would work (`rev-parse --show-toplevel --absolute-git-dir`),
//!   and goes on only for the pinned worktree and Git directory; otherwise
//!   it pulls nothing and says so.
//!   Without bubblewrap, or when the pull's namespace can't start, it pulls
//!   nothing and says which.
//! - busy (another fetch/push/pull holds `sync.lock`): `{"ok": false, "busy":
//!   true, "message"}`, exit 0.
//! - `identity PATH`: the pinned identity of the repository there now, or an
//!   empty line (relative path, unpinnable, no bubblewrap); exit 0.
//! - `watch`: one status object per line: the first at once, then after
//!   each batch of filesystem changes (0.3 s window) and after any line on
//!   stdin (full rescan); EOF on stdin exits 0. A failure prints
//!   `Filesystem monitoring stopped: <reason>` to stderr and exits 1.
//!   Each object also has `"timedRepositories"`: the `path` of every
//!   repository over `--repo-watch-limit`, sorted (`[]` without one). Such
//!   a repository keeps its row, but no filesystem change updates it. The
//!   stdin line `poll` (exactly, with its newline) checks those
//!   repositories only, plans one of them again (in turn, so one that
//!   shrank is watched again) and is answered by one status object, also
//!   when there are none. Every other line, `refresh` included, is the full
//!   rescan, which plans all of them again. A snapshot has
//!   `watchRequestComplete: true` only when its batch processed stdin.
//! - `pick-folder`: the desktop's folder chooser (xdg-desktop-portal, see
//!   `portal.rs`): `{"ok": true, "path"}`, `{"ok": true, "cancelled": true}`
//!   or `{"ok": false, "code", "error"}` (`INVALID_ARGUMENT`,
//!   `NO_SESSION_BUS`, `PORTAL_UNAVAILABLE`, `PORTAL_FAILED`) with exit 1.
//!   Starts no programs; waits up to 30 minutes and dies with its parent.
//! - Bad settings, the repository/scan/watch limits, an oversized cache or
//!   summary: the message on stderr, exit 1, nothing on stdout.
//! - SIGTERM/SIGINT/SIGHUP: every running Git process group is killed, the
//!   `syncing` marker removed, exit 128 +
//!   signal; the failures a stop causes never reach `sync-state.json`. A
//!   panic exits 101.
//!
//! # Files (in `$XDG_CACHE_HOME/foamy-github`, default `~/.cache/foamy-github`)
//!
//! `sync-state.json` (the last fetch, atomic, 0600; read with an 8 MiB and
//! 256-failure limit), `syncing` (the pid of a running fetch/push/pull;
//! stale markers are removed), `sync.lock` (`flock`, non-blocking), and
//! the ssh_config.d copy in `$XDG_RUNTIME_DIR/foamy-github-ssh/ssh_config.d-*`
//! (removed at exit). Frozen config and worktree pointers use anonymous
//! descriptors for each bubblewrap command.
//!
//! # Child processes (the same tools and argv as the Python helper)
//!
//! `git [-c core.fsmonitor=false -c core.untrackedCache=false -c
//! core.hooksPath=/dev/null] -C <repo> …`: `config --show-scope --includes
//! --list -z`, `symbolic-ref --quiet --short HEAD`, `for-each-ref
//! --format=%(upstream)%00%(upstream:short) -- refs/heads/<b>`, `rev-parse
//! --verify --short HEAD`, `rev-list --count --left-right <refs/…>...HEAD`, `status
//! --porcelain=v1 -z --untracked-files=normal --ignore-submodules=dirty`,
//! `ls-files --others --ignored --exclude-standard --directory -z`,
//! `rev-parse --path-format=absolute --git-dir|--git-common-dir`, `remote
//! get-url origin`, `ls-remote --get-url origin`, `config --get
//! core.sshCommand`, `fetch --quiet --prune [--no-auto-maintenance
//! --no-recurse-submodules --upload-pack=git-upload-pack
//! --no-write-fetch-head] origin`, `push`, `pull --ff-only`, `rev-parse
//! HEAD`, `rev-list --count <a>..<b>`. Each in its own session with
//! `PR_SET_PDEATHSIG`, stdin `/dev/null`, `GIT_TERMINAL_PROMPT=0`,
//! `GIT_OPTIONAL_LOCKS=0`; deadlines 8 s (15 s for status/ls-files, 30 s
//! for fetch/push, 30 min for an explicit pull), output caps 64 KiB (read commands), 256 KiB
//! (config listing), 16 MiB (records, each at most 16 KiB), 8 KiB of
//! stderr kept. The trust model's overrides and sandboxes are described in
//! `config.rs` and `pin.rs`, and in the README:
//!
//! - bubblewrap (`bwrap` from PATH, probed with `-- true`): `--ro-bind / /
//!   --dev /dev --unshare-pid --proc /proc --unshare-ipc --unshare-uts
//!   --die-with-parent`, the ssh_config.d copy, the pinned directories
//!   (`--ro-bind-fd` worktree, `--ro-bind-fd` Git dirs for untrusted reads and
//!   `--bind-fd` for fetch and trusted checks) and frozen files, `--`;
//! - Landlock (probed: `git --version` must run, `/bin/sh -c 'exit 0'` must
//!   not): untrusted read commands may execute only Git and its ELF
//!   interpreter. Inside bubblewrap this helper restricts itself and then
//!   executes Git (`exec-only --allow <path>… -- <git> …`, internal),
//!   since a Landlock-restricted process can't mount. Without either protection,
//!   automatic status returns an unavailable row before reading Git config.
//!
//! # Environment
//!
//! PATH (git, bwrap), HOME, XDG_CACHE_HOME, XDG_RUNTIME_DIR, the caller's
//! GIT_CONFIG_COUNT/KEY/VALUE (kept; overrides are numbered after them),
//! GIT_ASKPASS (kept when set, else empty for unattended fetches),
//! GIT_SSH_COMMAND/GIT_SSH (an unattended fetch then uses them). Git's
//! repository-local variables (`git rev-parse --local-env-vars`: GIT_DIR,
//! GIT_WORK_TREE, GIT_INDEX_FILE, GIT_CONFIG_PARAMETERS, …) are removed from
//! every Git command, GIT_CONFIG_COUNT excepted. There are no test-only
//! variables.

mod config;
mod dbus;
mod error;
mod git;
mod json;
mod paths;
mod pin;
mod portal;
mod pystr;
mod status;
mod sync;
mod trust_store;
mod watch;

use std::ffi::OsString;
use std::io::Write;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::ExitCode;

use crate::error::Error;
use crate::json::Json;
use crate::status::Trust;

const USAGE: &str = "usage: foamy-github-helper [-h] [--folders-json FOLDERS_JSON] [--trusted-json TRUSTED_JSON] \
[--local-trust BYTES | --trust-repository-config] [{status,fetch,push,pull,pull-all,identity}] [repository | --repository-json JSON]";
const WATCH_USAGE: &str = "usage: foamy-github-helper watch [-h] --folders-json FOLDERS_JSON [--trusted-json TRUSTED_JSON] \
[--local-trust BYTES | --trust-repository-config] [--watch-limit N] [--repo-watch-limit N]";

fn eprint_bytes(bytes: &[u8]) {
    let mut stderr = std::io::stderr().lock();
    let _ = stderr.write_all(&pystr::for_stderr(bytes));
    let _ = stderr.write_all(b"\n");
}

fn usage_error(usage: &str, message: &str) -> ExitCode {
    eprintln!("{usage}\nfoamy-github-helper: error: {message}");
    ExitCode::from(2)
}

#[derive(Default)]
struct Arguments {
    positionals: Vec<Vec<u8>>,
    folders: Option<Vec<u8>>,
    trusted: Option<Vec<u8>>,
    repository: Option<Vec<u8>>,
    trust_all: bool,
    local_trust_bytes: Option<usize>,
    limits: watch::Limits,
    help: bool,
}

/// A plain decimal count: digits only, no sign or space.
fn count(value: &[u8]) -> Option<usize> {
    if value.is_empty() || value.len() > 6 || !value.iter().all(u8::is_ascii_digit) {
        return None;
    }
    std::str::from_utf8(value).ok()?.parse().ok()
}

const OPTIONS: [&str; 6] = [
    "--repository-json",
    "--local-trust",
    "--folders-json",
    "--trusted-json",
    "--trust-repository-config",
    "--help",
];
// Only `watch` knows its limits, so the other commands reject them and
// keep their unique prefixes (`--repo` still names `--repository-json`).
const WATCH_OPTIONS: [&str; 8] = [
    "--repository-json",
    "--local-trust",
    "--folders-json",
    "--trusted-json",
    "--trust-repository-config",
    "--help",
    "--watch-limit",
    "--repo-watch-limit",
];

/// argparse's option handling for the three options and `-h`.
fn parse(args: &[OsString], options: &[&'static str]) -> Result<Arguments, String> {
    let mut parsed = Arguments::default();
    let mut index = 0;
    let mut only_positionals = false;
    while index < args.len() {
        let arg = args[index].as_bytes();
        index += 1;
        if only_positionals || !arg.starts_with(b"-") || arg == b"-" {
            parsed.positionals.push(arg.to_vec());
            continue;
        }
        if arg == b"--" {
            only_positionals = true;
            continue;
        }
        if arg == b"-h" {
            parsed.help = true;
            continue;
        }
        let (name, inline) = match arg.iter().position(|&b| b == b'=') {
            Some(at) if arg.starts_with(b"--") => (&arg[..at], Some(arg[at + 1..].to_vec())),
            _ => (arg, None),
        };
        let matches: Vec<&str> = options
            .iter()
            .copied()
            .filter(|option| option.as_bytes().starts_with(name) && name.len() > 2)
            .collect();
        let option = match matches.as_slice() {
            [one] => *one,
            [] => {
                return Err(format!(
                    "unrecognized arguments: {}",
                    String::from_utf8_lossy(arg)
                ));
            }
            _ => {
                return Err(format!(
                    "ambiguous option: {} could match {}",
                    String::from_utf8_lossy(name),
                    matches.join(", ")
                ));
            }
        };
        match option {
            "--help" => parsed.help = true,
            "--trust-repository-config" => {
                if inline.is_some() {
                    return Err(
                        "argument --trust-repository-config: ignored explicit argument".into(),
                    );
                }
                parsed.trust_all = true;
            }
            _ => {
                let value = match inline {
                    Some(value) => value,
                    None => match args.get(index) {
                        Some(next)
                            if !next.as_bytes().starts_with(b"-") || next.as_bytes() == b"-" =>
                        {
                            index += 1;
                            next.as_bytes().to_vec()
                        }
                        _ => return Err(format!("argument {option}: expected one argument")),
                    },
                };
                match option {
                    "--folders-json" => parsed.folders = Some(value),
                    "--local-trust" => {
                        let size = std::str::from_utf8(&value)
                            .ok()
                            .and_then(|s| s.parse::<usize>().ok())
                            .filter(|&n| (2..=trust_store::FILE_LIMIT as usize).contains(&n))
                            .ok_or("Invalid local trust snapshot length")?;
                        parsed.local_trust_bytes = Some(size);
                    }
                    "--repository-json" => {
                        let invalid = "Expected an absolute repository path as a JSON string";
                        if value.len() > 6 * git::MAX_METADATA_BYTES + 2 {
                            return Err(invalid.into());
                        }
                        let Json::Str(path) = json::parse(&value).map_err(|_| invalid)? else {
                            return Err(invalid.into());
                        };
                        if !path.starts_with(b"/")
                            || path.len() > git::MAX_METADATA_BYTES
                            || path.contains(&0)
                        {
                            return Err(invalid.into());
                        }
                        parsed.repository = Some(path);
                    }
                    "--watch-limit" => {
                        parsed.limits.total = count(&value)
                            .filter(|n| {
                                (watch::DEFAULT_WATCHES..=watch::MAX_WATCH_LIMIT).contains(n)
                            })
                            .ok_or_else(|| {
                                format!(
                                    "argument --watch-limit: expected a number from {} to {}",
                                    watch::DEFAULT_WATCHES,
                                    watch::MAX_WATCH_LIMIT
                                )
                            })?;
                    }
                    "--repo-watch-limit" => {
                        parsed.limits.repository =
                            count(&value).ok_or_else(repository_limit_error)?;
                    }
                    _ => parsed.trusted = Some(value),
                }
            }
        }
    }
    // The options can come in either order: compare once both are known.
    if parsed.limits.repository > parsed.limits.total {
        return Err(repository_limit_error());
    }
    if parsed.local_trust_bytes.is_some() && (parsed.trust_all || parsed.trusted.is_some()) {
        return Err("Use only one trust source with --local-trust".into());
    }
    Ok(parsed)
}

fn repository_limit_error() -> String {
    "argument --repo-watch-limit: expected 0 or a number up to the watch limit".into()
}

fn trust_of(parsed: &Arguments) -> Result<Trust, Error> {
    if let Some(size) = parsed.local_trust_bytes {
        return trust_store::load(size).map_err(|e| Error::Value(e.message));
    }
    if parsed.trust_all {
        return Ok(Trust::all());
    }
    Trust::parse(parsed.trusted.as_deref().unwrap_or(b"[]"))
}

fn main() -> ExitCode {
    foamy_helper::process::exit_on_panic(101);
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let code = match args.first().map(|arg| arg.as_bytes()) {
        Some(b"exec-only") => exec_only(&args[1..]),
        Some(b"watch") => watch_main(&args[1..]),
        Some(b"trust-store") => foamy_helper::json::run_bytes(
            || trust_store::run(&args[1..]),
            foamy_helper::json::error_reply,
        ),
        Some(b"pick-folder") => foamy_helper::json::run(
            || portal::main("foamy-github-helper", &args[1..]),
            foamy_helper::json::error_reply,
        ),
        _ => status_main(&args),
    };
    git::wait_if_terminating();
    code
}

fn status_main(args: &[OsString]) -> ExitCode {
    let parsed = match parse(args, &OPTIONS) {
        Ok(parsed) => parsed,
        Err(message) => return usage_error(USAGE, &message),
    };
    if parsed.help {
        println!(
            "{USAGE}\n\nInspect and safely synchronize the Git repositories shown by foamy.github."
        );
        return ExitCode::SUCCESS;
    }
    let mut positionals = parsed.positionals.iter();
    let command = positionals.next().map_or(&b"status"[..], Vec::as_slice);
    let operand = positionals.next();
    if operand.is_some() && parsed.repository.is_some() {
        return usage_error(USAGE, "Supply the repository path only once");
    }
    let repository = operand.or(parsed.repository.as_ref());
    if let Some(extra) = positionals.next() {
        return usage_error(
            USAGE,
            &format!("unrecognized arguments: {}", String::from_utf8_lossy(extra)),
        );
    }
    let command = match command {
        b"status" | b"fetch" | b"push" | b"pull" | b"pull-all" | b"identity" => {
            std::str::from_utf8(command).unwrap_or("status")
        }
        other => {
            return usage_error(
                USAGE,
                &format!(
                    "argument command: invalid choice: '{}' (choose from status, fetch, push, pull, pull-all, identity)",
                    String::from_utf8_lossy(other)
                ),
            );
        }
    };
    git::install_signal_handlers(sync::remove_marker);
    if command == "identity" {
        // Re-verify before saving trust: the identity at this path right
        // now, from a fresh pin ("" when it can't be pinned).
        println!(
            "{}",
            pin::current_identity(repository.map_or(&b""[..], Vec::as_slice))
        );
        pin::remove_ssh_copies();
        return ExitCode::SUCCESS;
    }
    if matches!(command, "push" | "pull" | "pull-all") != repository.is_some() {
        return usage_error(
            USAGE,
            "Only push, pull and pull-all require a repository path",
        );
    }
    let outcome = (|| {
        let folders = status::parse_folders(parsed.folders.as_deref().unwrap_or(b"[]"))?;
        let trust = trust_of(&parsed)?;
        match command {
            "status" => status::status_payload(&folders, &trust),
            "fetch" => sync::synchronize(&folders, &trust),
            mode => sync::repository_action(
                mode,
                repository.map_or(&b""[..], Vec::as_slice),
                &folders,
                &trust,
            ),
        }
    })();
    // A stop signal owns cleanup and exit. Suppress any partial Git result.
    git::wait_if_terminating();
    pin::remove_ssh_copies();
    let payload = match outcome {
        Ok(payload) => payload,
        Err(error) => {
            eprint_bytes(&error.text());
            return ExitCode::from(1);
        }
    };
    let succeeded = [payload.get("ok"), payload.get("busy")]
        .iter()
        .any(|value| value.is_some_and(Json::truthy));
    match status::encode_payload(&Json::Obj(payload)) {
        Ok(mut text) => {
            text.push(b'\n');
            let mut stdout = std::io::stdout().lock();
            if stdout
                .write_all(&text)
                .and_then(|()| stdout.flush())
                .is_err()
            {
                return ExitCode::from(1);
            }
        }
        Err(error) => {
            eprint_bytes(&error.text());
            return ExitCode::from(1);
        }
    }
    if succeeded {
        ExitCode::SUCCESS
    } else {
        ExitCode::from(1)
    }
}

fn watch_main(args: &[OsString]) -> ExitCode {
    let parsed = match parse(args, &WATCH_OPTIONS) {
        Ok(parsed) => parsed,
        Err(message) => return usage_error(WATCH_USAGE, &message),
    };
    if parsed.help {
        println!(
            "{WATCH_USAGE}\n\nStream cached repository status after Linux filesystem changes."
        );
        return ExitCode::SUCCESS;
    }
    if parsed.repository.is_some() {
        return usage_error(WATCH_USAGE, "watch does not take a repository path");
    }
    if let Some(extra) = parsed.positionals.first() {
        return usage_error(
            WATCH_USAGE,
            &format!("unrecognized arguments: {}", String::from_utf8_lossy(extra)),
        );
    }
    let Some(folders) = parsed.folders.as_deref() else {
        return usage_error(
            WATCH_USAGE,
            "the following arguments are required: --folders-json",
        );
    };
    git::install_signal_handlers(|| {});
    let outcome = (|| {
        let trust = trust_of(&parsed)?;
        let mut watcher =
            watch::Watcher::new(status::parse_folders(folders)?, trust, parsed.limits)?;
        watcher.run()
    })();
    pin::remove_ssh_copies();
    match outcome {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            // The QML service decides whether polling is enabled and explains recovery.
            eprint_bytes(&[b"Filesystem monitoring stopped: ".as_slice(), &error.text()].concat());
            ExitCode::from(1)
        }
    }
}

/// Internal: `exec-only --allow <path>… -- <program> [args…]` restricts
/// this process so it may execute only the allowed files (Landlock), then
/// becomes `program`. Run inside the pinned namespace, where a restriction
/// applied before bubblewrap would stop it from mounting. Fails closed.
fn exec_only(args: &[OsString]) -> ExitCode {
    let mut allowed = Vec::new();
    let mut index = 0;
    while args
        .get(index)
        .is_some_and(|arg| arg.as_bytes() == b"--allow")
    {
        let Some(path) = args.get(index + 1) else {
            break;
        };
        allowed.push(PathBuf::from(path));
        index += 2;
    }
    if args.get(index).is_none_or(|arg| arg.as_bytes() != b"--") || args.len() <= index + 1 {
        eprintln!("usage: foamy-github-helper exec-only --allow <path>... -- <program> [args...]");
        return ExitCode::from(2);
    }
    let fail = |error: std::io::Error| {
        eprintln!("error: foamy-github-helper could not restrict Git: {error}");
        ExitCode::from(1)
    };
    let only = match foamy_helper::sandbox::ExecOnly::new(&allowed) {
        Ok(only) => only,
        Err(error) => return fail(error),
    };
    // Git needs no descriptor beyond stdin/stdout/stderr: this executable
    // and the namespace's directories stay out of it.
    if let Ok(entries) = std::fs::read_dir("/proc/self/fd") {
        let fds: Vec<i32> = entries
            .filter_map(|entry| entry.ok()?.file_name().to_str()?.parse().ok())
            .filter(|&fd| fd > 2)
            .collect();
        for fd in fds {
            // SAFETY: F_SETFD on a number; a closed one is EBADF.
            unsafe {
                libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC);
            }
        }
    }
    let mut command = std::process::Command::new(&args[index + 1]);
    command.args(&args[index + 2..]);
    if let Err(error) = only.apply_to(&mut command) {
        return fail(error);
    }
    fail(command.exec())
}
