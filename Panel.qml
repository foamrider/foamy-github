pragma ComponentBehavior: Bound
import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "kit"
import "Model.js" as Model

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

  onOpenedChanged: if (opened && !returningFromBrowser)
    Service.popupOpened()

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
    onSaved: function (key) {
      if (key === "trustedRepositories" && root.legacyMigrating) {
        root.legacyMigrating = false
        root.legacyMigrated = true
        prefs.save("trustRepositoryConfig", false)
      }
    }
    onFailed: function (key) {
      if (key === "trustedRepositories" && root.legacyMigrating)
        root.legacyMigrating = false
    }
  }
  // A list hand-edited into an invalid shape reads as empty, and FoamyPrefs
  // refuses to replace it (that would drop every entry): say so, and keep its
  // editor locked until shell.json is fixed.
  readonly property bool foldersLocked: prefs.storedProblem("repositoryFolders") !== ""
  readonly property bool trustLocked: prefs.storedProblem("trustedRepositories") !== ""
  readonly property string storedError: foldersLocked ? "The repository folders saved in shell.json aren't valid, so no folders are checked. Fix them in shell.json." : trustLocked ? "The trusted repositories saved in shell.json aren't valid, so no repository is trusted. Fix the list in shell.json." : ""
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
    if (trustLocked) {
      settingsError = FoamyI18n.t("The trusted repositories saved in shell.json aren't valid, so no repository is trusted. Fix the list in shell.json.")
      return
    }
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
      prefs.save("trustedRepositories", Model.withTrust(Model.trustBase(prefs.effectiveSettings, prefs.waiting), entry, false))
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
    identityCheck.command = identityCommandOverride.length > 0 ? identityCommandOverride : Service.helperCommand(["identity", next.path])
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
      prefs.save("trustedRepositories", Model.withTrust(Model.trustBase(prefs.effectiveSettings, prefs.waiting), checked, true))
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

  // One-time migration of the old global "Trust repository config" switch:
  // after the first complete scan, the Git LFS repositories found then become
  // trusted (the only place trust still shows), and the switch is cleared.
  property bool legacyMigrated: false
  property bool legacyMigrating: false
  function migrateLegacyTrust() {
    if (legacyMigrated || legacyMigrating || !member.isLeader || !Service.legacyTrustAll)
      return
    // Clearing the switch without the list saved would drop that trust.
    if (trustLocked)
      return
    if (Service.lastChecked <= 0 || Service.status.ok === false || Service.refreshing)
      return
    var trusted = Model.trustedRepositories(prefs.effectiveSettings)
    Service.repos.forEach(function (repo) {
      if (repo && repo.usesLfs === true && repo.identity)
        trusted = Model.withTrust(trusted, repo, true)
    })
    legacyMigrating = true
    if (!prefs.save("trustedRepositories", trusted))
      legacyMigrating = false
  }
  Connections {
    target: Service
    // The watcher delivers status while `refreshing` is still true, so also
    // retry when a refresh finishes (live monitoring and timed polling alike).
    function onLastCheckedChanged() {
      Qt.callLater(root.migrateLegacyTrust)
    }
    function onRefreshingChanged() {
      if (!Service.refreshing)
        Qt.callLater(root.migrateLegacyTrust)
    }
  }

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
        settings: prefs.effectiveSettings
        queue: prefs
        opened: root.opened
        editingSettings: root.editingSettings
        saving: prefs.busy
        settingsError: root.pageError
        retryable: root.settingsError === "" && prefs.canRetry
        browsing: root.folderPickActive || folderPicker.running
        foldersLocked: root.foldersLocked
        trustLocked: root.trustLocked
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
        onRetryRequested: prefs.retry()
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
