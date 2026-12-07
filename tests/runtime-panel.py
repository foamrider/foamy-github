#!/usr/bin/env python3
"""Load the real Panel.qml three times (one bar per monitor) in an isolated
offscreen Quickshell against a host shell, through foamy-kit's harness.

  python3 tests/runtime-panel.py

Checks: it loads without errors; one Service and one leader for three
instances; the popup body builds on open with the GithubView; the keys move
the cursor from Settings to the footer's Refresh (no Pull all with nothing
to pull) and open Settings; each paste failure the kit lists in
kit/i18n-texts.json reaches the Panel in the panel's language (Norwegian,
switched live); a folder edit reaches the bar and trust edits reach local state;
Settings → Monitoring shows the watch settings only with live monitoring and
the size threshold only while large repositories are skipped, saves both
through the Panel, and names the repositories the status leaves to timed
refresh without an alert while the watcher is active; the trusted
repositories are on their own page, opened from Settings: a search narrows
them, Esc empties the search, then returns to Settings with the keys on the
button that opened the page;
the popup closed on Settings and opened again closes on Esc (a real key
press); the folder chooser (the helper's pick-folder on the run's private
bus, where no portal runs) releases the popup and comes back to Settings
with its error. Temp HOME, no folders, no network.
Requires ~/GitHub/Personal/foamy-kit (or FOAMY_KIT).

Runs on Omarchy 4.5: the installed /usr/share/omarchy/shell, or the tree in
FOAMY_HOST_45."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

KIT = Path(os.environ.get("FOAMY_KIT", Path.home() / "GitHub/Personal/foamy-kit"))
sys.path.insert(0, str(KIT / "preview"))
import harness  # noqa: E402


PLUGIN = Path(__file__).resolve().parents[1]
SHELL = r"""
import QtQuick
import QtTest
import Quickshell
import Quickshell.Io
import "harness"
import "plugin/kit" as Kit
import "plugin" as Plugin

ShellRoot {
  id: shell
  property var panels: []
  property int barSavesBeforeTrust: 0
  property string folderBefore: ""
  readonly property var service: Plugin.Service
  readonly property var migrated: @MIGRATED@
  readonly property var grant: @GRANT@
  function matches(entries, expected) {
    return entries.length === expected.length && expected.every(function(e) {
      return entries.some(function(actual) { return actual.path === e.path && actual.identity === e.identity })
    })
  }
  property int checks: 0
  function check(ok, what) { checks++; if (!ok) console.log("FOAMY FAIL " + what) }
  function collect(item, test, out) {
    out = out || []
    if (!item) return out
    if (test(item)) out.push(item)
    var kids = item.children || []
    for (var i = 0; i < kids.length; i++) collect(kids[i], test, out)
    return out
  }
  // Whether the item that has the keys in panel's popup window is `ancestor`
  // or inside it.
  function keysIn(panel, ancestor) {
    var body = panel.popup.bodyItem
    var window = body ? body.Window.window : null
    for (var at = window ? window.activeFocusItem : null; at; at = at.parent)
      if (at === ancestor) return true
    return false
  }
  function settingsPage(view) { return collect(view, function(item) { return item.backTarget !== undefined })[0] }
  function named(view, name) { return collect(view, function(item) { return item.objectName === name })[0] }
  // The trusted repositories' rows that show (none while their page is hidden).
  function trustRows(view) {
    var page = named(view, "githubTrustListPage")
    return page.visible ? collect(page, function(item) { return item.objectName === "githubTrustRow" && item.visible }) : []
  }
  function lastSaved(panel) { return panel.bar.saved[panel.bar.saved.length - 1].settings }

  FloatingWindow {
    implicitWidth: 1920; implicitHeight: 1080
    // The screen the popups draw into, so an open popup has this window's keys.
    ScreenSim {}
    Item { id: host; width: 1920; height: 1080 }
    Item { TestEvent { id: ev } }
  }
  Component { id: barComponent; MockBar { barSize: 34 } }
  FileView { id: language; path: Quickshell.env("OMARCHY_LANGUAGE_FILE") }
  // The kit's paste errors (English) and their Norwegian catalog entries.
  readonly property var pasteErrors: @PASTE_ERRORS@

  Component.onCompleted: {
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    if (component.status !== Component.Ready) { console.log("FOAMY FAIL load " + component.errorString()); Qt.quit(); return }
    for (var i = 0; i < 3; i++) {
      var bar = barComponent.createObject(shell, { moduleName: "foamy.github" })
      panels.push(component.createObject(host, { bar: bar, x: 1500, y: 0, width: 40, height: 34,
        settings: { repositoryFolders: [], inotifyEnabled: @INOTIFY@, refreshIntervalSec: 30, fetchIntervalSec: 900,
                    trustRepositoryConfig: true,
                    trustedRepositories: i === 0
                      ? [{path: "~/a", identity: migrated[0].identity}, migrated[1], {path: "~/" + migrated[1].path.split("/").pop(), identity: migrated[1].identity},
                         {path: migrated[0].path, identity: grant.identity}, {path: grant.path, identity: "9:9:9|9:9:9"}]
                      : [grant] } }))
    }
    step.next()
  }

  // Each step runs once the state the previous one started has arrived (a
  // condition, not a fixed delay); a step that never becomes ready fails.
  FoamyWait { id: wait }
  readonly property var ready: [
    function() { return Kit.FoamyShared.memberCount("github") === 3 && Plugin.Service.active
      && Plugin.Service.settings.fetchIntervalSec === 900 && service.localTrust.ready },
    function() { return panels[1].popup.bodyItem !== null && service.lastChecked > 0 && !service.busy },
    function() { return panels[1].editingSettings && !panels[1].prefs.busy },
    function() { return Kit.FoamyI18n.language === "no" },
    function() { return Kit.FoamyI18n.language === "en" },
    function() { return !service.localTrust.busy && service.trustedRepositories.length === 0 },
    // Both identity checks ended; the destroyed leader left.
    function() {
      return matches(service.trustedRepositories, [grant]) && !service.localTrust.busy
        && panels[2].settingsError !== "" && Kit.FoamyShared.memberCount("github") === 2
    },
    // Settings shows again, and its page has the keys (the view focuses Back).
    function() {
      var view = panels[1].popup.bodyItem
      return panels[1].editingSettings && view !== null && shell.keysIn(panels[1], shell.settingsPage(view))
    },
    // The trusted repositories' page shows, with the keys on it (on Back).
    function() {
      var view = panels[1].popup.bodyItem
      return view.managingTrust && shell.keysIn(panels[1], shell.named(view, "githubTrustListPage"))
    },
    // Back on Settings, with the keys on the button that opened the page.
    function() {
      var view = panels[1].popup.bodyItem
      return panels[1].editingSettings && !view.managingTrust && shell.keysIn(panels[1], shell.named(view, "githubManageTrust"))
    },
    // Opened again after it closed on Settings: the host gave the body the keys.
    function() { return panels[1].popup.open && shell.keysIn(panels[1], panels[1].popup.bodyItem) },
    // Back from the folder chooser, with its answer.
    function() { return panels[1].opened && !panels[1].returningFromBrowser && panels[1].settingsError !== "" },
    function() { return service.repos.length === 1 && service.repos[0].path === migrated[0].path },
    function() { return !Plugin.Service.active }
  ]
  QtObject {
    id: step
    property int n: 0
    function next() { wait.waitFor(shell.ready[n], 20000, run, "step " + n + " ready") }
    function run() {
      if (n === 0) {
        check(Kit.FoamyShared.memberCount("github") === 3, "three members")
        check(Plugin.Service.active, "service active")
        check(Plugin.Service.settings.fetchIntervalSec === 900, "leader fed settings")
        // The service reads every setting through the schema: a hand-edited
        // value out of range or of the wrong type is the default (no clamp),
        // and 0 keeps timed refresh off.
        var fed = JSON.parse(JSON.stringify(Plugin.Service.settings))
        check(Plugin.Service.refreshIntervalSec === 30 && matches(service.trustedRepositories, migrated),
          "only matching identities from the leader migrate: " + JSON.stringify(service.trustedRepositories))
        Plugin.Service.settings = { inotifyEnabled: @INOTIFY@, refreshIntervalSec: 5000, fetchIntervalSec: 60,
          repositoryFolders: [{ path: "relative", depth: 2 }], trustRepositoryConfig: true, trustedRepositories: "x" }
        check(Plugin.Service.refreshIntervalSec === 30 && Plugin.Service.fetchIntervalSec === 900, "out-of-range intervals read as the default")
        check(Plugin.Service.folderArguments === "[]" && matches(service.trustedRepositories, migrated),
          "invalid folders read as empty and shared trust edits leave local approvals alone")
        Plugin.Service.settings = Object.assign({}, fed, { refreshIntervalSec: 5 })
        check(Plugin.Service.refreshIntervalSec === 5, "an in-range interval runs as saved")
        Plugin.Service.settings = Object.assign({}, fed, { refreshIntervalSec: 0 })
        check(Plugin.Service.refreshIntervalSec === 0, "0 keeps timed refresh off")
        Plugin.Service.settings = fed
        panels[1].open()
      } else if (n === 1) {
        var view = panels[1].popup.bodyItem
        check(view !== null && view.service === Plugin.Service, "body built on open")
        check(panels[0].popup.bodyItem === null, "other monitors stay lazy")
        var footer = collect(view, function(item) { return item.objectName === "githubFooter" })[0]
        check(footer !== undefined && footer.source === "0 repositories", "footer leads with the repository count")
        var band = collect(view, function(item) { return item.trailing !== undefined && item.settingsHasCursor !== undefined })[0]
        var pullAll = collect(view, function(item) { return item.objectName === "pullAllAction" })[0]
        // The keys the host sends: with no rows and nothing to pull, Down
        // goes to Settings in the header, then to Refresh in the footer.
        var pullAllHadCursor = false
        view.moveRequested(0, 1)
        pullAllHadCursor = pullAllHadCursor || pullAll.hasCursor
        check(band.settingsHasCursor && !footer.refreshHasCursor, "Down: Settings is the first stop")
        view.moveRequested(0, 1)
        pullAllHadCursor = pullAllHadCursor || pullAll.hasCursor
        check(footer.refreshHasCursor && !band.settingsHasCursor, "Down: the footer's Refresh follows Settings")
        view.moveRequested(0, 1)
        check(footer.refreshHasCursor, "Refresh is the last stop")
        check(!pullAll.actionEnabled && !pullAllHadCursor, "Pull all is off and no stop with nothing to pull")
        // Enter on Refresh asks for a fetch; the harness has no network, so none runs.
        view.activateRequested(Qt.NoModifier)
        check(view.statusTitle === "Waiting for network…" && !Plugin.Service.syncing,
          "Enter on Refresh waits for the network: " + view.statusTitle)
        // Up and Enter on Settings open it (step 2 waits for that).
        view.moveRequested(0, -1)
        check(band.settingsHasCursor, "Up: back on Settings")
        view.activateRequested(Qt.NoModifier)
      } else if (n === 2) {
        check(panels[1].editingSettings, "settings open")
        named(panels[1].popup.bodyItem, "githubAddFolder").clicked()
        // Step 3 checks the new editor in Norwegian.
        language.setText("no\n")
      } else if (n === 3) {
        var view1 = panels[1].popup.bodyItem
        // A paste error of the folder field reaches the Panel, which owns
        // settingsError, in the panel's language; clearing it there leaves
        // the page's binding intact.
        var field = collect(view1, function(item) { return item.pasteError !== undefined && item.placeholderText === "~/Projects" })[0]
        check(field.visible && keysIn(panels[1], field), "Add folder shows the editor and gives it keyboard focus")
        for (var english in shell.pasteErrors) {
          var shown = shell.pasteErrors[english]
          field.pasteError = english
          check(shown !== english && panels[1].settingsError === shown && view1.settingsError === shown,
            "a paste error reaches the Panel and the page in Norwegian: " + view1.settingsError)
          panels[1].settingsError = ""
          check(view1.settingsError === "", "settingsError binding survives a paste error")
          field.pasteError = ""
        }
        // The rest runs in English (step 4).
        language.setText("en\n")
      } else if (n === 4) {
        var view1 = panels[1].popup.bodyItem
        var bar1 = panels[1].bar
        panels[1].save("fetchIntervalSec", 1800)
        check(bar1.saved.length > 0 && bar1.saved[bar1.saved.length - 1].settings.fetchIntervalSec === 1800, "saved inline")
        // A folder edit goes from the view to the Panel through a `var`
        // signal argument, which Qt 6.12 hands over as a sequence wrapper.
        var savedBefore = bar1.saved.length
        var field = collect(view1, item => item.placeholderText === "~/Projects")[0]
        field.editorItem.forceActiveFocus()
        ev.keyClick(Qt.Key_R, Qt.NoModifier, -1)
        ev.keyClick(Qt.Key_Return, Qt.NoModifier, -1)
        check(panels[1].settingsError === "Use an absolute path or ~/ for every folder." && bar1.saved.length === savedBefore,
          "a relative folder is reported, not saved: " + panels[1].settingsError)
        field.editorItem.selectAll()
        ev.keyClick(Qt.Key_Slash, Qt.NoModifier, -1)
        ev.keyClick(Qt.Key_R, Qt.NoModifier, -1)
        ev.keyClick(Qt.Key_Return, Qt.NoModifier, -1)
        check(lastSaved(panels[1]).repositoryFolders[0]?.path === "/r", "Enter saves the typed path")
        savedBefore = bar1.saved.length
        // Assistive value writes can change the editor without a typing gesture.
        field.editorItem.text = "~/GitHub"
        named(view1, "githubFolderSummary").forceActiveFocus()
        var folders = bar1.saved[bar1.saved.length - 1].settings.repositoryFolders
        check(bar1.saved.length === savedBefore + 1 && Array.isArray(folders) && JSON.stringify(folders) === JSON.stringify([{ path: "~/GitHub", depth: 2 }]),
          "a direct editor write is saved on focus loss: " + panels[1].settingsError + " " + JSON.stringify(folders))
        var args = service.helperArguments()
        check(args[0] === "--folders-json" && args[1] === service.folderArguments && args.indexOf("--local-trust") >= 0
          && args.indexOf("--trust-repository-config") < 0 && args.indexOf("--trusted-json") < 0
          && matches(service.trustedRepositories, migrated),
          "the helper gets folders and only local approvals: " + JSON.stringify(args))
        // Settings → Monitoring. The watch settings show only with live
        // monitoring; the size threshold only while large repositories are
        // skipped; both save through the Panel.
        var watchLimit = named(view1, "githubWatchLimit")
        var advanced = named(view1, "githubAdvanced")
        check(!watchLimit.visible && advanced && advanced.visible, "the landing page keeps monitoring under Advanced")
        advanced.forceActiveFocus()
        ev.keyClick(Qt.Key_Space, Qt.NoModifier, -1)
        var skipLarge = named(view1, "githubSkipLargeRepos")
        var repoLimit = named(view1, "githubRepoWatchLimit")
        var timed = named(view1, "githubTimedRepositories")
        var live = @INOTIFY@
        check(watchLimit.visible === live && skipLarge.visible === live,
          "the watch settings show only with live monitoring: " + watchLimit.visible + " " + skipLarge.visible)
        check(!repoLimit.visible && !skipLarge.checked, "no size threshold while large repositories aren't skipped")
        check(!timed.visible, "no timed repositories are named while the status lists none")
        if (live) {
          check(watchLimit.value === "8192" && repoLimit.value === "4096", "the watch limits start at their defaults: " + watchLimit.value + " " + repoLimit.value)
          watchLimit.changed("16384", 1)
          check(lastSaved(panels[1]).watchLimit === 16384, "the total watch limit is saved as a number: " + JSON.stringify(lastSaved(panels[1]).watchLimit))
          skipLarge.clicked()
          check(lastSaved(panels[1]).skipLargeRepos === true && skipLarge.checked && repoLimit.visible,
            "skipping large repositories is saved and shows the size threshold: " + panels[1].settingsError)
          repoLimit.changed("2048", 1)
          check(lastSaved(panels[1]).repoWatchLimit === 2048, "the size threshold is saved as a number: " + JSON.stringify(lastSaved(panels[1]).repoWatchLimit))
          // The status names the repositories live monitoring leaves to the
          // refresh interval: a count and their names, and no alert.
          var statusBefore = service.status
          var monitoringBefore = service.monitoring
          var meter = named(view1, "githubWatchUsage")
          service.monitoring = true
          service.status = Object.assign({}, statusBefore, { watchUsage: { used: 212, limit: 16384 } })
          check(meter.visible && meter.text.includes("212"), "Advanced shows the current installed watch count: " + meter.text)
          service.status = Object.assign({}, statusBefore, { watchUsage: { used: 81, limit: 8192 } })
          check(!meter.visible, "a sample from the previous watch limit is hidden")
          service.status = Object.assign({}, statusBefore, { watchUsage: { used: 212, limit: 16384 } })
          service.monitoring = false
          check(!meter.visible, "a stopped watcher no longer shows its last usage")
          var warning = named(view1, "githubStatusWarning")
          var warnedBefore = warning.visible + "|" + service.lastError
          var checkouts = [Object.assign({ label: "api" }, migrated[0]), { label: "api", path: "/elsewhere/api" }]
          service.status = Object.assign({}, statusBefore, { repos: checkouts, timedRepositories: [migrated[0].path, "/elsewhere/big"] })
          check(!timed.visible, "a stopped watcher no longer names its skipped repositories")
          service.monitoring = true
          check(timed.visible && timed.title === "2 repositories use timed refresh", "the timed repositories are counted: " + timed.title)
          check(timed.text.split("\n").slice(1).join("|") === ["/elsewhere/big", migrated[0].path].sort().join("|"),
            "the timed repositories are named: " + timed.text)
          check(warning.visible + "|" + service.lastError === warnedBefore && panels[1].pageError === "",
            "timed repositories raise no warning: " + service.lastError + " " + panels[1].pageError)
          named(view1, "githubManageTrust").clicked()
          var duplicate = trustRows(view1).find(row => row.repositoryPath === migrated[0].path)
          check(duplicate && duplicate.description === migrated[0].path, "the trust row identifies the checkout that shares a label with an unlisted repo")
          view1.closeTrustPage()
          panels[1].save("refreshIntervalSec", 0)
          check(timed.title === "2 repositories without live monitoring" && timed.text.includes("when you refresh or after a remote fetch")
            && skipLarge.description.includes("when you refresh or after a remote fetch"),
            "with the local interval off, Settings explains both refresh triggers: " + timed.title + " " + timed.text + " " + skipLarge.description)
          panels[1].save("refreshIntervalSec", 30)
          service.status = Object.assign({}, statusBefore, { timedRepositories: "x" })
          check(!timed.visible, "a status without a list of timed repositories names none")
          service.status = statusBefore
          service.monitoring = monitoringBefore
          skipLarge.clicked()
          check(lastSaved(panels[1]).skipLargeRepos === false && !repoLimit.visible, "the size threshold hides again with skipping off")
        }
        // The second revocation arrives before the first local write completes.
        shell.barSavesBeforeTrust = panels[1].bar.saved.length
        panels[1].setTrusted(migrated[0], false)
        panels[1].setTrusted(migrated[1], false)
      } else if (n === 5) {
        check(matches(service.trustedRepositories, []), "both queued revocations took effect")
        panels[1].setTrusted(grant, true)
        panels[2].setTrusted({ path: grant.path, identity: "9:9:9|9:9:9" }, true)
        panels[1].close()
        panels[0].destroy()
      } else if (n === 6) {
        check(matches(service.trustedRepositories, [grant]), "only the freshly verified identity is approved")
        check(panels[1].bar.saved.length === shell.barSavesBeforeTrust && panels[2].bar.saved.length === 0,
          "trust edits stay out of shared settings")
        check(panels[2].settingsError === "Repository changed; refresh and try again.", "a changed repository is refused")
        check(!panels[1].opened && !panels[1].editingSettings, "settings reset when the popup closes")
        panels[1].openSettings()
        check(panels[1].opened && panels[1].editingSettings, "openSettings() on a closed popup lands on Settings")
      } else if (n === 7) {
        // The trusted repositories have their own page: Settings only says
        // how many there are and opens it.
        var view7 = panels[1].popup.bodyItem
        var manage = named(view7, "githubManageTrust")
        check(manage.visible && trustRows(view7).length === 0, "Settings lists no repository itself: " + trustRows(view7).length)
        check(manage.detail === "1", "Settings counts the trusted repositories: " + manage.detail)
        manage.clicked()
      } else if (n === 8) {
        var view8 = panels[1].popup.bodyItem
        var rows = trustRows(view8)
        var label = grant.path.split("/").pop()
        check(!named(view8, "githubSettingsPage").visible, "the trusted repositories replace the general page")
        check(rows.length === 1 && rows[0].label === label && rows[0].checked && rows[0].enabled
          && rows[0].description === grant.path + " · not found",
          "the page lists the approval, which can be removed: " + JSON.stringify(rows.map(function(row) { return [row.label, row.description, row.checked, row.enabled] })))
        // Typed in the search field (real keys): what doesn't match goes.
        var search = named(view8, "githubTrustSearch")
        search.editorItem.forceActiveFocus()
        // A direct editor change sends textChanged without a typing gesture.
        search.editorItem.text = "no matching repository"
        check(trustRows(view8).length === 0, "the visible search text filters after a direct edit")
        search.editorItem.text = ""
        check(trustRows(view8).length === 1, "clearing the editor directly restores the row")
        // A canonical checkout path cannot contain two adjacent slashes.
        ev.keyClick(Qt.Key_Slash, Qt.NoModifier, -1)
        ev.keyClick(Qt.Key_Slash, Qt.NoModifier, -1)
        check(search.text === "//" && trustRows(view8).length === 0 && named(view8, "githubTrustListEmpty").visible,
          "a search that matches nothing lists nothing: " + search.text + " " + trustRows(view8).length)
        // Esc empties the search first and stays on the page.
        ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
        check(search.text === "" && view8.managingTrust && trustRows(view8).length === 1, "Esc empties the search and stays: " + search.text)
        ev.keyClick(Qt.Key_C, Qt.NoModifier, -1)
        check(trustRows(view8).length === 1, "a search that matches keeps the row: " + search.text)
        ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
        // With no search, Esc goes back to Settings, not out of it (step 9).
        ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
        check(panels[1].editingSettings && panels[1].opened && !view8.managingTrust, "Esc on the page returns to Settings")
      } else if (n === 9) {
        var view9 = panels[1].popup.bodyItem
        check(named(view9, "githubSettingsPage").visible && trustRows(view9).length === 0, "Settings shows again without the list")
        // The page opens again with an empty search.
        named(view9, "githubManageTrust").clicked()
        check(view9.managingTrust && named(view9, "githubTrustSearch").text === "" && trustRows(view9).length === 1, "the page opens again unfiltered")
        // The popup closes on that page and opens again (step 11: Esc closes it).
        panels[1].close()
        check(!panels[1].editingSettings && !view9.managingTrust, "closing the popup leaves Settings and its trust page")
        panels[1].open()
      } else if (n === 10) {
        ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
        check(!panels[1].opened, "Esc closes the popup that was closed on Settings")
        panels[1].openSettings()
        // The folder chooser: the popup is released while the helper's
        // pick-folder runs, then reopens on Settings with its answer.
        var view3 = panels[1].popup.bodyItem
        var summary = named(view3, "githubFolderSummary")
        check(summary.visible && summary.title === "~/GitHub", "the saved folder opens as a compact row")
        summary.clicked()
        shell.folderBefore = collect(view3, function(item) { return item.pasteError !== undefined && item.placeholderText === "~/Projects" })[0].text
        view3.browseRequested(0)
        check(!panels[1].opened, "the popup is released for the folder chooser")
      } else if (n === 11) {
        check(panels[1].editingSettings, "the folder chooser round trip keeps Settings")
        check(panels[1].settingsError === "@PICK_ERROR@", "the chooser's error is shown: " + panels[1].settingsError)
        var row = collect(panels[1].popup.bodyItem, function(item) { return item.pasteError !== undefined && item.placeholderText === "~/Projects" })[0]
        check(row.visible && row.text === shell.folderBefore, "the folder row is unchanged: " + row.text)
        panels[1].close()

        check(Kit.FoamyShared.memberCount("github") === 2, "leader left")
        check(Plugin.Service.active, "service still active after re-election")
        // These valid UTF-8 folder names fit in one Linux argument. Escaping
        // every character would prevent the status and watch helpers from starting.
        var foldersToScan = []
        var component = "ø".repeat(99) + "🌱/"
        for (var i = 0; i < 31; i++)
          foldersToScan.push({path: "~/" + component.repeat(8) + i, depth: 0})
        foldersToScan.push({path: shell.migrated[0].path, depth: 0})
        panels[1].settings = Object.assign({}, panels[1].settings, {repositoryFolders: foldersToScan})
      } else if (n === 12) {
        check(service.repos.length === 1 && service.repos[0].trusted === false, "the helper scanned the final folder with its approval still revoked")
        panels[1].destroy(); panels[2].destroy()
      } else {
        check(!Plugin.Service.active, "service stops with the last bar")
        console.log("FOAMY CHECKS " + checks)
        console.log("FOAMY DONE")
        Qt.quit()
        return
      }
      n++
      next()
    }
  }
}
"""

status = 0

sys.path.insert(0, str(PLUGIN / "tests"))
from blackbox import command  # noqa: E402  (FOAMY_HELPER, as in the unit tests)


def local_entries(run):
    entries = []
    for name in ("a", "b-ø🌱" + os.fsdecode(b"-\xff"), "c-blåbær" + os.fsdecode(b"-\xfe")):
        repo = Path(run.env["HOME"]) / name
        subprocess.run(["git", "init", "-q", str(repo)], env=run.env, check=True)
        identity = subprocess.run(
            command("identity", str(repo)), env=run.env, capture_output=True, text=True, check=True
        )
        if not identity.stdout.strip():
            sys.exit(f"runtime-panel: no identity for {repo} (bubblewrap is needed)")
        entries.append({"path": str(repo), "identity": identity.stdout.strip()})
    return entries


# The texts the kit's SafeTextField sets as pasteError: FoamyClipboard's
# paste failures in the kit's list of the texts it hands the plugin to
# translate, with the entries the Norwegian catalog gives them. A text the
# kit rewords has no entry yet, so it shows in English and the check fails.
NORWEGIAN = json.loads((PLUGIN / "i18n" / "no.json").read_text())
KIT_TEXTS = json.loads((PLUGIN / "kit" / "i18n-texts.json").read_text())
PASTE_ERRORS = {
    entry["text"]: NORWEGIAN.get(entry["text"], entry["text"])
    for entry in KIT_TEXTS
    if entry["component"] == "FoamyClipboard"
}
# Without texts the paste step would check nothing.
if not PASTE_ERRORS:
    sys.exit("runtime-panel: kit/i18n-texts.json lists no FoamyClipboard text")
SHELL = SHELL.replace("@PASTE_ERRORS@", json.dumps(PASTE_ERRORS))

# The helper's pick-folder runs for real against the run's private session
# bus, which has no portal; without dbus-daemon the harness leaves a dead
# address.
DBUS_DAEMON = shutil.which("dbus-daemon")
if DBUS_DAEMON:
    SHELL = SHELL.replace("@PICK_ERROR@", "No folder browser is running (xdg-desktop-portal). Enter a path instead.")
else:
    SHELL = SHELL.replace(
        "@PICK_ERROR@", "The folder browser needs a session bus, and there is none. Enter a path instead."
    )


def private_bus(run):
    """Whether the run's session bus and runtime directory are its own (not
    the caller's), and the bus socket's path."""
    address = run.env["DBUS_SESSION_BUS_ADDRESS"]
    runtime = Path(run.env["XDG_RUNTIME_DIR"])
    path = Path(address.removeprefix("unix:path=")) if address.startswith("unix:path=") else None
    return (
        address != os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        and path is not None
        and any(path.is_relative_to(root) for root in (run.base, run.sockets))
        and runtime.is_relative_to(run.sockets)
    ), path


for host in harness.available_hosts(what="runtime-panel"):
    for mode in ("true", "false"):  # inotifyEnabled: live monitoring, then timed polling
        run = harness.Run(host, SHELL.replace("@INOTIFY@", mode), plugin=PLUGIN, prefix=f"foamy-github-runtime-{host}-")
        entries = local_entries(run)
        shell = run.root / "shell.qml"
        shell.write_text(
            shell.read_text().replace("@MIGRATED@", json.dumps(entries[:2])).replace("@GRANT@", json.dumps(entries[2]))
        )
        # The folder chooser must never reach the desktop's bus: the address
        # and the runtime directory are the run's own, before and after its
        # bus starts.
        if not private_bus(run)[0]:
            sys.exit(f"runtime-panel: the run's session bus is {run.env['DBUS_SESSION_BUS_ADDRESS']}, not its own")
        run.start_buses()
        private, socket = private_bus(run)
        if not private or (DBUS_DAEMON and not socket.is_socket()):
            run.stop()
            sys.exit(
                f"runtime-panel: the session bus is {run.env['DBUS_SESSION_BUS_ADDRESS']} with XDG_RUNTIME_DIR "
                f"{run.env['XDG_RUNTIME_DIR']}, not a running bus of the run's own"
            )
        try:
            run.start()
            run.wait(60)
        finally:
            run.stop()
        run.ok = "FOAMY DONE" in run.log and not run.failures()
        state_file = Path(run.env["XDG_STATE_HOME"]) / "foamy-github/trusted-repositories.json"
        if not state_file.is_file() or json.loads(state_file.read_text()) != [entries[2]]:
            run.ok = False
            print("the local trust file must contain only the verified grant")
        checks = [line for line in run.log.splitlines() if "FOAMY CHECKS" in line]
        # Any QML warning from the plugin's own files fails the run too.
        warnings = [
            line
            for line in run.log.splitlines()
            if "WARN" in line and "/plugin/" in line and "/plugin/kit/" not in line
        ]
        if warnings:
            run.ok = False
            print("\n".join(warnings))
        # The isolated harness stubs every omarchy command; none may run.
        if run.host_commands():
            run.ok = False
            print("host commands ran:", *run.host_commands(), sep="\n  ")

        if run.ok:
            print(
                f"{host} ({'live monitoring' if mode == 'true' else 'polling'}): runtime passed ({checks[0].split('FOAMY CHECKS')[1].strip() if checks else '?'} checks)"
            )
            run.cleanup()
        else:
            status = 1
            print(
                f"{host} ({'live monitoring' if mode == 'true' else 'polling'}): runtime FAILED; log at {run.base}/qs.log"
            )
            print("\n".join(run.failures() or run.log.splitlines()[-30:]))
sys.exit(status)
