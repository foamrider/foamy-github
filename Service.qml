pragma Singleton
pragma ComponentBehavior: Bound
import QtQuick
import QtCore
import Quickshell
import Quickshell.Io
import Quickshell.Networking
import "kit"
import "Model.js" as Model
import "Preferences.js" as Schema
import "kit/FoamyPrefs.js" as Prefs
import "kit/FoamyNative.js" as FoamyNative

// Repository state and every Git helper, once per shell. 4.5 draws one bar
// (and so one Panel) per monitor; all of them read this singleton, and only
// the FoamyMember leader feeds it settings. It runs while at least one bar
// instance exists and stops its helpers when the last one goes.
Item {
  id: root

  property var settings: null
  // The widget's schema; the panel saves through the same fields. Every
  // setting below is read through it: a missing or invalid value reads as its
  // default, as in Settings. (JSON copy: Omarchy can hand a list over as a QML
  // sequence wrapper.)
  readonly property var fields: Schema.fields.concat(Model.listFields)
  readonly property var preferences: Prefs.values(fields, JSON.parse(JSON.stringify(settings || {})))
  readonly property bool active: FoamyShared.memberCount("github") > 0
  function tr(label, values) {
    return FoamyI18n.t(label, values)
  }
  property var status: Model.defaultStatus()
  property double lastChecked: 0
  // The folders and trust the running (or last) status check was started
  // with; a check that a settings change overtook is dropped and repeated.
  property string scannedFolders: ""
  property string scannedTrust: ""
  // The trust of the status shown (a status check's or the watcher's):
  // Pull all after the prompt waits until it is the current one.
  property string statusTrust: ""
  property bool refreshing: false
  property bool syncing: false
  property bool repositoryActionRunning: false
  property bool scheduledFetchPending: false
  // Keep message data so an in-flight operation follows language changes.
  property var actionMessages: []
  readonly property string actionStatus: Model.messageText(actionMessages, root.tr, FoamyI18n.tn)
  function setActionStatus(label, values) {
    actionMessages = label ? [
      {
        label: label,
        values: values || []
      }
    ] : []
  }
  // The last push, pull, Pull all or fetch failure, or the missing helper,
  // as message data like actionMessages, so a kept failure follows language
  // changes too; a text that is no template has no values (see
  // Model.messageText). It outlives the status refresh that follows it and
  // goes when the next push, pull or fetch starts; a failed status check is
  // the status's own error.
  property var operationErrors: []
  readonly property string operationError: Model.messageText(operationErrors, root.tr, FoamyI18n.tn)
  property bool watchFailed: false
  readonly property string watchError: !inotifyEnabled || !watchFailed ? "" : refreshIntervalSec > 0 ? "Live monitoring unavailable; using timed refresh." : "Live monitoring unavailable; automatic local refresh is disabled."
  property string watchDetail: ""
  // The panel translates lastError as one catalog key, so what is not one
  // is translated here: the kept failure, and the watcher's failure with its
  // stop reason, before they are joined.
  // A failed status check shows first, since no row is current while it
  // lasts; a kept action failure shows again once a status check works.
  readonly property string lastError: (status.ok === false ? String(status.error || "") : "") || operationError || (watchError ? root.tr(watchError) + (watchDetail ? " " + Model.watchDetailText(watchDetail, root.tr) : "") : "") || (totals.unavailableRepos > 0 ? "Some repository checks are incomplete. Open the affected repository in lazygit, then refresh." : "")
  property bool monitoring: false
  property bool watchRestartRequested: false
  property Watcher watchProcess: null
  // Watcher retry backoff: 30 s doubling to 30 min; reset after a stable run.
  property int watchRetryMs: Model.WATCH_RETRY_MIN_MS
  property double watchStartedAt: 0
  // The start of the running watcher's stderr. The watcher lives as long as
  // the shell, so only watchStderrLimit characters are kept (240 are shown).
  readonly property int watchStderrLimit: 4096
  property string watchStderr: ""

  // The native helper (bin/<arch>/foamy-github-helper). Exit 126/127: none
  // for this CPU; then it is never started again (no retry loop).
  readonly property string pluginDir: FoamyNative.localPath(Qt.resolvedUrl("."))
  property var helperCommandOverride: []
  property bool helperUnavailable: false
  property int nextRunId: 0
  property bool statusPending: false
  property int statusTimeoutMs: 120000
  property int syncTimeoutMs: 300000
  property int actionTimeoutMs: 90000
  // Allow 30 minutes for Git plus two minutes for repository checks, commit counting and cleanup.
  readonly property int pullTimeoutMs: 32 * 60 * 1000
  function helperCommand(args) {
    return root.helperCommandOverride.length > 0 ? root.helperCommandOverride : FoamyNative.command(root.pluginDir, "foamy-github-helper", args)
  }
  function markUnavailable(exitCode) {
    if (!FoamyNative.unavailable(exitCode))
      return false
    if (!root.helperUnavailable)
      console.warn("foamy.github: the native helper isn't available for this CPU (exit", exitCode + ")")
    root.helperUnavailable = true
    root.operationErrors = [
      {
        label: FoamyNative.UNAVAILABLE_TEXT
      }
    ]
    status = Model.unavailableStatus(status, FoamyNative.UNAVAILABLE_TEXT)
    return true
  }
  readonly property var repositoryFolders: preferences.repositoryFolders
  readonly property string folderArguments: Model.argumentJson(repositoryFolders)
  onFolderArgumentsChanged: {
    // An intervening selection invalidates the fetch even if the folders change back.
    if (root.syncing)
      syncProcess.folderSelectionChanged = true
    Qt.callLater(root.restartWatcher, true)
  }
  readonly property alias localTrust: approvals
  LocalTrust {
    id: approvals
    active: root.active && root.settings !== null
    pluginDir: root.pluginDir
    legacy: Model.migrationEntries(root.settings, FoamyNative.localPath(StandardPaths.writableLocation(StandardPaths.HomeLocation)))
  }
  readonly property var trustedRepositories: approvals.entries
  readonly property string trustArguments: Model.helperJson(trustedRepositories)
  // A revocation (an entry removed) applies at once: a status check or fetch
  // still running with that entry is stopped, as the watcher's restart stops
  // its Git processes (the helper's SIGTERM ends every Git group). Its exit
  // handler redoes the check, and the fetch runs again with the new trust.
  // A grant stops nothing: the running job is merely missing the new entry.
  onTrustArgumentsChanged: {
    if (statusProcess.running && Model.trustRevoked(root.scannedTrust, root.trustArguments))
      statusProcess.running = false
    if (syncProcess.running && Model.trustRevoked(root.fetchTrust, root.trustArguments)) {
      root.fetchRestartRequested = true
      syncProcess.running = false
    }
    Qt.callLater(root.restartWatcher, true)
  }
  // The trust the running (or last) fetch was started with.
  property string fetchTrust: ""
  property bool fetchRestartRequested: false
  function helperArguments(snapshot = root.trustArguments) {
    var options = ["--folders-json", folderArguments]
    // Use safe checks while the store is unavailable or has no approvals.
    return options.concat(snapshot !== "[]" ? ["--local-trust", String(snapshot.length)] : ["--trusted-json", "[]"])
  }
  readonly property var repos: status.repos || []
  // Shown in the popup: local changes, ahead/behind, or a failed last fetch (its error is on the row).
  readonly property var affectedRepos: Model.displayedRepos(repos)
  readonly property var totals: status.totals || Model.defaultStatus().totals
  readonly property var sync: status.sync || Model.defaultStatus().sync
  readonly property bool inotifyEnabled: preferences.inotifyEnabled
  onInotifyEnabledChanged: Qt.callLater(root.restartWatcher, true)
  readonly property int watchLimit: preferences.watchLimit
  readonly property int repoWatchLimit: preferences.skipLargeRepos ? preferences.repoWatchLimit : 0
  onWatchLimitChanged: if (inotifyEnabled)
    Qt.callLater(root.restartWatcher, true)
  onRepoWatchLimitChanged: if (inotifyEnabled)
    Qt.callLater(root.restartWatcher, true)
  // 0 turns timed refresh off.
  readonly property int refreshIntervalSec: preferences.refreshIntervalSec
  readonly property int fetchIntervalSec: preferences.fetchIntervalSec
  readonly property bool busy: refreshing || syncing || repositoryActionRunning || pullingAll
  // A limited connectivity probe can still allow Git access; block offline/portal states.
  readonly property bool networkReady: Networking.connectivity === NetworkConnectivity.Full || Networking.connectivity === NetworkConnectivity.Limited

  onNetworkReadyChanged: {
    if (networkReady && active)
      networkReadyTimer.restart()
    else
      networkReadyTimer.stop()
  }

  onActiveChanged: {
    if (active) {
      // Queued, after the settings the leader hands over (see restartWatcher).
      Qt.callLater(root.restartWatcher, true)
      if (networkReady)
        networkReadyTimer.start()
      return
    }
    // The last bar instance went away (plugin disabled): stop every helper.
    root.settings = null
    networkReadyTimer.stop()
    watchRefreshDeadline.stop()
    statusDeadline.stop()
    syncDeadline.stop()
    actionDeadline.stop()
    statusPending = false
    scheduledFetchPending = false
    fetchRestartRequested = false
    watchRestartRequested = false
    pullAllQueue = []
    pullAllResult = null
    if (watchProcess)
      watchProcess.retire()
    statusProcess.runId = 0
    syncProcess.runId = 0
    repositoryActionProcess.runId = 0
    statusProcess.running = false
    syncProcess.running = false
    repositoryActionProcess.running = false
    monitoring = false
    refreshing = false
    syncing = false
    repositoryActionRunning = false
    setActionStatus("")
    // No failure may stay on the shared Service for the next bar.
    operationErrors = []
  }

  // Popup opened: with live monitoring the rows are already current, so
  // don't rebuild every watch plan; otherwise take one fresh status.
  function popupOpened() {
    if (!(root.inotifyEnabled && root.monitoring))
      root.refresh()
  }

  // Starts the watcher (without live monitoring, a status check), stopping
  // a running one first. The Service turning active and a change of
  // folders, trust or live monitoring all queue the same call,
  // Qt.callLater(root.restartWatcher, true), which runs once per event-loop
  // turn: at shell start the bar's first member makes the Service active
  // before the leader hands over the settings, and those handlers fire for
  // their first values too, so the watcher starts once, with the settings.
  function restartWatcher(resetBackoff) {
    if (!root.active || root.helperUnavailable)
      return
    if (resetBackoff)
      root.watchRetryMs = Model.WATCH_RETRY_MIN_MS
    root.monitoring = false
    watchRetry.stop()
    if (watchProcess) {
      root.watchRestartRequested = true
      watchRefreshDeadline.stop()
      watchProcess.retire()
      return
    }
    root.watchRestartRequested = false
    root.watchFailed = false
    root.watchDetail = ""
    if (!root.inotifyEnabled) {
      root.refresh()
      return
    }
    const snapshot = root.trustArguments
    root.watchProcess = watchFactory.createObject(root, {
      runId: ++root.nextRunId,
      folders: root.folderArguments,
      launchTrust: snapshot,
      totalLimit: root.watchLimit,
      repositoryLimit: root.repoWatchLimit,
      command: root.helperCommand(["watch", "--watch-limit", String(root.watchLimit), "--repo-watch-limit", String(root.repoWatchLimit)].concat(root.helperArguments(snapshot)))
    })
    var watcher = root.watchProcess
    root.watchStartedAt = Date.now()
    root.watchStderr = ""
    root.refreshing = true
    watchRefreshDeadline.restart()
    watcher.running = true
    if (!watcher.running)
      root.finishWatch(watcher, -1)
  }

  function refresh(afterFetch = false) {
    if (!root.active || root.helperUnavailable)
      return
    if (watchProcess && watchProcess.running && watchProcess.acceptsOutput()) {
      watchProcess.requestUpdate("refresh")
      return
    }
    if (statusProcess.runId !== 0) {
      // That scan may have read the refs before the fetch completed.
      if (afterFetch === true)
        root.statusPending = true
      return
    }
    if (statusProcess.running) {
      root.statusPending = true
      return
    }
    var id = ++root.nextRunId
    statusProcess.runId = id
    root.statusPending = false
    root.refreshing = true
    root.scannedFolders = root.folderArguments
    root.scannedTrust = root.trustArguments
    statusDeadline.restart()
    statusProcess.launchTrust = root.scannedTrust
    statusProcess.command = helperCommand(["status"].concat(helperArguments(root.scannedTrust)))
    statusProcess.running = true
    if (!statusProcess.running && statusProcess.runId === id)
      root.finishStatus(id, -1, "", "Repository status failed")
  }

  // "ok" when a fetch started, else why not: "unavailable" (no helper for
  // this CPU), "busy" (a refresh, fetch or repository action runs) or
  // "offline" (the network isn't ready). The IPC `refresh` answers this.
  function fetch() {
    const result = synchronize()
    if (result === "offline")
      root.refresh()
    return result
  }

  function fetchWhenIdle() {
    if (!root.networkReady) {
      scheduledFetchPending = false
      return
    }
    if (root.syncing) {
      scheduledFetchPending = false
      return
    }
    if (root.refreshing || root.repositoryActionRunning || root.pullingAll || syncProcess.running) {
      // Keep a timer collision or foreground action from dropping the fetch.
      scheduledFetchPending = true
      return
    }
    scheduledFetchPending = false
    root.fetch()
  }

  function retryScheduledFetch() {
    if (!scheduledFetchPending)
      return
    Qt.callLater(function () {
      root.fetchWhenIdle()
    })
  }

  function synchronize() {
    if (!root.active || root.helperUnavailable)
      return "unavailable"
    if (root.busy || syncProcess.running)
      return "busy"
    if (!root.networkReady) {
      setActionStatus("Waiting for network…")
      actionMessageTimer.restart()
      return "offline"
    }
    var id = ++root.nextRunId
    syncProcess.folderSelectionChanged = false
    syncProcess.runId = id
    syncing = true
    operationErrors = []
    // An earlier completion timer must not clear the new progress title.
    actionMessageTimer.stop()
    setActionStatus("Fetching repositories…")
    fetchTrust = trustArguments
    syncDeadline.restart()
    syncProcess.launchTrust = root.fetchTrust
    syncProcess.command = helperCommand(["fetch"].concat(helperArguments(root.fetchTrust)))
    syncProcess.running = true
    if (!syncProcess.running && syncProcess.runId === id)
      finishSync(id, -1, "", "Repository synchronization failed")
    return "ok"
  }

  function pushRepository(repo) {
    runRepositoryAction("push", repo)
  }

  function pullRepository(repo) {
    runRepositoryAction("pull", repo)
  }

  // Pull all: every repository a row's Pull would take, one at a time, each
  // as the helper's `pull-all` step with the trust of that moment. The helper
  // checks each again and pulls only a repository trusted at its current
  // identity; it leaves the others out and says so. The next pull starts as
  // the previous one exits, before its status refresh.
  readonly property var pullableRepos: Model.pullableRepos(repos)
  // Pull all asks before pulling a checkout without a matching local approval.
  readonly property var untrustedPullable: Model.untrustedPullable(pullableRepos, trustedRepositories)
  // Those it can't ask about: without an identity (no bubblewrap, or no
  // birth time) a repository can't be trusted, so Pull all leaves it out.
  readonly property var unapprovablePullable: Model.unapprovablePullable(pullableRepos)
  property var pullAllQueue: []
  // { pulled, skipped: [label], unapprovable: count, failures: [message
  // data], current: label }
  // while running
  property var pullAllResult: null
  readonly property bool pullingAll: pullAllResult !== null
  // `targets`: the repositories ({path, identity}) the user saw, which must
  // still be exactly the pullable ones; `leftOut`: those of them the user
  // chose not to trust (the prompt's Skip), not queued and reported as left
  // out like the helper's refusals. "started", "busy" or "changed".
  function pullAll(targets, leftOut) {
    if (root.busy || !root.active)
      return "busy"
    if (pullableRepos.length === 0 || Model.promptKey(Model.pullTargets(pullableRepos)) !== Model.promptKey(targets))
      return "changed"
    // Left out without a helper run: those the user didn't trust (Skip),
    // and those that can't be trusted (no identity), which only their
    // count names.
    var skip = (leftOut || []).concat(unapprovablePullable).map(function (entry) {
      return String(entry.path)
    })
    pullAllResult = {
      pulled: 0,
      skipped: (leftOut || []).map(function (entry) {
        return String(entry.label)
      }),
      unapprovable: unapprovablePullable.length,
      failures: [],
      current: ""
    }
    pullAllQueue = pullableRepos.filter(function (repo) {
      return skip.indexOf(String(repo.path)) < 0
    })
    pullNext()
    return "started"
  }
  // A Pull all the panel didn't start after its prompt: why, on the warning line.
  function reportPullAllProblem(label) {
    actionMessageTimer.stop()
    setActionStatus("")
    operationErrors = [
      {
        label: label
      }
    ]
  }
  function pullNext() {
    while (pullAllQueue.length > 0) {
      var repo = pullAllQueue[0]
      pullAllQueue = pullAllQueue.slice(1)
      pullAllResult.current = String(repo.label || repo.name || "repository")
      if (runRepositoryAction("pull-all", repo))
        return
    }
    finishPullAll()
  }
  function finishPullAll() {
    var result = pullAllResult
    pullAllResult = null
    pullAllQueue = []
    if (!result)
      return
    actionMessages = result.pulled > 0 ? [
      {
        label: "Pulled %1 repositories",
        count: result.pulled
      }
    ] : []
    operationErrors = Model.pullAllErrors(result.skipped, result.failures, result.unapprovable)
  }

  // `pull-all`: the next Pull all step, which may follow a status refresh the
  // previous step started (the helper's lock still keeps Git operations apart).
  function runRepositoryAction(mode, repo) {
    var queued = mode === "pull-all"
    if ((queued ? root.repositoryActionRunning || root.syncing : root.busy) || repositoryActionProcess.running || !root.active || root.helperUnavailable || !repo || !repo.path || repo.complete !== true)
      return false
    var id = ++root.nextRunId
    repositoryActionProcess.runId = id
    repositoryActionRunning = true
    operationErrors = []
    actionMessageTimer.stop()
    setActionStatus(mode === "push" ? "Pushing %1…" : "Pulling %1…", [String(repo.label || repo.name || "repository")])
    actionDeadline.interval = mode !== "push" ? root.pullTimeoutMs : Math.max(1, root.actionTimeoutMs)
    actionDeadline.restart()
    // Each step carries its original path and identity. A replacement
    // approved during the run still needs a new Pull all.
    const snapshot = queued ? Model.helperJson(Model.stepApprovals(trustedRepositories, repo)) : root.trustArguments
    repositoryActionProcess.launchTrust = snapshot
    repositoryActionProcess.command = helperCommand([mode].concat(Model.repositoryArgs(String(repo.path)), helperArguments(snapshot)))
    repositoryActionProcess.running = true
    if (!repositoryActionProcess.running && repositoryActionProcess.runId === id)
      finishRepositoryAction(id, -1, "", "Repository action failed")
    return true
  }

  function applyStatus(raw, trust) {
    var next = Model.parseStatus(raw)
    if (!next.ok) {
      failStatus(next.error || "Failed to read repository status")
      return false
    }
    statusTrust = trust
    status = next
    lastChecked = Date.now() / 1000
    return true
  }

  function failStatus(message) {
    status = Model.unavailableStatus(status, message)
  }

  function openRepository(repo) {
    if (!repo || !repo.path)
      return
    Quickshell.execDetached(["uwsm-app", "--", "xdg-terminal-exec", "--app-id=org.omarchy.terminal", "--title=lazygit - " + String(repo.name || "repository"), "-e", "bash", "-c", "cd -- \"$1\" && exec lazygit", "_", String(repo.path)])
  }

  Timer {
    interval: Math.max(1, root.refreshIntervalSec) * 1000
    repeat: true
    running: root.active && root.refreshIntervalSec > 0 && (!root.monitoring || root.status.timedRepositories.length > 0)
    triggeredOnStart: false
    onTriggered: {
      if (!root.monitoring) {
        root.refresh()
      } else if (!root.busy && root.watchProcess && root.watchProcess.acceptsOutput()) {
        // The watcher owns the full snapshot. Poll only the skipped rows.
        root.watchProcess.requestUpdate("poll")
      }
    }
  }

  // A failed watcher keeps the existing interval as fallback and retries with
  // backoff, so a deterministic failure (watch limit, one huge repository)
  // costs a full scan every 30 minutes at most, not every 30 seconds.
  Timer {
    id: watchRetry
    interval: Model.WATCH_RETRY_MIN_MS
    repeat: false
    onTriggered: if (root.active && root.inotifyEnabled && !root.watchProcess)
      root.restartWatcher(false)
  }

  Timer {
    id: watchRefreshDeadline
    interval: Math.max(1, root.statusTimeoutMs)
    repeat: false
    onTriggered: if (root.watchProcess)
      root.watchProcess.expire()
  }

  function resumeWatcher() {
    if (root.watchRestartRequested && !root.watchProcess)
      root.restartWatcher()
  }

  function finishWatch(watcher, exitCode) {
    if (watcher !== root.watchProcess)
      return
    var fallbackDetail = watcher.timedOut ? "Git inspection timed out. Open the repository in lazygit and retry." : "Filesystem watcher exited"
    var ran = Date.now() - root.watchStartedAt
    var retry = Model.watchRetry(root.watchRetryMs, ran)
    root.watchProcess = null
    watcher.destroy()
    watchRefreshDeadline.stop()
    root.monitoring = false
    root.refreshing = false
    if (root.watchRestartRequested) {
      Qt.callLater(root.resumeWatcher)
      return
    }
    if (!root.active)
      return
    if (root.markUnavailable(exitCode))
      return
    root.watchFailed = true
    root.watchDetail = String(root.watchStderr || fallbackDetail || "Filesystem watcher exited").trim().slice(0, 240)
    watchRetry.interval = retry.delay
    root.watchRetryMs = retry.next
    console.warn("foamy.github:", root.watchDetail, "(retrying in", Math.round(retry.delay / 1000), "s)")
    if (root.inotifyEnabled)
      watchRetry.restart()
    root.refresh()
    root.retryScheduledFetch()
  }

  // Let the native SIGTERM handler stop the Git groups it owns. Keep the
  // job busy through its exit. A wedged helper gets one bounded grace period.
  component HelperProcess: Process {
    id: job
    property string launchTrust: "[]"
    stdinEnabled: true
    onStarted: if (launchTrust !== "[]")
      write(launchTrust)
    property int runId: 0
    property bool timedOut: false
    property Timer grace: Timer {
      interval: 1000
      onTriggered: if (job.running && job.timedOut)
        job.signal(9)
    }
    onRunIdChanged: {
      grace.stop()
      timedOut = false
    }
    function expire() {
      if (!running || runId === 0 || timedOut)
        return
      timedOut = true
      grace.restart()
      job.signal(15)
    }
  }

  Component {
    id: watchFactory
    Watcher {}
  }

  component Watcher: HelperProcess {
    id: watcher
    property string folders
    required property int totalLimit
    required property int repositoryLimit
    property bool retired: false
    property bool awaitingReply: false
    property bool refreshQueued: false
    function requestUpdate(command) {
      // A single outstanding request ties the next acknowledgement to this
      // write. A later full refresh may include edits made since it started.
      if (!root.monitoring || awaitingReply) {
        if (command === "refresh")
          refreshQueued = true
        return
      }
      awaitingReply = true
      root.refreshing = true
      watchRefreshDeadline.restart()
      write(command + "\n")
    }
    function retire() {
      retired = true
      running = false
    }
    function acceptsOutput() {
      return watcher === root.watchProcess && root.active && root.inotifyEnabled && !retired && !timedOut && folders === root.folderArguments && launchTrust === root.trustArguments && totalLimit === root.watchLimit && repositoryLimit === root.repoWatchLimit
    }
    stdout: SplitParser {
      onRead: function (line) {
        if (!watcher.acceptsOutput())
          return
        if (!root.applyStatus(line, watcher.launchTrust)) {
          watcher.retire()
          return
        }
        // Applying status emits signals that can unload or change settings.
        if (!watcher.acceptsOutput())
          return
        if (watcher.awaitingReply && !root.status.watchRequestComplete)
          return
        watcher.awaitingReply = false
        watchRefreshDeadline.stop()
        root.monitoring = true
        root.watchFailed = false
        if (watcher.refreshQueued) {
          watcher.refreshQueued = false
          root.refresh()
          return
        }
        root.refreshing = false
        root.retryScheduledFetch()
      }
    }
    stderr: SplitParser {
      splitMarker: ""
      onRead: function (data) {
        if (watcher.acceptsOutput() && root.watchStderr.length < root.watchStderrLimit)
          root.watchStderr += String(data).slice(0, root.watchStderrLimit - root.watchStderr.length)
      }
    }
    onExited: function (exitCode) {
      root.finishWatch(watcher, exitCode)
    }
    onRunningChanged: if (!running)
      root.finishWatch(watcher, -1)
  }

  Timer {
    id: networkReadyTimer
    // Let DNS and routes settle briefly after NetworkManager reports Full.
    interval: 2000
    repeat: false
    onTriggered: {
      if (root.syncing)
        return
      if (root.refreshing || root.repositoryActionRunning) {
        restart()
        return
      }
      root.fetchWhenIdle()
    }
  }

  Timer {
    interval: root.fetchIntervalSec * 1000
    repeat: true
    running: root.active && root.networkReady
    triggeredOnStart: false
    onTriggered: root.fetchWhenIdle()
  }

  Timer {
    id: actionMessageTimer
    interval: 5000
    repeat: false
    onTriggered: root.setActionStatus("")
  }

  Timer {
    id: statusDeadline
    interval: Math.max(1, root.statusTimeoutMs)
    repeat: false
    onTriggered: statusProcess.expire()
  }

  function finishStatus(id, exitCode, stdoutText, stderrText) {
    if (id === 0 || id !== statusProcess.runId)
      return
    if (statusProcess.timedOut) {
      exitCode = -1
      stdoutText = ""
      stderrText = "Git inspection timed out. Open the repository in lazygit and retry."
    }
    statusProcess.runId = 0
    statusDeadline.stop()
    root.refreshing = false
    // Stopped by the last bar's unload: nothing to show, and no error may
    // stay on the shared Service for the next bar.
    if (!root.active)
      return
    // Do not display a scan of the old folders or trust after settings change mid-scan.
    if (root.scannedFolders !== root.folderArguments || root.scannedTrust !== root.trustArguments) {
      root.refresh()
      return
    }
    if (root.monitoring)
      return
    if (root.markUnavailable(exitCode))
      return
    if (exitCode === 0)
      root.applyStatus(stdoutText, root.scannedTrust)
    else
      root.failStatus(String(stderrText || "Repository status failed").trim().slice(0, 240))
    root.retryScheduledFetch()
  }

  HelperProcess {
    id: statusProcess
    stdout: StdioCollector {
      id: statusOutput
      waitForEnd: true
    }
    stderr: StdioCollector {
      id: statusError
      waitForEnd: true
    }
    onExited: function (exitCode) {
      root.finishStatus(statusProcess.runId, exitCode, statusOutput.text, statusError.text)
    }
    onRunningChanged: {
      if (running)
        return
      if (statusProcess.runId !== 0)
        root.finishStatus(statusProcess.runId, -1, "", "Repository status failed")
      if (root.statusPending && root.active && !root.helperUnavailable) {
        root.statusPending = false
        Qt.callLater(root.refresh)
      }
    }
  }

  Timer {
    id: syncDeadline
    interval: Math.max(1, root.syncTimeoutMs)
    repeat: false
    onTriggered: syncProcess.expire()
  }

  function finishSync(id, exitCode, stdoutText, stderrText) {
    if (id === 0 || id !== syncProcess.runId)
      return
    if (syncProcess.timedOut) {
      exitCode = -1
      stdoutText = ""
      stderrText = "Git operation timed out. Check the repository in lazygit before retrying."
    }
    syncProcess.runId = 0
    syncDeadline.stop()
    root.syncing = false
    var restart = root.fetchRestartRequested
    var outcome = null
    root.fetchRestartRequested = false
    if (!root.active) {
      root.setActionStatus("")
      return
    }
    if (restart) {
      // Stopped for a trust revocation: fetch again with the new trust once
      // the status check the trust change started has finished.
      root.setActionStatus("")
      root.scheduledFetchPending = true
      root.retryScheduledFetch()
      return
    }
    if (syncProcess.folderSelectionChanged) {
      root.setActionStatus("")
      root.refresh(true)
      return
    }
    if (root.markUnavailable(exitCode)) {
      root.setActionStatus("")
      return
    }
    outcome = Model.fetchOutcome(exitCode, stdoutText, stderrText)
    if (outcome.status === "busy") {
      root.setActionStatus(outcome.message || "Repository synchronization is already running")
    } else if (outcome.status === "done") {
      root.actionMessages = outcome.failed > 0 ? [
        {
          label: "%1 repositories failed to fetch",
          values: [outcome.failed],
          count: outcome.failed
        }
      ] : [
        {
          label: "Fetch complete",
          values: []
        }
      ]
    } else {
      root.setActionStatus("")
      root.operationErrors = [
        {
          label: outcome.message
        }
      ]
    }
    actionMessageTimer.restart()
    root.refresh(true)
  }

  HelperProcess {
    id: syncProcess
    property bool folderSelectionChanged: false
    stdout: StdioCollector {
      id: syncOutput
      waitForEnd: true
    }
    stderr: StdioCollector {
      id: syncError
      waitForEnd: true
    }
    onExited: function (exitCode) {
      root.finishSync(syncProcess.runId, exitCode, syncOutput.text, syncError.text)
    }
    onRunningChanged: {
      if (running)
        return
      if (syncProcess.runId !== 0)
        root.finishSync(syncProcess.runId, -1, "", "Repository synchronization failed")
      root.retryScheduledFetch()
    }
  }

  Timer {
    id: actionDeadline
    repeat: false
    onTriggered: repositoryActionProcess.expire()
  }

  function finishRepositoryAction(id, exitCode, stdoutText, stderrText) {
    if (id === 0 || id !== repositoryActionProcess.runId)
      return
    if (repositoryActionProcess.timedOut) {
      exitCode = -1
      stdoutText = ""
      stderrText = "Git operation timed out. Check the repository in lazygit before retrying."
    }
    repositoryActionProcess.runId = 0
    actionDeadline.stop()
    root.repositoryActionRunning = false
    if (!root.active || root.markUnavailable(exitCode)) {
      root.pullAllQueue = []
      root.pullAllResult = null
      root.setActionStatus("")
      return
    }
    var result = null
    var failure = null
    var step = null
    try {
      if (String(stdoutText || "").trim() !== "")
        result = JSON.parse(String(stdoutText))
    } catch (e) {}
    // The failure, if this is one: the reply's message, or without a reply
    // the helper's stderr as it is.
    failure = result ? Model.actionMessage(result, "Repository action failed") : {
      label: String(stderrText || "Repository action failed").trim()
    }
    if (root.pullingAll) {
      step = root.pullAllResult
      if (result && result.ok)
        step.pulled++
      else if (result && result.skipped === true)
        step.skipped.push(step.current)
      else
        step.failures.push(failure)
      root.pullAllResult = step
      if (!repositoryActionProcess.running)
        root.continuePullAll()
      return
    }
    if (result && (result.ok || result.busy)) {
      root.actionMessages = [Model.actionMessage(result, "Repository action complete")]
      root.operationErrors = []
    } else {
      root.setActionStatus("")
      root.operationErrors = [failure]
    }
    actionMessageTimer.restart()
    root.refresh()
    root.retryScheduledFetch()
  }

  function continuePullAll() {
    if (!root.pullingAll || root.repositoryActionRunning || repositoryActionProcess.running)
      return
    root.pullNext()
    if (root.pullingAll)
      return
    actionMessageTimer.restart()
    root.refresh()
    root.retryScheduledFetch()
  }

  HelperProcess {
    id: repositoryActionProcess
    stdout: StdioCollector {
      id: repositoryActionOutput
      waitForEnd: true
    }
    stderr: StdioCollector {
      id: repositoryActionError
      waitForEnd: true
    }
    onExited: function (exitCode) {
      root.finishRepositoryAction(repositoryActionProcess.runId, exitCode, repositoryActionOutput.text, repositoryActionError.text)
    }
    onRunningChanged: {
      if (running)
        return
      if (repositoryActionProcess.runId !== 0)
        root.finishRepositoryAction(repositoryActionProcess.runId, -1, "", "Repository action failed")
      if (root.pullingAll && !root.repositoryActionRunning)
        Qt.callLater(root.continuePullAll)
    }
  }
}
