pragma ComponentBehavior: Bound
import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "kit"
import "Model.js" as Model
import "kit/FoamyNative.js" as FoamyNative

// Foamy GitHub bar widget: one per bar (4.5 draws a bar per monitor). State
// and Git helpers live in the Service singleton, once per shell; the
// FoamyMember leader feeds it this widget's settings and owns the IPC target.
Panel {
  id: root

  moduleName: "foamy.github"
  ipcTarget: "foamy.github"
  manageIpc: false

  readonly property bool editingSettings: settingsState.editing
  // Local errors (folder validation, paste, folder browser); save errors come from prefs.
  property string settingsError: ""
  property int browsingRow: -1
  property bool returningFromBrowser: false
  readonly property alias popup: popup
  readonly property alias prefs: prefs
  readonly property var view: popup.bodyItem

  readonly property var totals: Service.totals
  readonly property string tooltipText: (view ? view.healthText : FoamyI18n.tn("%1 repositories", Service.status.repoCount)) + "\n" + FoamyI18n.t("Left: details · Middle: fetch")

  FoamyMember {
    id: member
    scope: "github"
    demanding: root.opened
  }
  Binding {
    target: Service
    property: "settings"
    value: root.settings
    when: member.isLeader
    restoreMode: Binding.RestoreNone
  }

  FoamyIpc {
    target: "foamy.github"
    enabled: member.isLeader
    function open(): void {
      root.open()
    }
    function close(): void {
      root.close()
    }
    function show(): void {
      root.open()
    }
    function hide(): void {
      root.close()
    }
    function toggle(): void {
      root.toggle()
    }
    function settings(): void {
      root.openSettings()
    }
    // ok, busy, offline or unavailable: whether a fetch started (Service.fetch).
    function refresh(): string {
      return Service.fetch()
    }
    function status(): string {
      return JSON.stringify({
        repositories: Service.status.repoCount,
        affected: Service.status.affectedCount,
        totals: Service.totals,
        syncing: Service.syncing,
        monitoring: Service.monitoring
      })
    }
  }

  onOpenedChanged: {
    if (opened && !returningFromBrowser)
      Service.popupOpened()
    else if (!opened)
      cancelTrustPrompt()
  }

  // Settings open from the cog, `s` or IPC (also on a closed popup) and reset
  // only when the popup closes; the folder browser round trip keeps them.
  FoamySettingsState {
    id: settingsState
    panel: root
    holdOnClose: root.returningFromBrowser
    onShown: root.settingsError = ""
  }
  function openSettings() {
    settingsState.show()
  }
  function closeSettings() {
    settingsState.hide()
  }

  // The schema the Service reads its settings through.
  readonly property var fields: Service.fields
  FoamyPrefsQueue {
    id: prefs
    bar: root.bar
    moduleName: root.moduleName
    fields: root.fields
    settings: root.settings
  }
  // A list hand-edited into an invalid shape reads as empty, and FoamyPrefs
  // refuses to replace it (that would drop every entry): say so, and keep its
  // editor locked until shell.json is fixed.
  readonly property bool foldersLocked: prefs.storedProblem("repositoryFolders") !== ""
  readonly property bool trustLocked: !Service.localTrust.ready
  readonly property string storedError: foldersLocked ? "The repository folders saved in shell.json aren't valid, so no folders are checked. Fix them in shell.json." : Service.localTrust.error
  readonly property bool retryLocalTrust: trustLocked && !Service.localTrust.busy && !foldersLocked && settingsError === "" && prefs.error === "" && Service.localTrust.error !== "" && Service.localTrust.error !== FoamyNative.UNAVAILABLE_TEXT
  readonly property string pageError: settingsError !== "" ? settingsError : prefs.error !== "" ? FoamyI18n.t(prefs.error) : storedError !== "" ? FoamyI18n.t(storedError) : ""

  function save(key, value) {
    settingsError = ""
    prefs.save(key, value)
  }

  property int trustRequestGeneration: 0
  property var trustQueue: []
  property int identityTimeoutMs: 10000
  property var identityCommandOverride: []

  // Per-repository trust (offered for Git LFS repositories).
  function setTrusted(repo, trusted) {
    if (!repo || !repo.path || !repo.identity)
      return
    if (trustLocked)
      return
    var path = String(repo.path)
    var entry = {
      path: path,
      identity: String(repo.identity)
    }
    settingsError = ""
    trustQueue = trustQueue.filter(function (item) {
      return item.path !== path
    })
    if (!trusted) {
      if (identityCheck.repo && identityCheck.repo.path === path) {
        trustRequestGeneration++
        identityDeadline.stop()
        identityCheck.activeGeneration = 0
        identityCheck.repo = null
        identityCheck.running = false
      }
      saveTrustEntry(entry, false)
      return
    }
    if (Service.helperUnavailable) {
      settingsError = FoamyI18n.t(Service.operationError)
      return
    }
    // Trust is saved only if the repository at that path is still the one
    // that was inspected: re-verify its identity from a fresh pin first.
    if (identityCheck.repo && identityCheck.repo.path === path) {
      if (identityCheck.repo.identity === entry.identity)
        return
      trustRequestGeneration++
      identityDeadline.stop()
      identityCheck.activeGeneration = 0
      identityCheck.repo = null
      trustQueue = [entry].concat(trustQueue)
      identityCheck.running = false
      if (!identityCheck.running)
        startNextIdentityCheck()
      return
    }
    if (trustQueue.length >= 256)
      return
    trustQueue = trustQueue.concat([entry])
    startNextIdentityCheck()
  }

  function startNextIdentityCheck() {
    if (identityCheck.activeGeneration !== 0 || identityCheck.running || trustQueue.length === 0)
      return
    var next = trustQueue[0]
    var gen = ++trustRequestGeneration
    trustQueue = trustQueue.slice(1)
    identityCheck.activeGeneration = gen
    identityCheck.repo = next
    identityDeadline.restart()
    identityCheck.command = identityCommandOverride.length > 0 ? identityCommandOverride : Service.helperCommand(["identity"].concat(Model.repositoryArgs(next.path)))
    identityCheck.running = true
    if (!identityCheck.running && identityCheck.activeGeneration === gen)
      finishIdentityCheck(gen, -1, false)
  }

  function finishIdentityCheck(gen, exitCode, timedOut) {
    if (gen === 0 || gen !== identityCheck.activeGeneration)
      return
    identityDeadline.stop()
    var checked = identityCheck.repo
    var current = !timedOut && exitCode === 0 ? String(identityOutput.text || "").trim() : ""
    identityCheck.activeGeneration = 0
    identityCheck.repo = null
    if (!checked)
      return
    if (Service.markUnavailable(exitCode))
      root.settingsError = FoamyI18n.t(Service.operationError)
    else if (!timedOut && exitCode === 0 && current !== "" && current === checked.identity)
      root.saveTrustEntry(checked, true)
    else
      root.settingsError = FoamyI18n.t("Repository changed; refresh and try again.")
    if (!identityCheck.running)
      Qt.callLater(root.startNextIdentityCheck)
  }

  Timer {
    id: identityDeadline
    interval: Math.max(1, root.identityTimeoutMs)
    repeat: false
    onTriggered: {
      var gen = identityCheck.activeGeneration
      if (gen === 0)
        return
      if (identityCheck.running) {
        identityCheck.signal(9)
        identityCheck.running = false
      }
      root.finishIdentityCheck(gen, -1, true)
    }
  }

  Process {
    id: identityCheck
    property int activeGeneration: 0
    property var repo: null
    stdout: StdioCollector {
      id: identityOutput
      waitForEnd: true
    }
    onExited: function (exitCode) {
      root.finishIdentityCheck(identityCheck.activeGeneration, exitCode, false)
    }
    onRunningChanged: {
      if (running)
        return
      if (activeGeneration !== 0)
        root.finishIdentityCheck(activeGeneration, -1, false)
      Qt.callLater(root.startNextIdentityCheck)
    }
  }

  function saveTrustEntry(entry, trusted) {
    Service.localTrust.edit(entry, trusted, root, function (ok, message) {
      if (!ok && Service.localTrust.ready)
        root.settingsError = FoamyI18n.t(message)
    })
  }

  // Pull all's trust prompt. Pull all pulls only repositories with a saved
  // approval (path and identity; the helper enforces it), so when it would
  // meet others it first names them and asks: Trust and pull (their trust is
  // saved exactly as shown, then Pull all runs), Skip (Pull all runs and
  // leaves them out) or Back/Esc/closing (nothing runs; a save already under
  // way still ends, and the warning line says how: failed, or trust saved
  // without a pull). It also names the repositories that can't be trusted
  // (no identity), which Pull all leaves out either way.
  // The prompt is bound to what it shows: when the repositories Pull all
  // would pull change while it is open, it closes. An answer becomes a
  // pending Pull all bound to the same repositories (path and identity) and
  // folders; if they change before it starts, it doesn't start and says so.
  // Trust and pull waits until its own save succeeded, then until the
  // Service runs with that trust and has shown the status scanned with it.
  // Without the approvals in the Service after reflectTimeoutMs it doesn't
  // start (they would be left out) and says so; with them it stops waiting
  // for the scan. Every Pull all waits until the Service is idle.
  // One record from P to the start of Pull all, null when idle:
  //   { phase, entries, targets, folderGeneration, unapprovable, error, timedOut }
  // `entries` are the repositories the prompt asks about. `targets` and
  // `folderGeneration` identify the targets and folders when it opened. Phases:
  //   prompt     the prompt asks; `error` is its warning line
  //   saving     Trust and pull is saving the trust of `entries`
  //   cancelled  closed while saving: the save still ends, nothing pulls
  //   trusted    the trust is saved; Pull all waits to start without
  //              leaving any out, with the prompt shown as saving
  //   skipped    Skip: Pull all waits to start, leaving `entries` out
  // Pull all can't be asked for again until the record ends, so a save's
  // result always meets its own record.
  // Returning to the original folders still invalidates a previous gesture.
  property int folderGeneration: 0
  property var pullAllFlow: null
  readonly property string pullAllPhase: pullAllFlow === null ? "" : pullAllFlow.phase
  readonly property bool trustPromptShown: pullAllPhase === "prompt" || pullAllPhase === "saving" || pullAllPhase === "trusted"
  readonly property var trustPrompt: trustPromptShown ? pullAllFlow.entries : null
  readonly property var trustPromptUnapprovable: trustPromptShown ? pullAllFlow.unapprovable : []
  readonly property string trustPromptError: pullAllPhase === "prompt" ? pullAllFlow.error : ""
  readonly property bool trustPromptSaving: pullAllPhase === "saving" || pullAllPhase === "trusted"
  readonly property string pullAllChangedText: "The repositories changed, so Pull all didn't start. Try Pull all again."
  readonly property string trustSavedChangedText: "Trust saved, but the repositories changed, so Pull all didn't start. Try Pull all again."
  readonly property string trustSavedNoPullText: "Trust saved; Pull all didn't start. Try Pull all again."
  function movePullAllFlow(changes) {
    pullAllFlow = Object.assign({}, pullAllFlow, changes)
  }
  function endPullAllFlow() {
    trustPromptDeadline.stop()
    pullAllFlow = null
  }
  function requestPullAll() {
    if (Service.busy || !Service.active || Service.pullableRepos.length === 0 || pullAllFlow !== null)
      return
    var targets = Model.pullTargets(Service.pullableRepos)
    var entries = Service.untrustedPullable
    if (entries.length === 0) {
      Service.pullAll(targets, [])
      return
    }
    pullAllFlow = {
      phase: "prompt",
      entries: JSON.parse(JSON.stringify(entries)),
      targets: targets,
      folderGeneration: folderGeneration,
      unapprovable: JSON.parse(JSON.stringify(Service.unapprovablePullable)),
      error: "",
      timedOut: false
    }
  }
  // Back, Esc, closing the popup or opening Settings.
  function cancelTrustPrompt() {
    if (pullAllPhase === "prompt") {
      endPullAllFlow()
    } else if (pullAllPhase === "saving") {
      movePullAllFlow({
        phase: "cancelled"
      })
    } else if (pullAllPhase === "trusted") {
      // The trust is saved already; only the pull is cancelled.
      endPullAllFlow()
      Service.reportPullAllProblem(trustSavedNoPullText)
    }
  }
  function skipTrustPrompt() {
    if (pullAllPhase !== "prompt")
      return
    movePullAllFlow({
      phase: "skipped"
    })
    Qt.callLater(root.runPendingPullAll)
  }
  function acceptTrustPrompt() {
    if (pullAllPhase !== "prompt")
      return
    if (trustLocked || Service.localTrust.busy) {
      movePullAllFlow({
        error: FoamyI18n.t(Service.localTrust.error || "A trust change is in progress. Try again.")
      })
      return
    }
    var before = Service.trustedRepositories
    var list = before
    pullAllFlow.entries.forEach(function (entry) {
      list = Model.withTrust(list, entry, true)
    })
    movePullAllFlow({
      phase: "saving",
      error: ""
    })
    Service.localTrust.save(before, list, root, function (ok, message) {
      if (ok)
        root.trustSaved(Service.trustedRepositories)
      else
        root.trustSaveFailed(message)
    })
  }
  // The prompt still shows what it asked about.
  function trustPromptCurrent() {
    var flow = pullAllFlow
    return folderGeneration === flow.folderGeneration && Model.promptKey(Model.pullTargets(Service.pullableRepos)) === Model.promptKey(flow.targets) && Model.promptKey(Service.untrustedPullable) === Model.promptKey(flow.entries)
  }
  function trustSaveFailed(error) {
    var label = error || "Couldn't save the setting."
    if (pullAllPhase === "cancelled") {
      endPullAllFlow()
      Service.reportPullAllProblem(label)
      return
    }
    // While it saved, the prompt stayed open through changes: offer the
    // answer again only for what it still shows.
    if (!trustPromptCurrent()) {
      endPullAllFlow()
      Service.reportPullAllProblem(pullAllChangedText)
      return
    }
    movePullAllFlow({
      phase: "prompt",
      error: FoamyI18n.t(label)
    })
  }
  function trustSaved(value) {
    var kept = pullAllFlow.entries.every(function (entry) {
      return Model.isTrusted(value, entry)
    })
    // Cancelled while the save ran: the trust is saved, nothing pulls.
    if (pullAllPhase === "cancelled") {
      endPullAllFlow()
      if (kept)
        Service.reportPullAllProblem(trustSavedNoPullText)
      return
    }
    // A later save of the list replaced the prompt's without its entries.
    if (!kept) {
      endPullAllFlow()
      Service.reportPullAllProblem(pullAllChangedText)
      return
    }
    movePullAllFlow({
      phase: "trusted",
      timedOut: false
    })
    trustPromptDeadline.restart()
    Qt.callLater(root.runPendingPullAll)
  }
  function runPendingPullAll() {
    var flow = pullAllFlow
    var trusting = pullAllPhase === "trusted"
    if (!trusting && pullAllPhase !== "skipped")
      return
    // After Trust and pull, the warning says the answer was saved.
    var changedText = trusting ? trustSavedChangedText : pullAllChangedText
    if (folderGeneration !== flow.folderGeneration || Model.promptKey(Model.pullTargets(Service.pullableRepos)) !== Model.promptKey(flow.targets)) {
      endPullAllFlow()
      Service.reportPullAllProblem(changedText)
      return
    }
    var trusted = Service.trustedRepositories
    if (trusting) {
      // Without the approvals in the Service, the helper would leave out
      // exactly the repositories just trusted.
      if (!flow.entries.every(function (entry) {
        return Model.isTrusted(trusted, entry)
      })) {
        if (flow.timedOut) {
          endPullAllFlow()
          Service.reportPullAllProblem(trustSavedNoPullText)
        }
        return
      }
      // The status scanned with that trust: the watcher's restart leaves the
      // Service idle for a moment before its scan starts.
      if (!flow.timedOut && Service.statusTrust !== Service.trustArguments)
        return
    }
    if (Service.busy)
      return
    endPullAllFlow()
    if (Service.pullAll(flow.targets, trusting ? [] : flow.entries) === "changed")
      Service.reportPullAllProblem(changedText)
  }
  Timer {
    id: trustPromptDeadline
    interval: Math.max(1, prefs.reflectTimeoutMs)
    repeat: false
    onTriggered: {
      if (root.pullAllPhase !== "trusted")
        return
      root.movePullAllFlow({
        timedOut: true
      })
      root.runPendingPullAll()
    }
  }
  Connections {
    target: Service
    function onTrustArgumentsChanged() {
      Qt.callLater(root.runPendingPullAll)
    }
    function onBusyChanged() {
      Qt.callLater(root.runPendingPullAll)
    }
    function onStatusTrustChanged() {
      Qt.callLater(root.runPendingPullAll)
    }
    // Other folders: the open prompt's repositories may no longer be found.
    function onFolderArgumentsChanged() {
      root.folderGeneration++
      Qt.callLater(root.runPendingPullAll)
      if (root.pullAllPhase === "prompt") {
        root.cancelTrustPrompt()
        Service.reportPullAllProblem(root.pullAllChangedText)
      }
    }
    // A refresh or settings change while the prompt is open: what it asks
    // about, or what Pull all would pull, may no longer be what it shows.
    function onPullableReposChanged() {
      Qt.callLater(root.runPendingPullAll)
      if (root.pullAllPhase === "prompt" && Model.promptKey(Model.pullTargets(Service.pullableRepos)) !== Model.promptKey(root.pullAllFlow.targets))
        root.cancelTrustPrompt()
    }
    function onUntrustedPullableChanged() {
      if (root.pullAllPhase === "prompt" && Model.promptKey(Service.untrustedPullable) !== Model.promptKey(root.pullAllFlow.entries))
        root.cancelTrustPrompt()
    }
  }
  onEditingSettingsChanged: if (editingSettings)
    cancelTrustPrompt()

  function saveFolders(rows) {
    if (foldersLocked) {
      settingsError = FoamyI18n.t("The repository folders saved in shell.json aren't valid, so no folders are checked. Fix them in shell.json.")
      return
    }
    var parsed = Model.parseFolderRows(rows)
    if (parsed.error) {
      settingsError = FoamyI18n.t(parsed.error)
      return
    }
    settingsError = ""
    prefs.save("repositoryFolders", parsed.folders)
  }

  property bool folderPickActive: false
  property int folderPickerTimeoutMs: 1840000
  property var folderPickerCommandOverride: []

  // The folder chooser is the desktop's (xdg-desktop-portal, through the
  // helper's pick-folder), a separate window: release the popup while it is open.
  function browseFolder(index) {
    if (folderPickActive || folderPicker.running)
      return
    if (Service.helperUnavailable) {
      settingsError = FoamyI18n.t(Service.operationError)
      return
    }
    browsingRow = index
    returningFromBrowser = true
    folderPickActive = true
    root.close()
    folderPickerDeadline.restart()
    // The helper waits up to 30 minutes for the choice (the dialog waits on
    // the user) and then answers PORTAL_FAILED; timeout + Timer are backstops.
    folderPicker.command = folderPickerCommandOverride.length > 0 ? folderPickerCommandOverride : ["timeout", "--kill-after=5s", "1830s"].concat(Service.helperCommand(["pick-folder", FoamyI18n.t("Choose a repository folder"), FoamyI18n.t("Choose")]))
    folderPicker.running = true
    if (!folderPicker.running && folderPickActive)
      finishFolderPick(-1, "")
  }

  function finishFolderPick(exitCode, stdoutText) {
    if (!folderPickActive)
      return
    folderPickActive = false
    folderPickerDeadline.stop()
    var row = browsingRow
    var reply = Model.folderPickReply(exitCode, stdoutText)
    root.openSettings()
    if (Service.markUnavailable(exitCode))
      root.settingsError = FoamyI18n.t(Service.operationError)
    else if (reply.error === "NO_SESSION_BUS")
      root.settingsError = FoamyI18n.t("The folder browser needs a session bus, and there is none. Enter a path instead.")
    else if (reply.error === "PORTAL_UNAVAILABLE")
      root.settingsError = FoamyI18n.t("No folder browser is running (xdg-desktop-portal). Enter a path instead.")
    else if (reply.error)
      root.settingsError = FoamyI18n.t("Couldn't open the folder browser. Enter a path instead.")
    else if (reply.path && root.view)
      root.view.setFolderPath(row, reply.path)
    Qt.callLater(function () {
      root.returningFromBrowser = false
      root.browsingRow = -1
    })
  }

  Timer {
    id: folderPickerDeadline
    interval: Math.max(1, root.folderPickerTimeoutMs)
    repeat: false
    onTriggered: {
      if (!root.folderPickActive)
        return
      if (folderPicker.running) {
        folderPicker.signal(9)
        folderPicker.running = false
      }
      root.finishFolderPick(124, "")
    }
  }

  Process {
    id: folderPicker
    stdout: StdioCollector {
      id: folderPickerOutput
      waitForEnd: true
    }
    onExited: function (exitCode) {
      root.finishFolderPick(exitCode, folderPickerOutput.text)
    }
    onRunningChanged: {
      if (!running && root.folderPickActive)
        root.finishFolderPick(-1, "")
    }
  }

  Component.onDestruction: {
    identityDeadline.stop()
    folderPickerDeadline.stop()
    trustQueue = []
    identityCheck.activeGeneration = 0
    identityCheck.repo = null
    identityCheck.running = false
    folderPickActive = false
    folderPicker.running = false
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    fontSize: Style.font.body
    labelVisible: false
    hasVisualContent: true
    fixedWidth: button.vertical ? -1 : Math.max(Style.bar.iconSlot, statusRow.implicitWidth + Style.bar.iconSlot - Style.bar.iconCanvas)
    tooltipText: root.tooltipText
    onPressed: function (buttonCode) {
      if (buttonCode === Qt.MiddleButton) {
        if (!Service.busy)
          Service.fetch()
      } else
        root.toggle()
    }

    Row {
      id: statusRow
      anchors.centerIn: parent
      spacing: Style.space(1)

      OpticalGlyph {
        width: Style.bar.iconCanvas
        height: Style.bar.iconCanvas
        text: Service.syncing ? "\u{f021}" : "\u{f09b}"
        color: Service.syncing ? Commons.Color.accent : button.foreground
        fontFamily: button.fontFamily
        fontSize: button.fontSize
      }
      BarCount {
        shown: root.totals.aheadRepos > 0
        text: root.totals.aheadRepos + "↑"
        color: FoamyPalette.success
      }
      BarCount {
        shown: root.totals.behindRepos > 0
        text: root.totals.behindRepos + "↓"
        color: FoamyPalette.info
      }
      BarCount {
        shown: root.totals.dirtyRepos > 0
        text: root.totals.dirtyRepos + "*"
        color: FoamyPalette.warning
      }
      BarCount {
        shown: root.totals.failedRepos > 0
        text: root.totals.failedRepos + "!"
        color: FoamyPalette.error
      }
      BarCount {
        shown: root.totals.unavailableRepos > 0 || (Service.sync.stale && root.totals.failedRepos === 0 && Service.status.repoCount > 0)
        text: root.totals.unavailableRepos > 0 ? root.totals.unavailableRepos + "?" : "?"
        color: FoamyPalette.error
      }
    }
  }

  component BarCount: Text {
    property bool shown: false
    visible: shown && !button.vertical && !Service.syncing
    textFormat: Text.PlainText
    font.family: button.fontFamily
    font.pixelSize: button.fontSize
    renderType: Text.NativeRendering
  }

  FoamyPopup {
    id: popup
    anchorItem: button
    bar: root.bar
    owner: root
    open: root.opened
    body: Component {
      GithubView {
        service: Service
        trustedList: Service.trustedRepositories
        settings: prefs.effectiveSettings
        queue: prefs
        opened: root.opened
        editingSettings: root.editingSettings
        saving: prefs.busy
        settingsError: root.pageError
        retryable: root.retryLocalTrust || (root.settingsError === "" && prefs.canRetry)
        browsing: root.folderPickActive || folderPicker.running
        foldersLocked: root.foldersLocked
        trustLocked: root.trustLocked
        trustPrompt: root.trustPrompt
        trustPromptUnapprovable: root.trustPromptUnapprovable
        allRepositories: Service.repos
        untrustedPullable: Service.untrustedPullable
        trustPromptSaving: root.trustPromptSaving
        trustPromptError: root.trustPromptError
        onPullAllRequested: root.requestPullAll()
        onTrustPromptAnswered: function (answer) {
          if (answer === "trust")
            root.acceptTrustPrompt()
          else if (answer === "skip")
            root.skipTrustPrompt()
          else
            root.cancelTrustPrompt()
        }
        onCloseRequestedByView: root.close()
        onSettingsErrorReported: function (message) {
          root.settingsError = message
        }
        onSettingsRequested: root.openSettings()
        onSettingsClosed: root.closeSettings()
        onSaveRequested: function (key, value) {
          root.save(key, value)
        }
        onTrustRequested: function (repo, trusted) {
          root.setTrusted(repo, trusted)
        }
        onFoldersEdited: function (rows) {
          root.saveFolders(rows)
        }
        onBrowseRequested: function (index) {
          root.browseFolder(index)
        }
        onRetryRequested: {
          if (root.retryLocalTrust)
            Service.localTrust.reload()
          else
            prefs.retry()
        }
        onSwitchPanelRequested: function (direction) {
          root.switchPanel(direction)
        }
        onRepositoryRequested: function (repo) {
          root.close()
          Service.openRepository(repo)
        }
      }
    }
  }
}
