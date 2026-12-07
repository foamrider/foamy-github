function defaultStatus() {
  return {
    ok: true,
    repoCount: 0,
    affectedCount: 0,
    totals: {
      aheadRepos: 0,
      behindRepos: 0,
      dirtyRepos: 0,
      failedRepos: 0,
      aheadCommits: 0,
      behindCommits: 0,
      dirtyFiles: 0,
      unavailableRepos: 0
    },
    repos: [],
    timedRepositories: [],
    watchRequestComplete: false,
    watchUsage: null,
    sync: {
      syncing: false,
      stale: true,
      lastAttempt: 0,
      lastSuccess: 0,
      mode: "",
      failures: [],
      updated: [],
      skipped: []
    }
  }
}

function parseStatus(raw) {
  if (String(raw || "").length > 8 * 1024 * 1024) return failedStatus("Repository summary is too large. Select fewer repository folders.")
  var text = String(raw || "").trim()
  if (text === "") return failedStatus("No repository status received")
  try {
    var parsed = JSON.parse(text)
    // The helper's status is always an object with ok: true; anything else is not one.
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || parsed.ok !== true) return failedStatus("Invalid repository status")
    var fallback = defaultStatus()
    parsed.totals = Object.assign({}, fallback.totals, parsed.totals || {})
    parsed.repos = Array.isArray(parsed.repos) ? parsed.repos : []
    if (parsed.repos.length > 256) return failedStatus("Too many repositories. Select fewer repository folders.")
    for (var repo of parsed.repos) {
      if (!repo || typeof repo.complete !== "boolean" || typeof repo.affected !== "boolean")
        return failedStatus("Invalid repository status")
      if (repo.syncError === undefined) repo.syncError = ""
      if (repo.usesLfs === undefined) repo.usesLfs = false
      if (repo.trusted === undefined) repo.trusted = false
      if (repo.identity === undefined) repo.identity = ""
      if (typeof repo.usesLfs !== "boolean" || typeof repo.trusted !== "boolean") return failedStatus("Invalid repository status")
      for (var field of ["path", "name", "owner", "label", "branch", "upstream", "error", "syncError", "identity"]) {
        if (typeof repo[field] !== "string" || repo[field].length > 4096)
          return failedStatus("Invalid repository status")
      }
      for (var count of ["ahead", "behind", "dirtyCount"]) {
        if (!Number.isSafeInteger(repo[count]) || repo[count] < 0)
          return failedStatus("Invalid repository status")
      }
    }
    if (parsed.watchRequestComplete === undefined) parsed.watchRequestComplete = false
    if (typeof parsed.watchRequestComplete !== "boolean") return failedStatus("Invalid repository status")
    const usage = parsed.watchUsage
    if (usage === undefined || usage === null) parsed.watchUsage = null
    else {
      if (typeof usage !== "object" || Array.isArray(usage)
          || !Number.isInteger(usage.limit) || usage.limit < 8192 || usage.limit > 16384
          || !Number.isInteger(usage.used) || usage.used < 0 || usage.used > usage.limit)
        return failedStatus("Invalid repository status")
      parsed.watchUsage = {used: usage.used, limit: usage.limit}
    }
    if (parsed.timedRepositories === undefined) parsed.timedRepositories = []
    const timed = parsed.timedRepositories
    if (!Array.isArray(timed) || timed.length > parsed.repos.length) return failedStatus("Invalid repository status")
    if (timed.length > 0) {
      const paths = new Set(parsed.repos.map(repo => repo.path))
      // A timed path must identify one row exactly once in this snapshot.
      if (!timed.every(path => paths.delete(path))) return failedStatus("Invalid repository status")
    }
    parsed.sync = Object.assign({}, fallback.sync, parsed.sync || {})
    parsed.sync.failures = Array.isArray(parsed.sync.failures) ? parsed.sync.failures : []
    parsed.sync.updated = Array.isArray(parsed.sync.updated) ? parsed.sync.updated : []
    parsed.sync.skipped = Array.isArray(parsed.sync.skipped) ? parsed.sync.skipped : []
    return parsed
  } catch (e) {
    return failedStatus("Failed to parse repository status")
  }
}

function failedStatus(message) {
  var status = defaultStatus()
  status.ok = false
  status.error = message
  return status
}

function unavailableStatus(previous, message) {
  var status = failedStatus(message)
  // Preserve repository identities for recovery, but never reuse stale safety checks.
  status.repos = (previous.repos || []).map(function(repo) {
    return Object.assign({}, repo, {complete: false, affected: true, error: message,
      ahead: 0, behind: 0, dirty: null, dirtyCount: 0})
  })
  status.repoCount = status.repos.length
  status.affectedCount = status.repos.length
  status.totals.unavailableRepos = status.repos.length
  return status
}

function translate(label, values) {
  return label.replace(/%([1-9][0-9]*)/g, function(token, index) {
    return values && Number(index) <= values.length ? String(values[Number(index) - 1]) : token
  })
}

function relativeTime(timestampSec, nowMs, tr) {
  tr = tr || translate
  var timestamp = Number(timestampSec || 0)
  if (!isFinite(timestamp) || timestamp <= 0) return tr("Never")
  var now = nowMs === undefined ? Date.now() : Number(nowMs)
  var seconds = Math.max(0, Math.floor((now - timestamp * 1000) / 1000))
  if (seconds < 45) return tr("Just now")
  var minutes = Math.floor(seconds / 60)
  if (minutes < 60) return tr("%1m ago", [minutes])
  var hours = Math.floor(minutes / 60)
  if (hours < 24) return tr("%1h ago", [hours])
  var days = Math.floor(hours / 24)
  return tr("%1d ago", [days])
}

function plural(key, count) {
  return translate(key, [count])
}

// Repositories the popup lists: anything affected locally, plus clean ones
// whose last fetch failed, so their inline error stays visible.
function displayedRepos(repos) {
  return (repos || []).filter(function(repo) {
    return !!repo && (repo.affected === true || (typeof repo.syncError === "string" && repo.syncError !== ""))
  })
}

// ASCII JSON preserves Linux filename bytes across Qt's stdin boundary.
// Its string length is also the exact number of bytes sent to a helper.
function helperJson(value) {
  return JSON.stringify(value).replace(/[^\x00-\x7f]/g, function(unit) {
    return "\\u" + ("000" + unit.charCodeAt(0).toString(16)).slice(-4)
  })
}

// An argv element has its own byte limit. Keep valid UTF-8 compact and
// escape only the isolated surrogate units used to carry filename bytes.
function argumentJson(value) {
  return JSON.stringify(value).replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]|[\uD800-\uDFFF]/g, function(chars) {
    return chars.length === 2 ? chars : "\\u" + chars.charCodeAt(0).toString(16)
  })
}

// A QString cannot carry an unpaired surrogate through a process argv.
function repositoryArgs(path) {
  return /[\uD800-\uDFFF]/.test(path) ? ["--repository-json", argumentJson(path)] : [path]
}

// A legacy list is only a migration candidate. The native store checks the
// canonical path and pinned identity on this machine before importing it.
function migrationEntries(settings, home) {
  var raw = settings && settings.trustedRepositories
  if (raw === undefined || raw === null) return []
  if (typeof raw !== "object" || !Number.isInteger(raw.length) || raw.length < 0 || raw.length > 256) return null
  // Qt may expose a sequence wrapper; reject other array-like objects.
  var rows = Array.isArray(raw) ? raw : JSON.parse(JSON.stringify(raw))
  if (!Array.isArray(rows)) return null
  // Early releases saved a path with no identity. Such rows grant nothing.
  var list = rows.filter(function(entry) {
    return typeof entry !== "string" || !(entry.startsWith("/") || entry.startsWith("~/"))
  }).map(function(entry) {
    if (!entry || typeof entry.path !== "string") return null
    var path = entry.path
    if (path.startsWith("~/") && home && home.startsWith("/"))
      path = home.replace(/\/+$/, "") + path.slice(1)
    return { path: path, identity: entry.identity }
  })
  return validTrustedList(list) === true ? list : null
}

function isTrusted(list, repo) {
  return !!repo && (list || []).some(function(entry) { return entry.path === repo.path && entry.identity === repo.identity })
}

// True when trust given as `now` no longer covers something `before`
// covered: both are the Service's trustArguments ("*" for the old global
// switch, else the JSON list the helpers get; "" for none). An entry counts
// as gone when its path or identity is no longer listed.
function trustRevoked(before, now) {
  if (now === "*" || before === now || !before) return false
  if (before === "*") return true
  var parse = function(text) {
    try { var list = JSON.parse(text); return Array.isArray(list) ? list : [] } catch (error) { return [] }
  }
  var kept = parse(now)
  return parse(before).some(function(entry) { return !isTrusted(kept, entry) })
}

// What a fetch helper run means: "busy", "done" (with failures) or "error".
// A non-zero exit without a structured result is an error (stderr), never
// "Fetch complete".
function fetchOutcome(exitCode, stdout, stderr) {
  var result = null
  try { result = JSON.parse(String(stdout || "")) } catch (e) {}
  var structured = !!result && typeof result === "object" && !Array.isArray(result)
    && (result.busy === true || (typeof result.ok === "boolean" && Array.isArray(result.failures)))
  if (structured && result.busy === true) return { status: "busy", message: String(result.message || ""), failed: 0 }
  if (structured) return { status: "done", message: "", failed: result.failures.length }
  var detail = String(stderr || "").trim().slice(0, 240)
  return { status: "error", message: detail || "Repository synchronization failed", failed: 0, exitCode: exitCode }
}

// A push or pull reply as message data ({label, values, count}): its `key`
// and `values` when the text names the repository or a commit count
// (`count` picks the plural form), else its English `message`, which is a
// catalog key or Git's own text, with no values. A key, values or count of
// the wrong shape or size falls back to the message.
function actionMessage(result, fallback) {
  var values = result && Array.isArray(result.values) ? result.values : null
  var keyed = !!values && typeof result.key === "string" && result.key !== "" && result.key.length <= 4096
    && values.length <= 8 && values.every(function(value) {
      return (typeof value === "string" && value.length <= 4096) || Number.isSafeInteger(value)
    })
    && (result.count === undefined || (Number.isSafeInteger(result.count) && result.count >= 0))
  if (!keyed) return { label: String(result && result.message || fallback) }
  var message = { label: result.key, values: values }
  if (result.count !== undefined) message.count = result.count
  return message
}

// Message data as one text in the panel's language: each label translated
// with its values (a plural one for its count), joined with " · ". A label
// with no values gets none, not an empty list: the kit fills a "{name}" hole
// from any values it is given, and a list has "length" and "constructor",
// so a path in Git's own text would change.
function messageText(messages, tr, tn) {
  return messages.map(function(message) {
    return message.count !== undefined ? tn(message.label, message.count, message.values) : tr(message.label, message.values)
  }).join(" · ")
}

// The trusted list with `repo` (its path and identity) added or removed.
function withTrust(list, repo, trusted) {
  var out = (list || []).filter(function(entry) { return entry.path !== repo.path || (!trusted && entry.identity !== repo.identity) })
  if (trusted && repo.identity) out.push({ path: String(repo.path), identity: String(repo.identity) })
  return out
}

// A pull the row's button (and Pull all) offers: behind its upstream with a
// clean working tree and nothing of its own to push, so it fast-forwards.
function canPull(repo) {
  return !!repo && repo.complete === true && repo.behind > 0 && repo.dirtyCount === 0 && repo.ahead === 0
}

function pullableRepos(repos) {
  return (repos || []).filter(canPull)
}

// The warning line after Pull all, as message data: first the repositories
// left out because they aren't trusted (their labels in one text, with the
// way forward), then how many can't be trusted at all (no identity), then
// each failure as it came.
function pullAllErrors(skipped, failures, unapprovable) {
  var left = skipped.length === 0 ? [] : [{
    label: "Not pulled: %1. Pull all pulls only trusted repositories; pull each from its row.",
    values: [skipped.join(", ")],
    count: skipped.length
  }]
  // Those that can't be trusted (no identity) are only counted.
  var untrustable = unapprovable > 0 ? [{
    label: "%1 repositories can't be trusted, so Pull all didn't pull them; pull each from its row.",
    values: [unapprovable],
    count: unapprovable
  }] : []
  return left.concat(untrustable, failures)
}

// What Settings → Trusted repositories lists, by label: the repositories
// found that use Git LFS (trust can be turned on there), every other
// repository found that `trusted` covers at its current identity, and every
// saved approval no found repository matches (its checkout is missing,
// offline or replaced), marked `missing`, so that any approval can be
// removed. Trust can only be removed for a repository without LFS; Pull all
// asks for it.
function trustListRepos(repos, trusted) {
  var found = (repos || []).filter(function(repo) { return !!repo && (repo.usesLfs === true || isTrusted(trusted, repo)) })
  var missing = (trusted || []).filter(function(entry) { return !isTrusted(found, entry) })
    .map(function(entry) {
      var parts = String(entry.path).split("/").filter(function(part) { return part !== "" })
      return { label: parts.length > 0 ? parts[parts.length - 1] : String(entry.path), path: String(entry.path), identity: String(entry.identity), missing: true }
    })
  return found.concat(missing)
    .sort(function(a, b) { return String(a.label).toLowerCase() < String(b.label).toLowerCase() ? -1 : 1 })
}

// The repositories a Pull all would pull, as { label, path, identity }: what
// the prompt binds the pull to.
function pullTargets(pullable) {
  return (pullable || []).filter(function(repo) { return !!repo })
    .map(function(repo) { return { label: String(repo.label || repo.name || repo.path), path: String(repo.path), identity: String(repo.identity || "") } })
}

// What Pull all asks about before it starts: the repositories it would pull
// that `trusted` doesn't cover at their current identity, as { label, path,
// identity }. One without an identity (no birth time, no bubblewrap) can't be
// trusted, so it isn't asked about (see unapprovablePullable).
function untrustedPullable(pullable, trusted) {
  return pullTargets((pullable || []).filter(function(repo) { return !!repo && !!repo.identity && !isTrusted(trusted, repo) }))
}

// The repositories Pull all would pull that can't be trusted: without an
// identity there is nothing to approve, so the helper leaves them out and the
// prompt names them apart.
function unapprovablePullable(pullable) {
  return pullTargets((pullable || []).filter(function(repo) { return !!repo && !repo.identity }))
}

// The approvals a Pull all step carries: only the one for its own path at
// the identity the step was queued with (none when that one is gone).
function stepApprovals(trusted, repo) {
  return (trusted || []).filter(function(entry) {
    return !!entry && !!repo && entry.path === String(repo.path) && entry.identity === String(repo.identity || "") && entry.identity !== ""
  })
}

// One text per prompt list, to tell whether a list changed (paths and
// identities, in order).
function promptKey(entries) {
  return JSON.stringify((entries || []).map(function(entry) { return [entry.path, entry.identity] }))
}

// Validation for the trustedRepositories setting.
function validTrustedList(value) {
  if (!Array.isArray(value) || value.length > 256) return "Use at most 256 trusted repositories."
  for (var i = 0; i < value.length; i++) {
    var item = value[i]
    if (!item || typeof item.path !== "string" || item.path.charAt(0) !== "/" || item.path.length > 4096
        || typeof item.identity !== "string" || item.identity === "" || item.identity.length > 384)
      return "Trusted repositories must be absolute paths."
  }
  return true
}

// The inline fetch error after a row's status line ("main · 3 changed · …").
function syncErrorText(repo, tr) {
  tr = tr || translate
  return repo && repo.syncError ? tr(String(repo.syncError)) : ""
}

function repositoryMeta(repo, tr, tn) {
  tr = tr || translate
  tn = tn || plural
  if (!repo) return ""
  if (repo.complete === false) return tr("Status unavailable") + " · " + tr(String(repo.error || ""))
  var parts = []
  var branch = String(repo.branch || tr("detached"))
  parts.push(branch)
  if (repo.ahead > 0) parts.push("↑" + tn("%1 commits", repo.ahead))
  if (repo.behind > 0) parts.push("↓" + tn("%1 commits", repo.behind))
  if (repo.dirtyCount > 0) parts.push(tr("%1 changed", [repo.dirtyCount]))
  return parts.join(" · ")
}

// The watcher's stderr when it stops: this prefix, then the reason. Without
// stderr it is the Service's own "Filesystem watcher exited". A fixed text is
// a catalog key; any other text (an OS error) shows as it is.
var WATCH_STOPPED = "Filesystem monitoring stopped: "

function watchDetailText(detail, tr) {
  tr = tr || translate
  var text = String(detail || "")
  if (text.indexOf(WATCH_STOPPED) !== 0) return tr(text)
  return tr("Filesystem monitoring stopped: %1", [tr(text.slice(WATCH_STOPPED.length))])
}

// Filesystem watcher retry: 30 s, doubling to 30 min while it keeps failing
// soon after starting; a run that lasted 10 min starts over at 30 s.
var WATCH_RETRY_MIN_MS = 30 * 1000
var WATCH_RETRY_MAX_MS = 30 * 60 * 1000
var WATCH_STABLE_MS = 10 * 60 * 1000

function watchRetry(currentMs, ranMs) {
  var delay = Number(ranMs) >= WATCH_STABLE_MS ? WATCH_RETRY_MIN_MS
    : Math.max(WATCH_RETRY_MIN_MS, Math.min(WATCH_RETRY_MAX_MS, Number(currentMs) || WATCH_RETRY_MIN_MS))
  return { delay: delay, next: Math.min(WATCH_RETRY_MAX_MS, delay * 2) }
}

function repositoryFolders(settings) {
  var value = settings ? settings.repositoryFolders : undefined
  // Omarchy can provide a QML sequence wrapper rather than a JavaScript array.
  return value === undefined ? [] : JSON.parse(JSON.stringify(value))
}

function parseFolderRows(rows) {
  // Since Qt 6.12 a list passed through a QML `var` signal argument (the
  // view's foldersEdited) arrives as a sequence wrapper, not an Array.
  if (rows && typeof rows === "object" && !Array.isArray(rows) && typeof rows.length === "number")
    rows = Array.prototype.slice.call(rows)
  if (!Array.isArray(rows) || rows.length > 32) return { error: "Use at most 32 repository folders." }
  var folders = []
  for (var i = 0; i < rows.length; i++) {
    // Existing string settings retain their original two-level scan.
    var row = typeof rows[i] === "string" ? {path: rows[i], depth: 2} : rows[i]
    if (!row || typeof row.path !== "string" || !/^(\/|~(?:\/|$))/.test(row.path.trim()))
      return { error: "Use an absolute path or ~/ for every folder." }
    if (!Number.isInteger(row.depth) || row.depth < 0 || row.depth > 5)
      return { error: "Choose a scan depth from 0 to 5 levels." }
    var path = row.path.trim()
    var existing = folders.find(function(folder) { return folder.path === path })
    if (existing) existing.depth = Math.max(existing.depth, row.depth)
    else folders.push({path: path, depth: row.depth})
  }
  return { folders: folders, error: "" }
}

// Schema fields of the two list settings, validated here (Preferences.js
// holds the others; Service.fields joins them).
var listFields = [{
  key: "repositoryFolders", type: "array", maxItems: 32, defaultValue: [],
  validate: function(value) { var parsed = parseFolderRows(value); return parsed.error ? parsed.error : true }
}]

// The helper's `pick-folder` reply (the last stdout line): {path} for a
// choice, {cancelled: true}, or {error: code} (the helper's code, or
// PORTAL_FAILED when the timeout backstop stopped it, else FAILED). Exit
// codes 126/127 (no helper for this CPU) are the caller's to check first.
function folderPickReply(exitCode, stdout) {
  var data = null
  try { data = JSON.parse(String(stdout || "").trim().split("\n").pop()) } catch (error) { data = null }
  if (exitCode === 0 && data && data.ok === true && data.cancelled === true) return { cancelled: true }
  if (exitCode === 0 && data && data.ok === true && typeof data.path === "string" && data.path.charAt(0) === "/")
    return { path: data.path }
  if (exitCode === 124 || exitCode === 137) return { error: "PORTAL_FAILED" }
  return { error: data && typeof data.code === "string" && /^[A-Z_]{1,40}$/.test(data.code) ? data.code : "FAILED" }
}

if (typeof module !== "undefined") {
  module.exports = {
    folderPickReply: folderPickReply,
    repositoryFolders: repositoryFolders,
    parseFolderRows: parseFolderRows,
    listFields: listFields,
    defaultStatus: defaultStatus,
    parseStatus: parseStatus,
    unavailableStatus: unavailableStatus,
    relativeTime: relativeTime,
    repositoryMeta: repositoryMeta,
    watchDetailText: watchDetailText,
    watchRetry: watchRetry,
    displayedRepos: displayedRepos,
    canPull: canPull,
    pullableRepos: pullableRepos,
    pullAllErrors: pullAllErrors,
    migrationEntries: migrationEntries,
    withTrust: withTrust,
    isTrusted: isTrusted,
    trustRevoked: trustRevoked,
    fetchOutcome: fetchOutcome,
    actionMessage: actionMessage,
    messageText: messageText,
    trustListRepos: trustListRepos,
    untrustedPullable: untrustedPullable,
    unapprovablePullable: unapprovablePullable,
    stepApprovals: stepApprovals,
    pullTargets: pullTargets,
    promptKey: promptKey,
    validTrustedList: validTrustedList,
    syncErrorText: syncErrorText
  }
}
