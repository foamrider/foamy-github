pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import qs.Commons
import qs.Ui
import "kit"
import "Model.js" as Model
import "Preferences.js" as Schema
import "kit/FoamyPrefs.js" as Prefs
import "kit/FoamyText.js" as FoamyText

// The popup body: header, repository list (one keyboard/pointer cursor) and
// the settings pages (the general page, and the trusted repositories' own
// page, opened from it). Data comes from `service` (the Service singleton, or
// a mock in preview/Preview.qml); the Panel owns saving and the folder browser.
PanelKeyCatcher {
  id: root

  property QtObject service: null
  property var settings: ({})
  // The Panel's FoamyPrefsQueue, which the interval dropdowns save through.
  property FoamyPrefsQueue queue: null
  property bool opened: true
  property bool editingSettings: false
  property bool saving: false
  property string settingsError: ""
  property bool retryable: false
  property bool browsing: false
  // The stored list is invalid (the Panel says why): its editor is locked.
  property bool foldersLocked: false
  property bool trustLocked: false
  // Pull all's trust prompt (the Panel's): the repositories it asks about
  // ([{ label, path, identity }]) or null, and its save state.
  property var trustPrompt: null
  // Pullable repositories without an identity, named apart in the prompt.
  property var trustPromptUnapprovable: []
  // Every found repository and those Pull all would ask about; the panel
  // passes them from Service.
  property var allRepositories: []
  property var untrustedPullable: []
  property bool trustPromptSaving: false
  property string trustPromptError: ""
  property double now: Date.now()

  signal closeRequestedByView
  signal settingsRequested
  signal settingsClosed
  signal saveRequested(string key, var value)
  signal foldersEdited(var rows)
  signal browseRequested(int index)
  signal retryRequested
  // Errors raised inside the view (clipboard paste) go to the Panel, which owns settingsError.
  signal settingsErrorReported(string message)
  signal switchPanelRequested(int direction)
  signal repositoryRequested(var repo)
  signal trustRequested(var repo, bool trusted)
  signal pullAllRequested
  // "trust", "skip" or "cancel"
  signal trustPromptAnswered(string answer)

  readonly property var repos: service ? service.affectedRepos : []
  readonly property var totals: service ? service.totals : Model.defaultStatus().totals
  readonly property var sync: service ? service.sync : Model.defaultStatus().sync
  readonly property bool busy: !!service && service.busy
  readonly property bool hasFailures: sync.failures.length > 0
  // What status colours on the hero band are measured on: an opaque bound
  // of its strongest tint, the wash's start under the full glow
  // (FoamyHeroBand paints the glow over the wash).
  readonly property color bandSurface: Qt.tint(FoamyPalette.bandFill, FoamyPalette.bandGlow)
  // Cursor stops: each row, then its "LFS" button when the repository uses
  // Git LFS and is untrusted, then (note open, trust available) its "Trust
  // this repository" button; then Settings (header) and Refresh (footer),
  // as in foamy-weather. Pull all sits before Settings, as in the header,
  // and only while something can be pulled (or a Pull all is running).
  readonly property var stops: {
    var rows = [], infos = [], trusts = [], count = 0
    for (var i = 0; i < repos.length; i++) {
      var lfs = !!repos[i] && repos[i].usesLfs === true && repos[i].trusted !== true && repos[i].complete !== false
      rows.push(count++)
      infos.push(lfs ? count++ : -1)
      trusts.push(lfs && repos[i].path === lfsNotePath && !!repos[i].identity ? count++ : -1)
    }
    return {
      rows: rows,
      infos: infos,
      trusts: trusts,
      count: count
    }
  }
  // The repository (path) whose Git LFS note is open under its row: one at a time.
  property string lfsNotePath: ""
  readonly property int pullableCount: service && service.pullableRepos ? service.pullableRepos.length : 0
  // Of those, the ones Pull all asks about first.
  readonly property int untrustedCount: untrustedPullable ? untrustedPullable.length : 0
  readonly property bool prompting: trustPrompt !== null && !editingSettings
  readonly property bool showPullAll: pullableCount > 0 || (!!service && service.pullingAll)
  readonly property int pullAllStop: showPullAll ? stops.count : -1
  readonly property int settingsStop: stops.count + (showPullAll ? 1 : 0)
  readonly property int watchSettingsStop: watchLimitWarning ? settingsStop + 1 : -1
  readonly property int refreshStop: settingsStop + (watchLimitWarning ? 2 : 1)
  property var trustedList: []
  readonly property var trustRepositories: Model.trustListRepos(allRepositories, trustedList)
  // Settings has two pages: the general one, and the trusted repositories'
  // (searchable). The second opens from the first and Back or Esc returns
  // there; Settings always opens on the general page.
  property bool managingTrust: false
  property bool advancedExpanded: false
  property int expandedFolder: -1
  readonly property var shownTrustRepositories: {
    var query = trustSearch.text.trim().toLowerCase()
    if (query === "")
      return trustRepositories
    return trustRepositories.filter(function (repo) {
      return String(repo.label).toLowerCase().indexOf(query) >= 0 || String(repo.path).toLowerCase().indexOf(query) >= 0
    })
  }
  // Include all discovered checkouts and saved approvals whose checkout is missing.
  readonly property var sharedLabels: {
    var seen = Object.create(null), shared = Object.create(null)
    var missing = trustRepositories.filter(repo => repo.missing === true)
    var repositories = (allRepositories || []).concat(missing)
    repositories.forEach(function (repo) {
      var label = String(repo.label)
      if (seen[label] !== undefined && seen[label] !== repo.path)
        shared[label] = true
      seen[label] = repo.path
    })
    return shared
  }
  readonly property int trustedCount: trustRepositories.filter(function (repo) {
    return Model.isTrusted(root.trustedList, repo)
  }).length
  readonly property int savedWatchLimit: Prefs.value(Schema.fields, settings, "watchLimit")
  readonly property var watchUsage: currentWatchUsage(service)
  readonly property bool watchLimitWarning: hasWatchLimitWarning(service)

  function currentWatchUsage(source) {
    const usage = source?.status?.watchUsage
    if (!liveMonitoring || !source?.monitoring || usage?.limit !== savedWatchLimit || !Number.isInteger(usage.used) || usage.used < 0 || usage.used > usage.limit)
      return null
    return usage
  }

  function hasWatchLimitWarning(source) {
    const detail = "Directory watch limit reached. Adjust the monitoring limits in Settings or select narrower repository folders."
    return !!source?.watchFailed && source.watchDetail === Model.WATCH_STOPPED + detail && source.lastError.endsWith(FoamyI18n.t(detail))
  }
  readonly property bool liveMonitoring: Prefs.value(Schema.fields, settings, "inotifyEnabled") === true
  readonly property bool skipLargeRepos: Prefs.value(Schema.fields, settings, "skipLargeRepos") === true
  readonly property bool timedRefreshOn: Number(Prefs.value(Schema.fields, settings, "refreshIntervalSec")) > 0
  // The repositories live monitoring leaves to the refresh interval (the
  // status lists their paths), by label; a path no found repository has
  // shows as it is. Not a failure: the settings page names them in a note.
  readonly property var timedRepositories: {
    var paths = timedPaths(service)
    if (!Array.isArray(paths))
      return []
    var labels = {}
    var found = allRepositories || []
    found.forEach(function (repo) {
      if (repo && !root.sharedLabels[repo.label])
        labels[String(repo.path)] = String(repo.label)
    })
    return paths.filter(function (path) {
      return typeof path === "string" && path !== ""
    }).map(function (path) {
      return labels[path] !== undefined ? labels[path] : path
    }).sort(function (a, b) {
      return a.toLowerCase() < b.toLowerCase() ? -1 : 1
    })
  }
  // `source` is the Service or a preview's mock, so it has no static type.
  function timedPaths(source) {
    return source?.monitoring ? source.status?.timedRepositories : null
  }
  // At most this many names in the note; the rest is a count.
  readonly property int timedNamesShown: 12
  readonly property string timedRepositoriesText: {
    var names = timedRepositories.slice(0, timedNamesShown)
    var rest = timedRepositories.length - names.length
    var lead = timedRefreshOn ? FoamyI18n.t("Not watched live; checked on the refresh interval:") : FoamyI18n.t("Checked when you refresh or after a remote fetch:")
    return [lead].concat(names, rest > 0 ? [FoamyI18n.tn("and %1 more", rest)] : []).join("\n")
  }
  readonly property string healthText: {
    if (!service)
      return ""
    if (service.syncing)
      return FoamyI18n.t("Fetching repositories…")
    if (service.lastError !== "")
      return FoamyI18n.t("Repository check needs attention")
    if (service.lastChecked === 0)
      return FoamyI18n.t("Checking repositories…")
    if (service.status.repoCount === 0)
      return FoamyI18n.t("No repositories found")
    if (service.status.affectedCount === 0 && !sync.stale && !hasFailures)
      return FoamyI18n.t("Everything is in sync")
    if (service.status.affectedCount === 0 && !hasFailures)
      return FoamyI18n.t("Working trees are clean")
    return FoamyI18n.tn("%1 repositories need attention", Math.max(service.status.affectedCount, repos.length))
  }
  readonly property string statusTitle: service && service.actionStatus !== "" ? service.actionStatus : healthText
  readonly property bool animateTitle: !!service && (service.syncing || service.repositoryActionRunning || (service.refreshing && service.lastChecked === 0))
  property int progressStep: 0
  // Animated dots only while shown and motion is allowed; otherwise a static ellipsis.
  readonly property string displayTitle: animateTitle && !FoamyMotion.reduceMotion ? statusTitle.replace(/(?:…|\.{1,3})$/, "") + [".", "..", "..."][progressStep] : statusTitle
  readonly property string lastSyncText: FoamyI18n.t("Last remote sync %1", [Model.relativeTime(sync.lastSuccess, now, FoamyI18n.t)])

  implicitWidth: FoamyStyle.popupWidth
  implicitHeight: editingSettings ? (managingTrust ? trustListPage.implicitHeight : settingsPage.implicitHeight) : prompting ? trustPage.implicitHeight : list.contentHeight
  blocked: editingSettings || prompting

  // Rows (+ LFS, trust), Pull all, Settings, a watch-limit shortcut, Refresh.
  FoamyCursor {
    id: cursor
    count: root.refreshStop + 1
  }

  onMoveRequested: function (dx, dy) {
    cursor.move(dy !== 0 ? dy : dx)
  }
  onActivateRequested: root.activate(cursor.index, true)
  onCloseRequested: root.closeRequestedByView()
  onTabRequested: function (direction) {
    root.switchPanelRequested(direction)
  }
  onTextKey: function (text, modifiers) {
    if (!cursor.plain(modifiers))
      return
    if (text === "s" || text === "S")
      root.settingsRequested()
    else if ((text === "r" || text === "R") && root.service && !root.busy)
      root.service.fetch()
    else if (text === "p" || text === "P")
      root.pullAll()
  }
  onOpenedChanged: if (!opened) {
    cursor.reset()
    lfsNotePath = ""
  }
  // The prompt starts with the keys on its question, not on a button: the
  // key or click that opened it (held, repeated or doubled) can't answer it.
  // As it hides, the keys come back to the list.
  onPromptingChanged: {
    if (prompting) {
      trustPage.resetScroll()
      Qt.callLater(function () {
        if (root.prompting)
          promptQuestion.forceActiveFocus()
      })
    } else if (opened && !editingSettings)
      root.forceActiveFocus()
  }
  // When Settings hides, FoamyPopup gives the keys back to this view.
  onEditingSettingsChanged: {
    managingTrust = false
    if (editingSettings) {
      advancedExpanded = false
      // The portal can reopen Settings. Keep its draft and index until the reply is applied.
      if (!browsing)
        loadFolders()
      settingsPage.resetScroll()
      Qt.callLater(settingsPage.focusBack)
    }
  }
  onManagingTrustChanged: {
    if (!editingSettings)
      return
    if (managingTrust) {
      trustSearch.clear()
      trustListPage.resetScroll()
      Qt.callLater(trustListPage.focusBack)
    } else
      Qt.callLater(function () {
        if (settingsPage.visible)
          manageTrustButton.forceActiveFocus()
      })
  }

  function openTrustPage() {
    if (editingSettings)
      managingTrust = true
  }
  function closeTrustPage() {
    managingTrust = false
  }

  Connections {
    target: root.queue
    function onFailed(key) {
      if (key === "repositoryFolders")
        root.loadFolders()
    }
  }

  Connections {
    target: cursor
    function onIndexChanged() {
      var row = root.rowForStop(cursor.index)
      if (row >= 0)
        list.positionViewAtIndex(row, ListView.Contain)
      else if (cursor.index === root.settingsStop || cursor.index === root.watchSettingsStop || cursor.index === root.pullAllStop)
        list.positionViewAtBeginning()
      else if (cursor.index === root.refreshStop)
        list.positionViewAtEnd()
    }
  }

  function rowForStop(index) {
    var row = stops.rows.indexOf(index)
    if (row < 0)
      row = stops.infos.indexOf(index)
    return row >= 0 ? row : stops.trusts.indexOf(index)
  }

  // Open or fold a repository's Git LFS note (the cursor stays where it is).
  function toggleLfsNote(repo) {
    if (!repo)
      return
    lfsNotePath = lfsNotePath === repo.path ? "" : String(repo.path)
  }

  // Preview/tests: open a row's Git LFS note with the pointer's cursor on
  // its LFS button.
  function clearCursor() {
    cursor.reset()
    lfsNotePath = ""
  }
  function showLfsInfo(row) {
    if (row < 0 || row >= stops.infos.length || stops.infos[row] < 0)
      return
    lfsNotePath = String(repos[row].path)
    cursor.hover(stops.infos[row])
  }
  // Preview/tests: the pointer's cursor on the footer's Refresh button.
  function showRefreshCursor() {
    cursor.hover(refreshStop)
  }
  // Preview: the note that names the repositories on timed refresh, open.
  function showTimedRepositories() {
    advancedExpanded = true
    if (timedNote.visible)
      timedNote.open()
  }
  // Preview: the trusted repositories' page, searched for `query`.
  function showTrustSearch(query) {
    openTrustPage()
    trustSearch.text = query
  }

  // byKeys: a key activated it (Enter), not the pointer.
  function activate(index, byKeys) {
    if (index < 0)
      return
    var info = stops.infos.indexOf(index)
    var trust = stops.trusts.indexOf(index)
    if (info >= 0)
      toggleLfsNote(repos[info])
    else if (trust >= 0) {
      root.trustRequested(repos[trust], true)
      lfsNotePath = ""
      // stay on that repository once its LFS button goes, with the look of
      // what acted: the keys' cursor after Enter, the pointer's after a click
      cursor.index = stops.rows[trust]
      cursor.byKeys = byKeys === true
    } else if (stops.rows.indexOf(index) >= 0)
      root.repositoryRequested(repos[stops.rows.indexOf(index)])
    else if (index === refreshStop) {
      if (!busy)
        service.fetch()
    } else if (index === settingsStop)
      root.settingsRequested()
    else if (index === watchSettingsStop && watchLimitWarning)
      openWatchSettings()
    else if (index === pullAllStop)
      pullAll()
  }

  function openWatchSettings() {
    settingsRequested()
    advancedExpanded = true
    Qt.callLater(function () {
      if (settingsPage.visible && root.advancedExpanded)
        advancedButton.forceActiveFocus()
    })
  }

  // The Panel asks first when Pull all would meet untrusted repositories.
  function pullAll() {
    if (service && !busy && pullableCount > 0 && !prompting)
      root.pullAllRequested()
  }

  Timer {
    interval: 400
    repeat: true
    running: root.opened && root.animateTitle && !FoamyMotion.reduceMotion
    onRunningChanged: if (!running)
      root.progressStep = 0
    onTriggered: root.progressStep = (root.progressStep + 1) % 3
  }

  // "Updated N minutes ago" ages only while the popup is shown.
  Timer {
    interval: 30000
    repeat: true
    running: root.opened
    triggeredOnStart: true
    onTriggered: root.now = Date.now()
  }

  // ---- folder rows (settings) ---------------------------------------------------
  ListModel {
    id: folderRows
  }

  function loadFolders() {
    var result = Model.parseFolderRows(Model.repositoryFolders(root.settings))
    expandedFolder = -1
    folderRows.clear()
    if (!result.error)
      result.folders.forEach(function (folder) {
        folderRows.append(folder)
      })
  }

  function folderList() {
    var rows = []
    for (var i = 0; i < folderRows.count; i++) {
      var row = folderRows.get(i)
      // Blank editor rows are placeholders, not configured directories.
      if (row.path.trim() !== "")
        rows.push({
          path: row.path,
          depth: row.depth
        })
    }
    return rows
  }

  function setFolderPath(index, path) {
    // A failed save can reload the rows while the portal is open. Its old
    // index must never replace a different folder in the restored list.
    if (index !== expandedFolder || index < 0 || index >= folderRows.count)
      return
    folderRows.setProperty(index, "path", path)
    root.foldersEdited(folderList())
    openFolder(index)
  }

  function openFolder(index) {
    if (index < 0 || index >= folderRows.count)
      return
    expandedFolder = index
    Qt.callLater(focusFolder)
  }

  function focusFolder() {
    const row = folderRepeater.itemAt(expandedFolder) as FolderEditor
    if (row && settingsPage.visible && !browsing)
      row.pathInput.forceActiveFocus()
  }

  // The portal closes the popup even when the user cancels. Restore the
  // same editor when the panel is open and the picker releases the controls.
  onBrowsingChanged: if (!browsing && editingSettings)
    Qt.callLater(focusFolder)

  function addFolder() {
    for (let i = 0; i < folderRows.count; ++i) {
      if (folderRows.get(i).path.trim() === "") {
        openFolder(i)
        return
      }
    }
    if (folderRows.count >= 32)
      return
    folderRows.append({
      path: "",
      depth: 2
    })
    openFolder(folderRows.count - 1)
  }

  function removeFolder(index) {
    expandedFolder = -1
    folderRows.remove(index)
    foldersEdited(folderList())
    const next = folderRepeater.itemAt(Math.min(index, folderRows.count - 1)) as FolderEditor
    if (next)
      next.summary.forceActiveFocus()
    else
      addFolderButton.forceActiveFocus()
  }

  function depthLabel(depth) {
    return depth === 0 ? FoamyI18n.t("Only this folder") : FoamyI18n.tn("%1 levels", depth)
  }

  // ---- repository list ------------------------------------------------------------
  ListView {
    id: list
    visible: !root.editingSettings && !root.prompting
    anchors.fill: parent
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    interactive: contentHeight > height
    // Rows are virtualised: only visible repositories are instantiated.
    model: root.editingSettings ? [] : root.repos
    cacheBuffer: 0
    // A wheel notch scrolls about three rows, however the mouse splits it.
    FoamyWheelScroll {
      id: wheel
      target: list
    }
    ScrollBar.vertical: ScrollBar {
      visible: list.interactive
      width: FoamyStyle.gapSmall
      padding: 0
      contentItem: Rectangle {
        implicitWidth: FoamyStyle.gapSmall
        radius: FoamyStyle.pillRadius(width)
        color: FoamyPalette.mutedText
      }
      background: Item {}
    }

    header: Column {
      width: list.width
      // The foamy hero band: title row on the tinted wash, the repository
      // summary (ahead / behind / changed / failed) in its hero slot.
      FoamyHeroBand {
        id: band
        width: parent.width
        iconName: "github"
        title: FoamyI18n.t("GitHub")
        meta: root.displayTitle
        settingsHasCursor: cursor.at(root.settingsStop)
        cursorByKeys: cursor.byKeys
        onSettingsClicked: root.settingsRequested()
        onSettingsHovered: function (hovered) {
          if (hovered)
            cursor.hover(root.settingsStop)
        }
        trailing: [
          FoamyAction {
            objectName: "pullAllAction"
            visible: root.showPullAll
            iconName: "arrow-down-to-line"
            tooltipText: (root.pullableCount > 0 ? FoamyI18n.tn("Pull %1 repositories", root.pullableCount) : FoamyI18n.t("Nothing to pull")) + (root.untrustedCount > 0 ? " · " + FoamyI18n.tn("%1 not trusted yet", root.untrustedCount) : "") + " · P"
            actionEnabled: !root.busy && root.pullableCount > 0
            hasCursor: cursor.at(root.pullAllStop)
            cursorByKeys: cursor.byKeys
            foreground: FoamyPalette.secondaryText
            onHoveredChanged: if (hovered)
              cursor.hover(root.pullAllStop)
            onClicked: root.pullAll()
          }
        ]
        // On the hero band: the counts are measured on root.bandSurface.
        Flow {
          Layout.fillWidth: true
          spacing: FoamyStyle.padding
          SummaryCount {
            value: root.totals.aheadRepos
            label: FoamyI18n.t("ahead")
            symbol: "↑"
            tint: FoamyPalette.onSurface(FoamyPalette.success, root.bandSurface)
          }
          SummaryCount {
            value: root.totals.behindRepos
            label: FoamyI18n.t("behind")
            symbol: "↓"
            tint: FoamyPalette.onSurface(FoamyPalette.info, root.bandSurface)
          }
          SummaryCount {
            value: root.totals.dirtyRepos
            label: FoamyI18n.t("changed")
            symbol: "•"
            tint: FoamyPalette.onSurface(FoamyPalette.warning, root.bandSurface)
          }
          SummaryCount {
            objectName: "githubFailedCount"
            visible: value > 0
            value: root.totals.failedRepos
            label: FoamyI18n.t("failed")
            symbol: "!"
            tint: FoamyPalette.onSurface(FoamyPalette.error, root.bandSurface)
          }
        }
      }
      Item {
        width: parent.width
        height: FoamyStyle.gapLarge
      }
      Text {
        id: statusWarning
        objectName: "githubStatusWarning"
        visible: !!root.service && (root.service.lastError !== "" || root.sync.stale)
        x: FoamyStyle.padding
        width: parent.width - FoamyStyle.padding * 2
        bottomPadding: FoamyStyle.gapLarge
        text: !root.service ? "" : root.service.lastError !== "" ? FoamyI18n.t(root.service.lastError) : root.lastSyncText + " · " + FoamyI18n.t("remote state may be stale")
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: root.service && root.service.lastError !== "" ? FoamyPalette.onSurface(FoamyPalette.error) : FoamyPalette.onSurface(FoamyPalette.warning)
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
        Accessible.role: root.service && root.service.lastError !== "" ? Accessible.AlertMessage : Accessible.StaticText
      }
      FoamyButton {
        objectName: "githubWatchSettings"
        visible: root.watchLimitWarning
        x: FoamyStyle.padding
        text: FoamyI18n.t("Open advanced settings")
        hasCursor: cursor.at(root.watchSettingsStop)
        cursorByKeys: cursor.byKeys
        onHoveredChanged: if (hovered)
          cursor.hover(root.watchSettingsStop)
        onClicked: root.openWatchSettings()
      }
    }

    delegate: Item {
      id: rowItem
      required property var modelData
      required property int index
      width: list.width
      height: surface.height + FoamyStyle.gapTiny
      RepositoryRow {
        id: surface
        x: FoamyStyle.gapLarge
        width: parent.width - FoamyStyle.gapLarge * 2
        repo: rowItem.modelData
        rowIndex: rowItem.index
      }
    }

    footer: Column {
      width: list.width
      topPadding: FoamyStyle.gap
      // the footer has its own, as in foamy-weather
      bottomPadding: 0
      spacing: FoamyStyle.gapLarge
      Text {
        objectName: "githubEmptyList"
        visible: root.repos.length === 0
        x: FoamyStyle.padding
        width: parent.width - FoamyStyle.padding * 2
        topPadding: FoamyStyle.gapLarge
        bottomPadding: FoamyStyle.gapLarge
        text: !root.service ? "" : root.service.status.ok === false ? FoamyI18n.t("Repository status is unavailable. Try Refresh again.") : root.service.lastChecked === 0 ? FoamyI18n.t("Checking local repositories…") : root.service.status.repoCount === 0 ? FoamyI18n.t("No repositories yet. Add a folder in Settings.") : FoamyI18n.t("All repositories are clean and match their upstream")
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.mutedText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
      }
      // "N repositories", when the status was last read (the last remote
      // sync on hover) and Refresh, which fetches remotes; it spins while a
      // fetch or local refresh runs.
      FoamyPanelFooter {
        objectName: "githubFooter"
        width: parent.width
        horizontalPadding: FoamyStyle.padding
        source: FoamyI18n.tn("%1 repositories", root.service ? root.service.status.repoCount : 0)
        status: root.service ? FoamyI18n.updatedAgo(root.service.lastChecked * 1000, root.now) : ""
        statusTooltip: root.lastSyncText
        refreshing: root.opened && !!root.service && (root.service.syncing || root.service.refreshing)
        refreshEnabled: !root.busy
        refreshTooltip: root.service && root.service.syncing ? FoamyI18n.t("Fetching repositories…") : FoamyI18n.t("Fetch remotes and refresh")
        refreshHasCursor: cursor.at(root.refreshStop)
        cursorByKeys: cursor.byKeys
        onRefreshHovered: function (hovered) {
          if (hovered)
            cursor.hover(root.refreshStop)
        }
        onRefreshClicked: root.activate(root.refreshStop)
      }
    }
  }

  // ---- settings -------------------------------------------------------------------
  FoamySettingsPage {
    id: settingsPage
    objectName: "githubSettingsPage"
    visible: root.editingSettings && !root.managingTrust
    width: parent.width
    height: parent.height
    saving: root.saving
    error: root.settingsError
    retryable: root.retryable
    onBack: root.settingsClosed()
    onRetry: root.retryRequested()

    FoamySettingsSection {
      width: parent.width
      title: FoamyI18n.t("Repository folders")

      Repeater {
        id: folderRepeater
        model: folderRows
        FolderEditor {
          width: parent.width
        }
      }
      FoamyButton {
        id: addFolderButton
        objectName: "githubAddFolder"
        iconName: "plus"
        text: FoamyI18n.t("Add folder")
        focusable: true
        tooltipText: folderRows.count >= 32 ? FoamyI18n.t("You can add up to 32 folders.") : ""
        actionEnabled: folderRows.count < 32 && !root.browsing && !root.foldersLocked
        onClicked: root.addFolder()
      }
    }

    Rectangle {
      width: parent.width
      height: FoamyStyle.borderWidth
      color: FoamyPalette.divider
    }
    Column {
      width: parent.width
      spacing: FoamyStyle.gap

      SettingsRow {
        id: advancedButton
        objectName: "githubAdvanced"
        width: parent.width
        title: FoamyI18n.t("Advanced")
        subtitle: FoamyI18n.t("Monitoring and update intervals")
        Accessible.expandable: true
        Accessible.expanded: root.advancedExpanded
        onClicked: {
          forceActiveFocus()
          root.advancedExpanded = !root.advancedExpanded
        }
      }
      Column {
        visible: root.advancedExpanded
        spacing: FoamyStyle.gap
        objectName: "githubMonitoringSection"
        width: parent.width
        FoamyToggle {
          width: parent.width
          label: FoamyI18n.t("Detect changes automatically")
          checked: root.liveMonitoring
          onClicked: root.saveRequested("inotifyEnabled", !checked)
        }
        // The watch settings mean something only with live monitoring on.
        FoamyDropdown {
          objectName: "githubWatchLimit"
          visible: root.liveMonitoring
          width: parent.width
          compact: true
          label: FoamyI18n.t("Watch at most")
          description: root.watchUsage ? "" : FoamyI18n.t("In total, across all repositories.")
          value: String(root.savedWatchLimit)
          queue: root.queue
          queueKey: "watchLimit"
          options: [8192, 16384].map(function (count) {
            return {
              value: String(count),
              label: FoamyI18n.tn("%1 directories", count, [FoamyI18n.number(count)])
            }
          })
          onChanged: function (value) {
            root.saveRequested("watchLimit", Number(value))
          }
        }
        Column {
          id: usageMeter
          objectName: "githubWatchUsage"
          readonly property string text: root.watchUsage ? FoamyI18n.t("%1 of %2 directory watches in use", [FoamyI18n.number(root.watchUsage.used), FoamyI18n.number(root.watchUsage.limit)]) : ""
          visible: root.watchUsage !== null
          width: parent.width
          spacing: FoamyStyle.gapSmall
          Text {
            width: parent.width
            text: usageMeter.text
            textFormat: Text.PlainText
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignLeft
            color: FoamyPalette.secondaryText
            font.family: FoamyStyle.fontFamily
            font.pixelSize: FoamyStyle.font.bodySmall
          }
          Rectangle {
            width: parent.width
            height: FoamyStyle.gapSmall
            radius: FoamyStyle.pillRadius(height)
            color: FoamyPalette.border
            Rectangle {
              anchors.left: parent.left
              width: root.watchUsage ? parent.width * root.watchUsage.used / root.watchUsage.limit : 0
              height: parent.height
              radius: parent.radius
              color: FoamyPalette.info
            }
          }
        }
        FoamyToggle {
          objectName: "githubSkipLargeRepos"
          visible: root.liveMonitoring
          width: parent.width
          label: FoamyI18n.t("Skip large repositories")
          description: root.timedRefreshOn ? FoamyI18n.t("Large repositories use timed refresh instead of live monitoring.") : FoamyI18n.t("Large repositories are checked when you refresh or after a remote fetch.")
          checked: root.skipLargeRepos
          onClicked: root.saveRequested("skipLargeRepos", !checked)
        }
        // The size that counts as large: shown (and applied) only while
        // large repositories are skipped.
        FoamyDropdown {
          objectName: "githubRepoWatchLimit"
          visible: root.liveMonitoring && root.skipLargeRepos
          width: parent.width
          compact: true
          label: FoamyI18n.t("Skip repositories above")
          description: FoamyI18n.t("Watched directories in one repository. A repository above this is skipped even when the total limit has room.")
          value: String(Prefs.value(Schema.fields, root.settings, "repoWatchLimit"))
          queue: root.queue
          queueKey: "repoWatchLimit"
          options: [1024, 2048, 4096, 8192].map(function (count) {
            return {
              value: String(count),
              label: FoamyI18n.tn("%1 directories", count, [FoamyI18n.number(count)])
            }
          })
          onChanged: function (value) {
            root.saveRequested("repoWatchLimit", Number(value))
          }
        }
        FoamyDropdown {
          width: parent.width
          compact: true
          label: root.liveMonitoring && !root.skipLargeRepos ? FoamyI18n.t("Fallback refresh every") : FoamyI18n.t("Refresh every")
          value: String(Prefs.value(Schema.fields, root.settings, "refreshIntervalSec"))
          // A pick the queue refuses gives way at once.
          queue: root.queue
          queueKey: "refreshIntervalSec"
          options: [
            {
              value: "0",
              label: FoamyI18n.t("Off")
            },
            {
              value: "10",
              label: FoamyI18n.tn("%1 seconds", 10)
            },
            {
              value: "30",
              label: FoamyI18n.tn("%1 seconds", 30)
            },
            {
              value: "60",
              label: FoamyI18n.tn("%1 minutes", 1)
            },
            {
              value: "300",
              label: FoamyI18n.tn("%1 minutes", 5)
            }
          ]
          onChanged: function (value) {
            root.saveRequested("refreshIntervalSec", Number(value))
          }
        }
        FoamyDropdown {
          width: parent.width
          compact: true
          label: FoamyI18n.t("Fetch remotes every")
          value: String(Prefs.value(Schema.fields, root.settings, "fetchIntervalSec"))
          queue: root.queue
          queueKey: "fetchIntervalSec"
          options: [
            {
              value: "300",
              label: FoamyI18n.tn("%1 minutes", 5)
            },
            {
              value: "900",
              label: FoamyI18n.tn("%1 minutes", 15)
            },
            {
              value: "1800",
              label: FoamyI18n.tn("%1 minutes", 30)
            },
            {
              value: "3600",
              label: FoamyI18n.tn("%1 hours", 1)
            }
          ]
          onChanged: function (value) {
            root.saveRequested("fetchIntervalSec", Number(value))
          }
        }
        // Live monitoring with some repositories left to the refresh interval
        // is a normal state, not a warning: a count, and their names in a note.
        FoamyInfoNote {
          id: timedNote
          objectName: "githubTimedRepositories"
          visible: root.liveMonitoring && root.skipLargeRepos && root.timedRepositories.length > 0
          width: parent.width
          title: root.timedRefreshOn ? FoamyI18n.tn("%1 repositories use timed refresh", root.timedRepositories.length) : FoamyI18n.tn("%1 repositories without live monitoring", root.timedRepositories.length)
          text: root.timedRepositoriesText
          onVisibleChanged: if (!visible)
            close()
        }
      }
    }

    Item {
      objectName: "githubTrustSection"
      width: parent.width
      implicitHeight: manageTrustButton.implicitHeight

      SettingsRow {
        id: manageTrustButton
        objectName: "githubManageTrust"
        width: parent.width
        title: FoamyI18n.t("Trusted repositories")
        detail: FoamyI18n.number(root.trustedCount)
        onClicked: root.openTrustPage()
      }
    }
  }

  component SettingsRow: Item {
    id: button
    required property string title
    property string subtitle: ""
    property string detail: ""
    property string leadingIcon: ""
    signal clicked
    implicitHeight: Math.max(FoamyStyle.rowHeight + FoamyStyle.gapSmall, labels.implicitHeight + FoamyStyle.gap * 2)
    activeFocusOnTab: enabled
    opacity: enabled ? 1 : FoamyStyle.disabledOpacity
    Keys.onReturnPressed: clicked()
    Keys.onEnterPressed: clicked()
    Keys.onSpacePressed: clicked()
    Accessible.role: Accessible.Button
    Accessible.onPressAction: if (enabled)
      clicked()
    Accessible.name: title
    Accessible.description: [subtitle, detail].filter(value => value !== "").join(" · ")

    FoamyCursorSurface {
      x: -FoamyStyle.gap
      width: parent.width + FoamyStyle.gap * 2
      height: parent.height
      hasCursor: button.activeFocus || rowHover.hovered
      byKeys: button.activeFocus
      onClicked: button.clicked()
      HoverHandler {
        id: rowHover
      }
    }
    RowLayout {
      anchors.fill: parent
      spacing: FoamyStyle.gap

      FoamyIcon {
        visible: button.leadingIcon !== ""
        Layout.preferredWidth: FoamyStyle.iconSize
        Layout.preferredHeight: FoamyStyle.iconSize
        name: button.leadingIcon
        color: FoamyPalette.secondaryText
      }
      Column {
        id: labels
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Text {
          width: parent.width
          text: button.title
          textFormat: Text.PlainText
          elide: Text.ElideMiddle
          horizontalAlignment: Text.AlignLeft
          color: FoamyPalette.text
          font.family: FoamyStyle.fontFamily
          font.pixelSize: FoamyStyle.font.subtitle
        }
        Text {
          visible: button.subtitle !== ""
          width: parent.width
          text: button.subtitle
          textFormat: Text.PlainText
          wrapMode: Text.WordWrap
          horizontalAlignment: Text.AlignLeft
          color: FoamyPalette.secondaryText
          font.family: FoamyStyle.fontFamily
          font.pixelSize: FoamyStyle.font.bodySmall
        }
      }
      Text {
        visible: button.detail !== ""
        text: button.detail
        textFormat: Text.PlainText
        color: FoamyPalette.secondaryText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
      }
      FoamyIcon {
        Layout.preferredWidth: FoamyStyle.iconSize
        Layout.preferredHeight: FoamyStyle.iconSize
        name: button.Accessible.expanded ? "chevron-down" : "chevron-right"
        color: FoamyPalette.secondaryText
      }
    }
  }

  component FolderEditor: Column {
    id: folderRow
    required property int index
    required property string path
    required property int depth
    readonly property alias pathInput: folderPath
    readonly property alias summary: folderSummary
    spacing: FoamyStyle.gapSmall
    enabled: !root.browsing && !root.foldersLocked

    SettingsRow {
      id: folderSummary
      objectName: "githubFolderSummary"
      width: parent.width
      leadingIcon: "folder"
      title: folderRow.path || FoamyI18n.t("Repository folder %1", [folderRow.index + 1])
      detail: root.depthLabel(folderRow.depth)
      Accessible.expandable: true
      Accessible.expanded: root.expandedFolder === folderRow.index
      onClicked: {
        if (root.expandedFolder === folderRow.index) {
          forceActiveFocus()
          root.expandedFolder = -1
        } else
          root.openFolder(folderRow.index)
      }
    }
    Column {
      visible: root.expandedFolder === folderRow.index
      width: parent.width
      spacing: FoamyStyle.gapSmall
      RowLayout {
        width: parent.width
        spacing: FoamyStyle.gap
        SafeTextField {
          id: folderPath
          property bool edited: false
          Layout.fillWidth: true
          Layout.minimumWidth: 0
          implicitHeight: FoamyStyle.controlHeight
          text: folderRow.path
          placeholderText: "~/Projects"
          translate: FoamyI18n.t
          Accessible.name: FoamyI18n.t("Repository folder %1", [folderRow.index + 1])
          onPasteErrorChanged: if (pasteError !== "")
            root.settingsErrorReported(FoamyI18n.t(pasteError))
          onTextEdited: {
            edited = true
            folderRows.setProperty(folderRow.index, "path", text)
          }
          // Assistive edits can change the editor value without emitting textEdited.
          onEditingFinished: if (edited || text !== folderRow.path) {
            edited = false
            folderRows.setProperty(folderRow.index, "path", text)
            root.foldersEdited(root.folderList())
          }
        }
        FoamyAction {
          iconName: "folder"
          focusable: true
          tooltipText: FoamyI18n.t("Browse for folder")
          foreground: FoamyPalette.secondaryText
          onClicked: root.browseRequested(folderRow.index)
        }
        FoamyAction {
          iconName: "trash"
          focusable: true
          destructive: true
          tooltipText: FoamyI18n.t("Remove folder")
          foreground: FoamyPalette.secondaryText
          onClicked: root.removeFolder(folderRow.index)
        }
      }
      FoamyDropdown {
        width: parent.width
        compact: true
        label: FoamyI18n.t("Scan depth")
        value: String(folderRow.depth)
        options: [0, 1, 2, 3, 4, 5].map(function (depth) {
          return {
            value: String(depth),
            label: root.depthLabel(depth)
          }
        })
        onChanged: function (value) {
          folderRows.setProperty(folderRow.index, "depth", Number(value))
          root.foldersEdited(root.folderList())
        }
      }
    }
  }

  // ---- trusted repositories ---------------------------------------------------------
  // Built like a settings page, with the general page's error line and
  // Retry (a trust change fails here): the Git LFS repositories (trust is
  // turned on here) and every other trusted repository found (trust is only
  // removed here; Pull all asks for it). Back or Esc returns to Settings.
  // The long explanation is the section's (i) note, not a tooltip.
  FoamySettingsPage {
    id: trustListPage
    objectName: "githubTrustListPage"
    visible: root.editingSettings && root.managingTrust
    width: parent.width
    height: parent.height
    title: FoamyI18n.t("Trusted repositories")
    saving: root.saving
    error: root.settingsError
    retryable: root.retryable
    onBack: root.closeTrustPage()
    onRetry: root.retryRequested()

    FoamySettingsSection {
      id: trustListSection
      width: parent.width
      title: FoamyI18n.t("How trust works")
      description: FoamyI18n.t("Trusted repositories run their own Git settings. Turn trust on here for Git LFS repositories; Pull all asks before it pulls any other.")
      info: FoamyI18n.t("Automatic checks and fetches run Git without a repository's own settings, filters and hooks, so nothing in a repository can run code just by being in these folders. For Git LFS that means files you edited may show as changed until Git refreshes. A trusted repository runs its own Git settings, including LFS, during automatic checks and fetches (in a sandbox that can only write to its Git folder), so its counts are exact, and Pull all pulls it as Git does in a terminal. Pull all asks before it pulls a repository that isn't trusted. Trust applies to the repository at that exact path; moving or renaming it removes the trust.")

      // Esc empties a search first; with none, it goes back like anywhere
      // else on the page.
      SafeTextField {
        id: trustSearch
        objectName: "githubTrustSearch"
        visible: root.trustRepositories.length > 0
        width: parent.width
        implicitHeight: FoamyStyle.controlHeight
        placeholderText: FoamyI18n.t("Search repositories")
        translate: FoamyI18n.t
        Accessible.name: FoamyI18n.t("Search repositories")
        onPasteErrorChanged: if (pasteError !== "")
          root.settingsErrorReported(FoamyI18n.t(pasteError))
        onKeyPressed: function (event) {
          if (event.key === Qt.Key_Escape && trustSearch.text !== "") {
            trustSearch.clear()
            event.accepted = true
          }
        }
      }
      Text {
        objectName: "githubTrustListEmpty"
        visible: root.shownTrustRepositories.length === 0
        width: parent.width
        text: root.trustRepositories.length === 0 ? FoamyI18n.t("No trusted or Git LFS repositories") : FoamyI18n.t("No repositories match")
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.mutedText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
      }
      // One line per repository. The path shows only where the label alone
      // doesn't say which one it is: a label two of them share, or a saved
      // approval whose checkout isn't found.
      Repeater {
        model: trustListPage.visible ? root.shownTrustRepositories : []
        FoamyToggle {
          required property var modelData
          readonly property string repositoryPath: String(modelData.path)
          objectName: "githubTrustRow"
          width: trustListSection.width
          label: String(modelData.label)
          description: modelData.missing === true ? FoamyI18n.t("%1 · not found", [repositoryPath]) : !modelData.identity ? FoamyI18n.t("Trust isn't available for this repository's filesystem.") : root.sharedLabels[label] === true ? repositoryPath : ""
          enabled: !!modelData.identity && !root.trustLocked
          checked: Model.isTrusted(root.trustedList, modelData)
          Accessible.description: description !== "" ? description : repositoryPath
          onClicked: root.trustRequested(modelData, !checked)
        }
      }
    }
  }

  // ---- Pull all's trust prompt ----------------------------------------------------------
  // Built like a settings page: Back (or Esc) cancels. The buttons sit at
  // its end, never under the header's Pull all action that opened it.
  FoamySettingsPage {
    id: trustPage
    objectName: "githubTrustPrompt"
    visible: root.prompting
    width: parent.width
    height: parent.height
    title: FoamyI18n.t("Pull all")
    saving: root.trustPromptSaving
    error: root.trustPromptError
    onBack: root.trustPromptAnswered("cancel")

    Column {
      width: parent.width
      spacing: FoamyStyle.gapLarge
      Text {
        id: promptQuestion
        objectName: "githubTrustPromptQuestion"
        width: parent.width
        text: FoamyI18n.tn("%1 repositories aren't trusted yet", root.trustPrompt ? root.trustPrompt.length : 0)
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.text
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.subtitle
        Accessible.role: Accessible.StaticText
        Accessible.name: text
      }
      PromptList {
        objectName: "githubTrustPromptList"
        entries: root.trustPrompt || []
      }
      Text {
        width: parent.width
        text: FoamyI18n.t("Trusting a repository lets its own Git settings run programs: hooks, filters, and credential and SSH commands. Pull all then pulls it as Git does in a terminal, and automatic checks and fetches use its settings too, in a sandbox that can only write to its Git folder. Trust stays with the repository at this path; you can remove it in Settings.")
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.secondaryText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
      }
      Text {
        objectName: "githubTrustPromptUnapprovable"
        visible: root.trustPromptUnapprovable.length > 0
        width: parent.width
        text: FoamyI18n.tn("%1 repositories can't be trusted, so Pull all won't pull them", root.trustPromptUnapprovable.length)
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.text
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.body
        Accessible.role: Accessible.StaticText
        Accessible.name: text
      }
      PromptList {
        objectName: "githubTrustPromptUnapprovableList"
        visible: root.trustPromptUnapprovable.length > 0
        entries: root.trustPromptUnapprovable
      }
      Text {
        visible: root.trustPromptUnapprovable.length > 0
        width: parent.width
        text: FoamyI18n.tn("Trust needs bubblewrap (bwrap) and a filesystem that records when a folder was created. Pull each of them from its row.", root.trustPromptUnapprovable.length)
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.secondaryText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
      }
      // While it waits for the save and the status check.
      Text {
        objectName: "githubTrustPromptSavingNote"
        visible: root.trustPromptSaving
        width: parent.width
        text: FoamyI18n.t("Closing now cancels Pull all, but the trust is still saved.")
        textFormat: Text.PlainText
        wrapMode: Text.WordWrap
        horizontalAlignment: Text.AlignLeft
        color: FoamyPalette.secondaryText
        font.family: FoamyStyle.fontFamily
        font.pixelSize: FoamyStyle.font.bodySmall
        Accessible.role: Accessible.StaticText
        Accessible.name: text
      }
      Row {
        anchors.right: parent.right
        spacing: FoamyStyle.gap
        FoamyButton {
          objectName: "githubTrustPromptSkip"
          text: FoamyI18n.t("Skip")
          focusable: true
          actionEnabled: !root.trustPromptSaving
          onClicked: root.trustPromptAnswered("skip")
        }
        FoamyButton {
          objectName: "githubTrustPromptTrust"
          text: FoamyI18n.t("Trust and pull")
          iconName: "check"
          kind: "primary"
          focusable: true
          busy: root.trustPromptSaving
          onClicked: root.trustPromptAnswered("trust")
        }
      }
    }
  }

  // ---- components ---------------------------------------------------------------------
  // The prompt's repositories: label, and the path under it.
  component PromptList: Column {
    id: promptList
    property var entries: []
    width: parent.width
    spacing: FoamyStyle.gap
    Repeater {
      model: promptList.entries
      Column {
        required property var modelData
        width: parent.width
        spacing: FoamyStyle.gapTiny
        Accessible.role: Accessible.ListItem
        Accessible.name: String(modelData.label)
        Accessible.description: String(modelData.path)
        Text {
          width: parent.width
          text: String(parent.modelData.label)
          textFormat: Text.PlainText
          wrapMode: Text.WrapAnywhere
          horizontalAlignment: Text.AlignLeft
          color: FoamyPalette.text
          font.family: FoamyStyle.fontFamily
          font.pixelSize: FoamyStyle.font.body
          font.weight: Font.DemiBold
        }
        Text {
          width: parent.width
          text: String(parent.modelData.path)
          textFormat: Text.PlainText
          wrapMode: Text.WrapAnywhere
          horizontalAlignment: Text.AlignLeft
          color: FoamyPalette.secondaryText
          font.family: FoamyStyle.fontFamily
          font.pixelSize: FoamyStyle.font.bodySmall
        }
      }
    }
  }
  component SummaryCount: Row {
    property int value: 0
    property string label: ""
    property string symbol: ""
    property color tint: FoamyPalette.text
    spacing: FoamyStyle.gapSmall
    Text {
      id: countValue
      objectName: "summaryCountValue"
      text: parent.symbol + " " + FoamyI18n.number(parent.value)
      textFormat: Text.PlainText
      color: parent.tint
      font.family: FoamyStyle.fontFamily
      font.pixelSize: FoamyStyle.font.heading
    }
    Text {
      text: parent.label
      textFormat: Text.PlainText
      color: FoamyPalette.secondaryText
      font.family: FoamyStyle.fontFamily
      font.pixelSize: FoamyStyle.font.bodySmall
      anchors.baseline: countValue.baseline
    }
  }

  component RepositoryRow: FoamyCursorSurface {
    id: repoRow
    property var repo: null
    property int rowIndex: 0
    readonly property bool unavailable: !!repo && repo.complete === false
    readonly property string meta: Model.repositoryMeta(repo, FoamyI18n.t, FoamyI18n.tn)
    readonly property string syncError: Model.syncErrorText(repo, FoamyI18n.t)
    readonly property alias errorTooltip: errorTip
    readonly property color stateColor: !repo ? FoamyPalette.success : repo.complete === false || repo.syncError ? FoamyPalette.error : repo.dirtyCount > 0 ? FoamyPalette.warning : repo.behind > 0 ? FoamyPalette.info : FoamyPalette.success
    // The row under the cursor (its strongest fill): status text and marks
    // are measured there, so they keep one colour at rest and under the
    // cursor.
    readonly property color statusSurface: Qt.tint(FoamyPalette.background, fill)

    height: content.implicitHeight + FoamyStyle.rowPadding * 2 + (lfsPanel.visible ? lfsPanel.implicitHeight + FoamyStyle.gap : 0)
    readonly property int rowStop: root.stops.rows[rowIndex] !== undefined ? root.stops.rows[rowIndex] : -1
    readonly property int infoStop: root.stops.infos[rowIndex] !== undefined ? root.stops.infos[rowIndex] : -1
    readonly property int trustStop: root.stops.trusts[rowIndex] !== undefined ? root.stops.trusts[rowIndex] : -1
    readonly property bool lfs: !!repo && repo.usesLfs === true
    readonly property bool trusted: !!repo && repo.trusted === true
    readonly property bool trustable: !!repo && !!repo.identity
    // The Git LFS note under the row: open while this is the view's note
    // (FoamyInfoNote keeps its own `expanded`, so follow it imperatively).
    readonly property bool noteWanted: lfs && !trusted && !unavailable && !!repo && root.lfsNotePath === repo.path
    onNoteWantedChanged: {
      lfsNote.expanded = noteWanted
      if (noteWanted)
        wheel.ensureVisible(lfsPanel)
    }
    Component.onCompleted: lfsNote.expanded = noteWanted
    hasCursor: cursor.at(rowStop)
    byKeys: cursor.byKeys
    onHovered: cursor.hover(rowStop)
    Accessible.role: Accessible.ListItem
    Accessible.name: repo ? String(repo.label) : ""
    Accessible.description: meta + (syncError ? " · " + syncError : "")

    RowLayout {
      id: content
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      anchors.topMargin: FoamyStyle.rowPadding
      anchors.leftMargin: FoamyStyle.rowPadding
      anchors.rightMargin: FoamyStyle.gapSmall
      spacing: FoamyStyle.rowPadding

      // The 2 px bar alone carries the state.
      Rectangle {
        objectName: "githubStateBar"
        Layout.preferredWidth: 2
        Layout.preferredHeight: FoamyStyle.controlHeight
        radius: FoamyStyle.pillRadius(width)
        color: FoamyPalette.onSurface(repoRow.stateColor, repoRow.statusSurface)
      }

      ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        spacing: FoamyStyle.gapTiny
        Text {
          Layout.fillWidth: true
          text: repoRow.repo ? String(repoRow.repo.label) : ""
          textFormat: Text.PlainText
          elide: Text.ElideRight
          horizontalAlignment: Text.AlignLeft
          color: FoamyPalette.text
          font.family: FoamyStyle.fontFamily
          font.pixelSize: FoamyStyle.font.title
        }
        // Status line, then the last fetch error inline in the error colour:
        // "main · 3 changed · No origin remote configured…" (full text on hover).
        // The error keeps at least 40% of the line, else it gets its own
        // line, so a long branch never hides it.
        Flow {
          id: statusLine
          Layout.fillWidth: true
          Layout.minimumWidth: 0
          spacing: 0
          readonly property bool hasError: repoRow.syncError !== "" && !repoRow.unavailable
          readonly property real badgeSpace: lfsBadge.visible ? lfsBadge.width + FoamyStyle.gapSmall : 0
          readonly property bool errorInline: hasError && metaText.implicitWidth + badgeSpace + Math.min(errorMetrics.advanceWidth, width * 0.4) <= width
          TextMetrics {
            id: errorMetrics
            font: errorText.font
            text: " · " + repoRow.syncError
          }
          Text {
            id: metaText
            width: statusLine.errorInline ? implicitWidth : repoRow.unavailable ? statusLine.width : Math.min(implicitWidth, statusLine.width - statusLine.badgeSpace)
            height: Math.max(implicitHeight, lfsBadge.visible ? lfsBadge.height : 0)
            verticalAlignment: Text.AlignVCenter
            text: repoRow.meta
            textFormat: Text.PlainText
            wrapMode: repoRow.unavailable ? Text.WordWrap : Text.NoWrap
            elide: repoRow.unavailable ? Text.ElideNone : Text.ElideRight
            horizontalAlignment: Text.AlignLeft
            color: FoamyPalette.secondaryText
            font.family: FoamyStyle.fontFamily
            font.pixelSize: FoamyStyle.font.bodySmall
          }
          // Git LFS: an "LFS" button that opens a note (with Trust) under the
          // row, or an "LFS" chip once trusted.
          Item {
            id: lfsBadge
            visible: repoRow.lfs && !repoRow.unavailable
            width: (repoRow.trusted ? chip.width : lfsButton.width) + FoamyStyle.gapSmall
            height: repoRow.trusted ? chip.height : lfsButton.height
            Rectangle {
              id: chip
              objectName: "githubLfsChip"
              visible: repoRow.trusted
              anchors.left: parent.left
              anchors.leftMargin: FoamyStyle.gapSmall
              width: chipText.implicitWidth + FoamyStyle.gap * 2
              height: chipText.implicitHeight + FoamyStyle.gapTiny * 2
              radius: FoamyStyle.pillRadius(height)
              color: Qt.alpha(FoamyPalette.success, 0.16)
              Accessible.role: Accessible.StaticText
              Accessible.name: FoamyI18n.t("Git LFS, trusted")
              Text {
                id: chipText
                objectName: "githubLfsChipText"
                anchors.centerIn: parent
                text: FoamyI18n.t("LFS")
                textFormat: Text.PlainText
                // On the chip's tint, over the row under the cursor.
                color: FoamyPalette.onSurface(FoamyPalette.success, Qt.tint(repoRow.statusSurface, chip.color))
                font.family: FoamyStyle.fontFamily
                font.pixelSize: FoamyStyle.font.caption
                font.weight: Font.DemiBold
              }
            }
            FoamyAction {
              id: lfsButton
              objectName: "githubLfsButton"
              visible: !repoRow.trusted
              anchors.left: parent.left
              anchors.leftMargin: FoamyStyle.gapSmall
              implicitHeight: FoamyStyle.iconSize + FoamyStyle.gapSmall * 2
              iconName: "info"
              iconSize: FoamyStyle.iconSize - 2
              label: FoamyI18n.t("LFS")
              foreground: repoRow.noteWanted ? FoamyPalette.text : FoamyPalette.secondaryText
              color: active && (repoRow.noteWanted || hasCursor || hovered) ? FoamyPalette.hoverFill : "transparent"
              hasCursor: cursor.at(repoRow.infoStop)
              cursorByKeys: cursor.byKeys
              Accessible.name: FoamyI18n.t("This repository uses Git LFS")
              Accessible.checkable: true
              Accessible.checked: repoRow.noteWanted
              onHoveredChanged: if (hovered)
                cursor.hover(repoRow.infoStop)
              onClicked: {
                cursor.hover(repoRow.infoStop)
                root.toggleLfsNote(repoRow.repo)
              }
            }
          }
          Text {
            id: errorText
            objectName: "githubRowError"
            visible: statusLine.hasError
            width: statusLine.errorInline ? Math.max(0, statusLine.width - metaText.width - statusLine.badgeSpace) : statusLine.width
            text: (statusLine.errorInline ? " · " : "") + repoRow.syncError
            textFormat: Text.PlainText
            elide: Text.ElideRight
            maximumLineCount: 1
            horizontalAlignment: Text.AlignLeft
            color: FoamyPalette.onSurface(FoamyPalette.error, repoRow.statusSurface)
            font.family: FoamyStyle.fontFamily
            font.pixelSize: FoamyStyle.font.bodySmall
            Accessible.role: Accessible.AlertMessage
            Accessible.name: repoRow.syncError
            HoverHandler {
              id: errorHover
            }
            PanelToolTip {
              id: errorTip
              objectName: "githubRowErrorTip"
              visible: errorHover.hovered && errorText.truncated
              width: Math.min(implicitWidth, Style.space(320))
              text: FoamyText.cap(repoRow.syncError, 3, 200)
              fontFamily: FoamyStyle.fontFamily
              Binding {
                target: errorTip.contentItem
                property: "wrapMode"
                value: Text.Wrap
                when: errorTip.contentItem !== null
              }
            }
          }
        }
      }

      Row {
        spacing: FoamyStyle.gapTiny
        Layout.alignment: Qt.AlignVCenter
        FoamyAction {
          iconName: "arrow-up"
          tooltipText: FoamyI18n.t("Push %1", [repoRow.repo ? String(repoRow.repo.label) : ""])
          enabled: !root.busy && !!repoRow.repo && repoRow.repo.complete === true && repoRow.repo.ahead > 0
          foreground: FoamyPalette.secondaryText
          onClicked: root.service.pushRepository(repoRow.repo)
        }
        FoamyAction {
          iconName: "arrow-down"
          tooltipText: FoamyI18n.t("Pull %1", [repoRow.repo ? String(repoRow.repo.label) : ""])
          enabled: !root.busy && Model.canPull(repoRow.repo)
          foreground: FoamyPalette.secondaryText
          onClicked: root.service.pullRepository(repoRow.repo)
        }
        FoamyAction {
          iconName: "eye"
          tooltipText: FoamyI18n.t("Open in lazygit")
          enabled: !!repoRow.repo
          foreground: FoamyPalette.secondaryText
          onClicked: root.repositoryRequested(repoRow.repo)
        }
      }
    }

    // The Git LFS note, under the status line and in line with it: what the
    // automatic checks skip, and Trust (when this filesystem allows it).
    Column {
      id: lfsPanel
      visible: repoRow.noteWanted
      anchors.top: content.bottom
      anchors.topMargin: FoamyStyle.gap
      anchors.left: parent.left
      anchors.right: parent.right
      // past the state bar
      anchors.leftMargin: FoamyStyle.rowPadding * 2 + 2
      anchors.rightMargin: FoamyStyle.rowPadding
      spacing: FoamyStyle.gap
      FoamyInfoNote {
        id: lfsNote
        width: parent.width
        showHeader: false
        focusable: false
        text: FoamyI18n.t("Automatic checks don't run a repository's own filters, so LFS files you edited may show as changed until Git refreshes.") + (repoRow.trustable ? "" : "\n" + FoamyI18n.t("Trust isn't available for this repository's filesystem."))
      }
      FoamyButton {
        objectName: "githubTrustButton"
        visible: repoRow.trustable
        text: FoamyI18n.t("Trust this repository")
        iconName: "check"
        hasCursor: cursor.at(repoRow.trustStop)
        cursorByKeys: cursor.byKeys
        onHoveredChanged: if (hovered)
          cursor.hover(repoRow.trustStop)
        onClicked: root.activate(repoRow.trustStop, false)
      }
    }
  }
}
