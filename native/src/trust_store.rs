//! Local trust is the authority even when the saved list is empty. The marker
//! distinguishes first use from a lost state file after a successful migration.
use std::ffi::OsString;
use std::fs::OpenOptions;
use std::io::{self, ErrorKind};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::json::{self, Json, Obj};
use crate::status::Trust;
use foamy_helper::fs::{ensure_private_dir, write_atomic};
use foamy_helper::io::{read_limited, read_stdin_limited};
use foamy_helper::json::Failure;
use foamy_helper::lock::FileLock;

use crate::{git, paths, pin, status};

// Even 256 maximum-length Unix paths encoded with six-byte JSON escapes fit.
pub const FILE_LIMIT: u64 = 8 * 1024 * 1024;
const REQUEST_LIMIT: u64 = 2 * FILE_LIMIT + 1024;
const MARKER: &[u8] = b"2\n";
const DEVICE_MARKER: &[u8] = b"1\n";

fn invalid() -> Failure {
    Failure::coded("INVALID_TRUST", "Invalid trusted repository list")
}

type Entry = (Vec<u8>, String);

fn entries(value: Option<&Json>, legacy: bool) -> Result<Vec<Entry>, Failure> {
    let Some(Json::Arr(rows)) = value else {
        return Err(invalid());
    };
    if rows.len() > status::MAX_REPOSITORIES {
        return Err(invalid());
    }
    let mut result = Vec::new();
    for row in rows {
        let Json::Obj(fields) = row else {
            return Err(invalid());
        };
        let (Some(Json::Str(path)), Some(Json::Str(id))) =
            (fields.get("path"), fields.get("identity"))
        else {
            return Err(invalid());
        };
        if fields.0.len() != 2
            || !path.starts_with(b"/")
            || path.len() > git::MAX_METADATA_BYTES
            || path.contains(&0)
            || (!legacy && paths::normpath(path) != *path)
            || id.len() > status::MAX_IDENTITY_BYTES
            || id.is_empty()
        {
            return Err(invalid());
        }
        let id = std::str::from_utf8(id).map_err(|_| invalid())?;
        if !status::identity_ok(id) {
            // Older helpers ignored obsolete or incomplete pins one row at a time.
            if legacy {
                continue;
            }
            return Err(invalid());
        }
        // Legacy settings can contain redundant slashes. Keep parent components
        // out of migration because resolving them can follow a symlink.
        let path = if legacy {
            paths::normalize(path)
        } else {
            path.clone()
        };
        if legacy && path.split(|b| *b == b'/').any(|part| part == b"..") {
            continue;
        }
        let entry = (path, id.to_string());
        if !result.contains(&entry) {
            if !legacy && result.iter().any(|(p, _)| *p == entry.0) {
                return Err(invalid());
            }
            result.push(entry);
        }
    }
    Ok(result)
}

fn encoded(rows: &[Entry]) -> Vec<u8> {
    let rows = rows
        .iter()
        .map(|(path, id)| {
            Json::Obj(
                Obj::new()
                    .with("path", path.as_slice())
                    .with("identity", id.as_str()),
            )
        })
        .collect();
    let mut line = json::to_string(&Json::Arr(rows));
    line.push(b'\n');
    line
}

// Directory paths supplied by external callers never select the trust file.
fn directory() -> Result<PathBuf, Failure> {
    let base = std::env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| {
            std::env::home_dir()
                .filter(|p| p.is_absolute())
                .map(|p| p.join(".local/state"))
        })
        .ok_or_else(|| Failure::new("Cannot locate local state directory"))?;
    let dir = base.join("foamy-github");
    ensure_private_dir(&dir)?;
    Ok(dir)
}

fn read_private(path: &Path, limit: u64) -> io::Result<Option<Vec<u8>>> {
    let file = match OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)
    {
        Ok(file) => file,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    let meta = file.metadata()?;
    if !meta.is_file()
        || meta.uid() != rustix::process::geteuid().as_raw()
        || meta.mode() & 0o077 != 0
        || meta.nlink() != 1
    {
        return Err(io::Error::new(
            ErrorKind::PermissionDenied,
            "Trust state must be a private regular file owned by the current user",
        ));
    }
    read_limited(file, limit).map(Some)
}

fn missing(errno: Option<i32>) -> bool {
    matches!(
        errno,
        Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP | libc::ENAMETOOLONG)
    )
}

fn verified_identity((path, id): &Entry, upgrade: bool) -> Result<Option<String>, Failure> {
    let canonical = match std::fs::canonicalize(paths::os(path)) {
        Ok(value) => value,
        // A shared entry can be below another account's private home.
        Err(error)
            if error.kind() == ErrorKind::PermissionDenied || missing(error.raw_os_error()) =>
        {
            return Ok(None);
        }
        Err(error) => return Err(Failure::coded("INSPECTION_FAILED", error.to_string())),
    };
    if canonical != paths::os(path) {
        return Ok(None);
    }
    match pin::pin_readonly(path) {
        Ok(Some(pin)) => {
            let matches = pin.identity == *id
                || (upgrade
                    && !pin.identity.is_empty()
                    && pin
                        .matches_legacy(id)
                        .map_err(|e| Failure::coded("INSPECTION_FAILED", e.to_string()))?);
            Ok(matches.then_some(pin.identity))
        }
        Ok(None) => Err(Failure::coded(
            "UNVERIFIED",
            "Cannot verify a local checkout",
        )),
        Err(e) if missing(e.errno()) || e.is_inspection() => Ok(None),
        Err(e)
            if matches!(e.errno(), Some(libc::EACCES | libc::EPERM))
                && std::fs::metadata(&canonical)
                    .is_ok_and(|meta| meta.uid() != rustix::process::geteuid().as_raw()) =>
        {
            Ok(None)
        }
        Err(e) => Err(Failure::coded("INSPECTION_FAILED", e.to_string())),
    }
}

struct Store {
    _lock: FileLock,
    file: PathBuf,
    marker: PathBuf,
    version: Option<Vec<u8>>,
    current: Option<Vec<Entry>>,
}

impl Store {
    fn open() -> Result<Self, Failure> {
        let dir = directory()?;
        let lock = FileLock::exclusive_within(&dir.join("trust.lock"), Duration::from_secs(2))?
            .ok_or_else(|| Failure::coded("BUSY", "Local trust is being saved"))?;
        let file = dir.join("trusted-repositories.json");
        let marker = dir.join("trust-migration-v1");
        let invalid_marker = || Failure::coded("INVALID_STATE", "Invalid trust migration marker");
        let version = match read_private(&marker, MARKER.len() as u64) {
            Ok(None) => None,
            Ok(Some(bytes)) if bytes == MARKER || bytes == DEVICE_MARKER => Some(bytes),
            Ok(Some(_)) => return Err(invalid_marker()),
            Err(e) if foamy_helper::io::is_over_limit(&e) => return Err(invalid_marker()),
            Err(e) => return Err(e.into()),
        };
        let current = match read_private(&file, FILE_LIMIT)? {
            Some(bytes) => Some(entries(
                Some(&json::parse(&bytes).map_err(|_| invalid())?),
                false,
            )?),
            None if version.is_some() => {
                return Err(Failure::coded(
                    "MISSING_STATE",
                    "Local trust file is missing after migration",
                ));
            }
            None => None,
        };
        Ok(Self {
            _lock: lock,
            file,
            marker,
            version,
            current,
        })
    }
}

fn uninitialized() -> Failure {
    Failure::coded("UNINITIALIZED", "Local trust has not been initialized")
}

/// Read exactly the launch snapshot. A watcher's later refresh messages
/// travel on the same pipe and must remain available to its event loop.
fn snapshot_bytes(size: usize) -> io::Result<Vec<u8>> {
    use rustix::event::{PollFd, PollFlags, Timespec, poll};
    use rustix::io::Errno;
    let input = io::stdin();
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut data = vec![0; size];
    let mut offset = 0;
    while offset < data.len() {
        let left = deadline
            .checked_duration_since(Instant::now())
            .ok_or_else(|| io::Error::new(ErrorKind::TimedOut, "Approval input timed out"))?;
        let timeout = Timespec {
            tv_sec: left.as_secs() as _,
            tv_nsec: left.subsec_nanos() as _,
        };
        let mut fds = [PollFd::new(&input, PollFlags::IN)];
        match poll(&mut fds, Some(&timeout)) {
            Ok(0) | Err(Errno::INTR) => continue,
            Err(e) => return Err(e.into()),
            Ok(_) => {}
        }
        match rustix::io::read(&input, &mut data[offset..]) {
            Ok(0) => {
                return Err(io::Error::new(
                    ErrorKind::UnexpectedEof,
                    "Incomplete approval input",
                ));
            }
            Ok(n) => offset += n,
            Err(Errno::INTR) => continue,
            Err(e) => return Err(e.into()),
        }
    }
    Ok(data)
}

/// A Git job can use only the confirmed approvals passed at launch that
/// are still in the private store. A later grant cannot extend that job.
pub fn load(size: usize) -> Result<Trust, Failure> {
    let snapshot = snapshot_bytes(size)?;
    let wanted = entries(Some(&json::parse(&snapshot).map_err(|_| invalid())?), false)?;
    let mut current = Store::open()?.current.ok_or_else(uninitialized)?;
    current.retain(|entry| wanted.contains(entry));
    Ok(Trust {
        everything: false,
        entries: current,
    })
}

pub fn run(args: &[OsString]) -> Result<Vec<u8>, Failure> {
    if !args.is_empty() {
        return Err(Failure::coded(
            "INVALID_REQUEST",
            "trust-store accepts its request on stdin",
        ));
    }
    foamy_helper::process::set_run_budget(Duration::from_secs(15));
    let raw = read_stdin_limited(REQUEST_LIMIT)?;
    let Json::Obj(request) = json::parse(&raw)
        .map_err(|_| Failure::coded("INVALID_REQUEST", "Invalid trust request"))?
    else {
        return Err(Failure::coded("INVALID_REQUEST", "Invalid trust request"));
    };
    let Some(Json::Str(op)) = request.get("op") else {
        return Err(invalid());
    };
    let store = Store::open()?;
    let mut next = match (op.as_slice(), store.current.as_ref()) {
        (b"read" | b"init", Some(rows)) => rows.clone(),
        (b"init", None) => {
            let mut imported = Vec::new();
            for entry in entries(request.get("entries"), true)? {
                if let Some(id) = verified_identity(&entry, true)? {
                    let approved = (entry.0, id);
                    if !imported.contains(&approved) {
                        imported.push(approved);
                    }
                }
            }
            imported
        }
        (b"update", Some(current)) => {
            if entries(request.get("before"), false)? != *current {
                return Err(Failure::coded(
                    "CONFLICT",
                    "Trusted repositories changed; refresh and try again",
                ));
            }
            let wanted = entries(request.get("entries"), false)?;
            for entry in &wanted {
                if !current.contains(entry) && verified_identity(entry, false)?.is_none() {
                    return Err(Failure::coded(
                        "UNVERIFIED",
                        "Repository changed; refresh and try again",
                    ));
                }
            }
            wanted
        }
        (b"update" | b"read", None) => return Err(uninitialized()),
        _ => return Err(Failure::coded("INVALID_REQUEST", "Unknown trust operation")),
    };
    // Upgrade the private store once. Retain unmatched approvals so the
    // user can still revoke them. Never match across different device numbers.
    let mut marker = MARKER;
    if store.version.as_deref() != Some(MARKER) && store.current.is_some() {
        for entry in &mut next {
            match verified_identity(entry, true) {
                Ok(Some(id)) => entry.1 = id,
                Ok(None) => {}
                // A private grant remains revocable when inspection is offline.
                // Keep its exact pin and retry the upgrade on a later read.
                Err(error) => {
                    if marker == MARKER {
                        eprintln!("Local trust upgrade deferred ({})", error.code);
                    }
                    marker = DEVICE_MARKER;
                }
            }
        }
    }
    let bytes = encoded(&next);
    if store.current.as_ref() != Some(&next) {
        if bytes.len() as u64 > FILE_LIMIT {
            return Err(invalid());
        }
        write_atomic(&store.file, &bytes, 0o600)?;
    }
    // If the first save stopped between the writes, finish the marker
    // without importing again, even if the saved file is empty.
    if store.version.as_deref() != Some(marker) {
        write_atomic(&store.marker, marker, 0o600)?;
    }
    Ok(bytes)
}
