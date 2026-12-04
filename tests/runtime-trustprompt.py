#!/usr/bin/env python3
"""Pull all's trust prompt, end to end: the real Panel.qml and Service in an
isolated offscreen Quickshell (foamy-kit's harness) over local Git
repositories, driven with the keys the host sends. It runs twice: with
timed polling and with live monitoring (the helper's watcher).

  python3 tests/runtime-trustprompt.py

Six clones of one local remote: alpha, beta, delta, eta and gamma are two
commits behind it, zeta is up to date. Only alpha is trusted, plus an
approval for a checkout that no longer exists ("gone"), and every clone has
a post-merge hook that records each run (a trusted pull runs it).

1. P opens the prompt, which names beta, delta, eta and gamma; no helper
   runs. P held down, Enter, Space and a second click on Pull all answer
   nothing. Esc cancels it, and so does closing the popup.
2. Skip while a status refresh runs: after it, Pull all pulls alpha only,
   saves nothing and names the four left out. Other folders close the
   open prompt at once, saving nothing, and the warning line says why.
3. While the prompt is open, gamma gets a changed file and zeta falls
   behind: the prompt closes without saving. The next one names beta,
   delta, eta and zeta; Trust and pull saves exactly those, at the shown
   identities. The folder setting changes before Pull all starts: it
   doesn't start, and the warning line says why.
4. Settings lists every approval, also "gone" (not found), and removes
   trust for beta and "gone". The next Pull all asks about beta again, and
   Tab and Return answer Trust and pull: it pulls four, after the status
   scanned with the new trust. Beta behind again is pulled with no prompt.
5. The legacy "trust every repository" switch approves nothing: the prompt
   asks about beta again, and Trust and pull under it pulls beta as soon as
   the list shows the trust (the arguments stay "*").
6. Esc while Pull all waits for the trust: nothing pulls, and the warning
   line says the trust is saved; the waiting prompt said so before. When
   the approvals don't reach the Service within reflectTimeoutMs, Pull all
   doesn't start and says the same.
7. With the CLI save (no inline save): a Settings save of the list fails
   while Trust and pull's save waits behind it; the prompt waits for its own
   save and pulls beta. After a cancel into Settings, turning off a stale
   "not found" approval at beta's path replaces the queued save; nothing
   stays waiting, and the next Pull all asks again. The legacy migration's
   save of the list, landing while Trust and pull's save waits, keeps it.
   When the prompt's own save succeeded and a later save of the list
   fails, the trust is still saved and Pull all pulls beta. When the
   folders, or the repositories, changed while the save ran and it fails,
   the prompt closes with the warning instead of offering the old answer.
8. A CLI save held past reflectTimeoutMs: nothing pulls before the save
   ends, Esc still closes the prompt, and the failed save shows on the
   warning line; failing while the prompt shows, it shows in the prompt.
   No stale prompt is left after either.
9. Repositories that can't be trusted (a status without their identity):
   the prompt names delta apart; with beta also without one, no prompt
   opens, Pull all pulls alpha, and the warning line counts the two.

No Pull all starts before the status shown was scanned with the trust in
effect. Requires ~/GitHub/Personal/foamy-kit (or FOAMY_KIT). Runs on Omarchy
4.5: the installed /usr/share/omarchy/shell, or the tree in FOAMY_HOST_45."""

import atexit
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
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
import "plugin" as Plugin

ShellRoot {
  id: shell
  property var panel: null
  property int checks: 0
  property int savedBefore: 0
  property var savedTrust: null
  // alpha's approval and one for a checkout that no longer exists;
  // IDENTITIES has every clone's identity by path.
  readonly property var trusted: @TRUSTED@
  readonly property var identities: @IDENTITIES@
  readonly property string changedText: "The repositories changed, so Pull all didn't start. Try Pull all again."
  readonly property string savedChangedText: "Trust saved, but the repositories changed, so Pull all didn't start. Try Pull all again."
  readonly property string savedText: "Trust saved; Pull all didn't start. Try Pull all again."
  property var settingsTrust: null
  property var hostShell: null
  property var legacySaved: null
  function check(ok, what) { checks++; if (!ok) console.log("FOAMY FAIL " + what) }
  function collect(item, test) {
    var found = test(item) ? [item] : []
    for (var i = 0; i < item.children.length; i++) found = found.concat(collect(item.children[i], test))
    return found
  }
  function named(item, name) { return collect(item, function(i) { return i.objectName === name })[0] }
  function view() { return panel.popup.bodyItem }
  // Whether the item that has the popup window's keys is `ancestor` or inside it.
  function keysIn(ancestor) {
    var body = view()
    var window = body ? body.Window.window : null
    for (var at = window ? window.activeFocusItem : null; at; at = at.parent)
      if (at === ancestor) return true
    return false
  }
  function labels(list) { return JSON.stringify((list || []).map(function(entry) { return entry.label })) }
  function prompted() { return panel.trustPrompt === null ? "none" : labels(panel.trustPrompt) }
  function idle() { return !Plugin.Service.pullingAll && !Plugin.Service.repositoryActionRunning }
  function settled() { return !Plugin.Service.busy && Plugin.Service.statusTrust === Plugin.Service.trustArguments }
  function lastTrust() {
    var saves = panel.bar.saved.filter(function(entry) { return entry.settings.trustedRepositories !== undefined })
    return saves.length === 0 ? null : saves[saves.length - 1].settings.trustedRepositories
  }
  function trustKey(list) { return JSON.stringify((list || []).map(function(entry) { return entry.path + "=" + entry.identity }).sort()) }
  function approval(name) { return { path: "@ROOT@/" + name, identity: identities["@ROOT@/" + name] } }
  // What the host's inline save would hand the panel back.
  function reflect(changes) { panel.settings = Object.assign({}, panel.settings, changes) }
  function trustToggles() {
    return collect(view(), function(i) { return i.label !== undefined && i.checked !== undefined && i.visible && !!i.description
      && i.description.indexOf("@ROOT@") === 0 })
  }
  function finish() { console.log("FOAMY CHECKS " + checks); console.log("FOAMY DONE"); Qt.quit() }

  // No Pull all starts before the status shown was scanned with the trust
  // in effect (with live monitoring, the watcher restarts on a trust change).
  Connections {
    target: Plugin.Service
    function onPullingAllChanged() {
      if (Plugin.Service.pullingAll)
        shell.check(Plugin.Service.statusTrust === Plugin.Service.trustArguments, "Pull all started before the status was scanned with the trust in effect")
    }
  }

  // Changes clones (a changed file, or a reset two commits back).
  Process {
    id: change
    property bool done: false
    function start(script, args) { done = false; command = ["sh", "-c", script, "_"].concat(args); running = true }
    onExited: function(exitCode) { shell.check(exitCode === 0, "the clone changed: exit " + exitCode); done = true }
  }
  readonly property string resetScript: 'git -C "$1" reset -q --hard HEAD~2'
  property double saveStarted: 0
  // Ends the held CLI save ("ok" or "fail"; see SAVE_GATE).
  Process {
    id: gate
    property bool done: false
    function start(answer) { done = false; command = ["sh", "-c", 'printf %s "$2" > "$1.tmp" && mv "$1.tmp" "$1"', "_", "@GATE@", answer]; running = true }
    onExited: function(exitCode) { shell.check(exitCode === 0, "the save gate opened: exit " + exitCode); done = true }
  }

  FloatingWindow {
    implicitWidth: 1920; implicitHeight: 1080
    // The screen the popup draws into, so the open popup has this window's keys.
    ScreenSim {}
    Item { id: host; width: 1920; height: 1080 }
    Item { TestEvent { id: ev } }
  }
  Component { id: barComponent; MockBar { barSize: 34 } }

  Component.onCompleted: {
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    if (component.status !== Component.Ready) { console.log("FOAMY FAIL load " + component.errorString()); Qt.quit(); return }
    var bar = barComponent.createObject(shell, { moduleName: "foamy.github" })
    panel = component.createObject(host, { bar: bar, x: 1500, y: 0, width: 40, height: 34,
      settings: { repositoryFolders: [{ path: "@ROOT@", depth: 2 }], inotifyEnabled: @INOTIFY@,
                  refreshIntervalSec: 0, fetchIntervalSec: 86400, trustedRepositories: trusted } })
    panel.open()
    step.next()
  }

  FoamyWait { id: wait }
  // Each step: when it may run, and what it does.
  readonly property var steps: [
    { ready: function() { return Plugin.Service.repos.length === 6 && settled() && view() !== null && keysIn(view()) }, run: function(service) {
      check(labels(service.pullableRepos) === '["alpha","beta","delta","eta","gamma"]', "five clones can pull: " + labels(service.pullableRepos))
      check(labels(service.untrustedPullable) === '["beta","delta","eta","gamma"]', "four are not trusted: " + labels(service.untrustedPullable))
      var action = named(view(), "pullAllAction")
      check(action.tooltipText === "Pull 5 repositories · 4 not trusted yet · P", "the tooltip says so: " + action.tooltipText)
      shell.savedBefore = panel.bar.saved.length
      // (a) P opens the prompt, and no helper runs before an answer.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta","delta","eta","gamma"]', "P asks about beta, delta, eta and gamma: " + prompted())
      check(named(view(), "githubTrustPrompt").visible, "the prompt shows")
      check(JSON.stringify(shown("githubTrustPromptList")) === JSON.stringify(["beta", "delta", "eta", "gamma"].map(function(name) { return [name, "@ROOT@/" + name] })),
        "the prompt shows each name and path: " + JSON.stringify(shown("githubTrustPromptList")))
      check(idle(), "no helper runs before an answer")
    } },
    // The prompt has the keys on its question, not on a button.
    { ready: function() { return panel.trustPrompt !== null && keysIn(named(view(), "githubTrustPromptQuestion")) }, run: function(service) {
      // The key that opened it, held or pressed again, and a second click
      // on Pull all answer nothing.
      for (var i = 0; i < 3; i++) ev.keyPress(Qt.Key_P, Qt.NoModifier, -1)
      ev.keyRelease(Qt.Key_P, Qt.NoModifier, -1)
      ev.keyClick(Qt.Key_Return, Qt.NoModifier, -1)
      ev.keyClick(Qt.Key_Space, Qt.NoModifier, -1)
      view().pullAll()
      check(prompted() === '["beta","delta","eta","gamma"]' && idle() && panel.bar.saved.length === shell.savedBefore,
        "repeated keys and clicks answer nothing: " + prompted())
      // (d) Esc cancels: nothing saved, nothing pulled, the popup stays.
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && panel.opened && idle() && panel.bar.saved.length === shell.savedBefore,
        "Esc cancels the prompt: " + prompted())
      // Closing the popup cancels it too.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt !== null, "P asks again")
      panel.close()
      check(panel.trustPrompt === null && idle() && panel.bar.saved.length === shell.savedBefore, "closing cancels the prompt")
      panel.open()
    } },
    { ready: function() { return panel.popup.open && keysIn(view()) && settled() }, run: function(service) {
      check(panel.trustPrompt === null, "the prompt stays closed when the popup opens again")
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta","delta","eta","gamma"]', "P asks once more: " + prompted())
      service.refresh()
      named(view(), "githubTrustPromptSkip").clicked()
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
    } },
    { ready: function() { return settled() && Plugin.Service.operationError !== "" }, run: function(service) {
      check(idle() && service.operationError === shell.changedText, "Skip saved no trust: " + service.operationError)
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
    } },
    { ready: function() { return settled() && Plugin.Service.pullableRepos.length === 5 }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      // (c) Skip while a status refresh runs: Pull all starts after it.
      service.refresh()
      check(service.busy, "a status refresh runs")
      named(view(), "githubTrustPromptSkip").clicked()
      check(panel.trustPrompt === null && idle(), "Skip waits for the refresh")
    } },
    { ready: function() { return idle() && !Plugin.Service.busy && Plugin.Service.actionStatus !== "" }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository", "Skip pulled alpha only: " + service.actionStatus)
      check(service.operationError === "Not pulled: beta, delta, eta, gamma. Pull all pulls only trusted repositories; pull each from its row.",
        "the skipped ones are named: " + service.operationError)
      check(panel.bar.saved.length === shell.savedBefore, "Skip saves nothing")
      // The folders change while the prompt is open: it closes at once,
      // before any rescan, and says why.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta","delta","eta","gamma"]', "P asks again: " + prompted())
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
      check(panel.trustPrompt === null && service.operationError === shell.changedText && panel.bar.saved.length === shell.savedBefore,
        "other folders close the prompt: " + prompted() + " / " + service.operationError)
      service.operationErrors = []
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
    } },
    { ready: function() { return settled() && labels(Plugin.Service.untrustedPullable) === '["beta","delta","eta","gamma"]' }, run: function(service) {
      // (e) The list changes while the prompt is open.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta","delta","eta","gamma"]', "the prompt names beta, delta, eta and gamma again: " + prompted())
      change.start('printf x > "$1/changed.txt" && ' + shell.resetScript.replace("$1", "$2"), ["@ROOT@/gamma", "@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta","delta","eta","zeta"]' }, run: function(service) {
      check(panel.trustPrompt === null && idle() && panel.bar.saved.length === shell.savedBefore,
        "a changed list closes the prompt, nothing saved: " + prompted())
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta","delta","eta","zeta"]', "the new prompt names beta, delta, eta and zeta: " + prompted())
      // Trust and pull saves exactly the shown ones, at the shown identities.
      named(view(), "githubTrustPromptTrust").clicked()
      shell.savedTrust = lastTrust()
      var expected = shell.trusted.concat(["beta", "delta", "eta", "zeta"].map(approval))
      check(panel.bar.saved.length === shell.savedBefore + 1 && trustKey(shell.savedTrust) === trustKey(expected),
        "Trust and pull saves exactly beta, delta, eta and zeta: " + JSON.stringify(shell.savedTrust))
      check(panel.trustPromptSaving && idle(), "Pull all waits until the trust is in effect")
      // The folder setting changes before Pull all starts.
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
    } },
    { ready: function() { return panel.trustPrompt === null && Plugin.Service.operationError !== "" && !Plugin.Service.busy }, run: function(service) {
      check(service.operationError === shell.savedChangedText, "the warning says the trust is saved: " + service.operationError)
      check(idle() && service.actionStatus === "", "Pull all didn't start after the folders changed: " + service.actionStatus)
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }], trustedRepositories: shell.savedTrust })
    } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta","delta","eta","zeta"]' && Plugin.Service.untrustedPullable.length === 0 }, run: function(service) {
      panel.openSettings()
    } },
    // (f) Settings lists every approval, the missing one too, and removes trust.
    { ready: function() { return panel.editingSettings && !Plugin.Service.busy && trustToggles().length === 6 }, run: function(service) {
      var toggles = trustToggles()
      check(JSON.stringify(toggles.map(function(t) { return t.label })) === '["alpha","beta","delta","eta","gone","zeta"]' && toggles.every(function(t) { return t.checked && t.enabled }),
        "Settings lists every approval: " + JSON.stringify(toggles.map(function(t) { return t.label })))
      check(toggles[4].description === "@ROOT@/gone · not found", "the missing checkout says so: " + toggles[4].description)
      toggles[1].clicked()
      var kept = lastTrust()
      check(trustKey(kept) === trustKey(shell.savedTrust.filter(function(entry) { return entry.path !== "@ROOT@/beta" })),
        "turning beta off saves the list without it: " + JSON.stringify(kept))
      reflect({ trustedRepositories: kept })
      trustToggles()[3].clicked()
      kept = lastTrust()
      check(trustKey(kept) === trustKey(["alpha", "delta", "eta", "zeta"].map(approval)), "turning gone off removes its approval: " + JSON.stringify(kept))
      reflect({ trustedRepositories: kept })
      shell.savedTrust = kept
      check(JSON.stringify(trustToggles().map(function(t) { return t.label })) === '["alpha","delta","eta","zeta"]', "beta and gone leave the list")
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
    } },
    { ready: function() { return !panel.editingSettings && settled() && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]' && idle(), "Pull all asks about beta again: " + prompted())
      shell.savedBefore = panel.bar.saved.length
    } },
    // (b) Tab and Return answer Trust and pull.
    { ready: function() { return panel.trustPrompt !== null && keysIn(named(view(), "githubTrustPromptQuestion")) }, run: function(service) {
      var trust = named(view(), "githubTrustPromptTrust")
      for (var i = 0; i < 6 && !keysIn(trust); i++) ev.keyClick(Qt.Key_Tab, Qt.NoModifier, -1)
      check(keysIn(trust), "Tab reaches Trust and pull")
      ev.keyClick(Qt.Key_Return, Qt.NoModifier, -1)
      var saved = lastTrust()
      check(panel.bar.saved.length === shell.savedBefore + 1 && trustKey(saved) === trustKey(shell.savedTrust.concat([approval("beta")])),
        "Return on Trust and pull saves beta: " + JSON.stringify(saved))
      check(panel.trustPromptSaving && idle(), "Pull all waits for the trust")
      reflect({ trustedRepositories: saved })
    } },
    { ready: function() { return idle() && !Plugin.Service.busy && Plugin.Service.actionStatus === "Pulled 4 repositories" }, run: function(service) {
      check(panel.trustPrompt === null && service.operationError === "", "nothing left out: " + service.operationError)
      change.start(shell.resetScript, ["@ROOT@/beta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta"]' }, run: function(service) {
      // A second Pull all asks nothing for a repository trusted before.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && service.pullingAll, "trusted beta is pulled without a prompt")
    } },
    { ready: function() { return idle() && !Plugin.Service.busy && Plugin.Service.pullableRepos.length === 0 }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository", "beta pulled: " + service.actionStatus)
      change.start(shell.resetScript, ["@ROOT@/beta"])
    } },
    // (g) The legacy switch approves nothing: beta without its approval is
    // asked about, and Trust and pull under it pulls beta.
    { ready: function() { return change.done }, run: function(service) {
      reflect({ trustRepositoryConfig: true, trustedRepositories: shell.savedTrust })
      service.refresh()
    } },
    { ready: function() { return settled() && Plugin.Service.legacyTrustAll && labels(Plugin.Service.pullableRepos) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]' && idle(), "the legacy switch isn't an approval: " + prompted())
      // Only the list's change can wake the pull here (the arguments stay
      // "*"): the deadline is out of reach.
      panel.prefs.reflectTimeoutMs = 120000
      named(view(), "githubTrustPromptTrust").clicked()
      var saved = lastTrust()
      check(trustKey(saved) === trustKey(shell.savedTrust.concat([approval("beta")])), "Trust and pull under the legacy switch saves beta: " + JSON.stringify(saved))
      shell.legacySaved = saved
    } },
    // After the pending pull looked once (without the trust) and went idle.
    { ready: function() { return panel.trustPromptSaving && panel.pendingPullAll !== null && !Plugin.Service.busy }, run: function(service) {
      reflect({ trustedRepositories: shell.legacySaved })
    } },
    { ready: function() { return panel.trustPrompt === null && idle() && !Plugin.Service.busy }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository" && service.operationError === "",
        "under the legacy switch the answered prompt pulls beta: " + service.actionStatus + " / " + service.operationError)
      panel.prefs.reflectTimeoutMs = 10000
      change.start(shell.resetScript, ["@ROOT@/beta"])
    } },
    { ready: function() { return change.done }, run: function(service) {
      reflect({ trustRepositoryConfig: false, trustedRepositories: shell.savedTrust })
      service.refresh()
    } },
    // (h) Esc while Pull all waits for the trust: the trust stays saved,
    // nothing pulls, and the warning line says so.
    { ready: function() { return settled() && !Plugin.Service.legacyTrustAll && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && named(view(), "githubTrustPromptSavingNote").visible && idle(),
        "the waiting prompt says closing cancels the pull")
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle() && service.operationError === shell.savedText,
        "Esc while it waits says the trust is saved: " + service.operationError)
      service.operationErrors = []
    } },
    // (i) The approvals never reach the Service within reflectTimeoutMs:
    // Pull all doesn't start, and says so.
    { ready: function() { return settled() && !panel.prefs.busy }, run: function(service) {
      panel.prefs.reflectTimeoutMs = 300
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "P asks about beta: " + prompted())
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && idle(), "Pull all waits for the approvals")
    } },
    { ready: function() { return panel.trustPrompt === null && idle() && !Plugin.Service.busy }, run: function(service) {
      check(service.operationError === shell.savedText && service.actionStatus === "",
        "without the approvals Pull all didn't start: " + service.operationError + " / " + service.actionStatus)
      service.operationErrors = []
    } },
    // (j) With the CLI save, a Settings save of the list fails while Trust
    // and pull's own save waits behind it: the prompt keeps waiting for its
    // own save, which succeeds, and Pull all pulls beta.
    { ready: function() { return settled() && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 }, run: function(service) {
      shell.hostShell = panel.bar.shell
      panel.bar.shell = null
      panel.prefs.reflectTimeoutMs = 10000
      shell.settingsTrust = shell.savedTrust.filter(function(entry) { return entry.path !== "@ROOT@/zeta" })
      panel.prefs.save("trustedRepositories", shell.settingsTrust)
      check(panel.prefs.saving, "a Settings save of the list runs")
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "P asks about beta: " + prompted())
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && panel.prefs.waiting.length === 1 && idle(), "Trust and pull's save waits behind it")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) {
      check(panel.trustPrompt !== null && panel.trustPromptSaving && panel.trustPromptError === "" && idle(),
        "the other save's failure isn't the prompt's: " + panel.trustPromptError)
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustPromptSaving && idle(), "after its own save, Pull all waits for the trust in effect")
      reflect({ trustedRepositories: shell.settingsTrust.concat([approval("beta")]) })
    } },
    { ready: function() { return panel.trustPrompt === null && idle() && !Plugin.Service.busy }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository" && service.operationError === "",
        "the prompt's own save pulled beta: " + service.actionStatus + " / " + service.operationError)
      change.start(shell.resetScript, ["@ROOT@/beta"])
    } },
    // (k) After a cancel into Settings, turning off a stale "not found"
    // approval at beta's path merges into the queued save: the save ends
    // without beta, and the next Pull all asks again.
    { ready: function() { return change.done }, run: function(service) {
      reflect({ trustedRepositories: shell.savedTrust.concat([{ path: "@ROOT@/beta", identity: "3:3:3|4:4:4" }]) })
      service.refresh()
    } },
    { ready: function() { return settled() && !panel.prefs.busy && labels(Plugin.Service.untrustedPullable) === '["beta"]' && Plugin.Service.trustedRepositories.length === 5 }, run: function(service) {
      panel.prefs.save("trustedRepositories", Plugin.Service.trustedRepositories.filter(function(entry) { return entry.path !== "@ROOT@/zeta" }))
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "P asks about beta: " + prompted())
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && panel.prefs.waiting.length === 1, "Trust and pull's save waits")
      panel.openSettings()
      check(panel.trustPrompt === null && panel.trustSave !== null, "Settings cancels the prompt; its save still waits")
    } },
    { ready: function() { return panel.editingSettings && trustToggles().some(function(t) { return t.description === "@ROOT@/beta · not found" }) }, run: function(service) {
      trustToggles().filter(function(t) { return t.description === "@ROOT@/beta · not found" })[0].clicked()
      var queued = panel.prefs.waiting.filter(function(item) { return item.key === "trustedRepositories" })
      check(queued.length === 1 && !queued[0].value.some(function(entry) { return entry.path === "@ROOT@/beta" }),
        "turning the stale approval off replaces the queued save: " + JSON.stringify(panel.prefs.waiting))
      gate.start("ok")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) { gate.start("ok") } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustSave === null && idle() && service.operationError === "", "the merged save leaves nothing waiting: " + service.operationError)
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      reflect({ trustedRepositories: shell.savedTrust })
    } },
    { ready: function() { return !panel.editingSettings && settled() && labels(Plugin.Service.untrustedPullable) === '["beta"]' && Plugin.Service.trustedRepositories.length === 4 }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "the next Pull all asks again: " + prompted())
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
    } },
    // Settings revokes beta while its prompt save is in flight. If that
    // save fails, the queued revocation succeeds without a write.
    { ready: function() { return settled() && !panel.prefs.busy && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      panel.openSettings()
    } },
    { ready: function() { return panel.editingSettings && trustToggles().some(function(t) { return t.label === "beta" && t.checked }) }, run: function(service) {
      trustToggles().find(function(t) { return t.label === "beta" }).clicked()
      check(panel.prefs.saving && panel.prefs.waiting.length === 1, "the removal is queued behind the prompt save")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy && panel.trustSave === null }, run: function(service) {
      check(!panel.prefs.canRetry && panel.prefs.error === "", "Retry cannot restore beta after Settings removed it")
      check(labels(service.untrustedPullable) === '["beta"]' && idle(), "beta stays untrusted after removal")
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
    } },
    // A successful final removal supersedes an earlier save that kept beta.
    { ready: function() { return !panel.editingSettings && settled() && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      panel.requestPullAll()
      panel.acceptTrustPrompt()
      panel.openSettings()
      panel.setTrusted(approval("zeta"), false)
      check(panel.prefs.saving && panel.prefs.waiting.length === 1, "zeta's removal waits for the prompt save")
      gate.start("ok")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) {
      panel.setTrusted(approval("beta"), false)
      check(panel.prefs.waiting.length === 1, "beta's removal waits for zeta's save")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) { gate.start("ok") } },
    { ready: function() { return gate.done && !panel.prefs.busy && panel.trustSave === null }, run: function(service) {
      check(!panel.prefs.canRetry, "Settings cannot retry a superseded save that would restore beta")
      reflect({ trustedRepositories: shell.settingsTrust })
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
    } },
    { ready: function() { return !panel.editingSettings && Object.keys(panel.prefs.pending).length === 0 }, run: function(service) {
      reflect({ trustedRepositories: shell.savedTrust })
    } },
    // (m) The prompt's own save succeeds, a later save of the list fails:
    // the trust is saved and in effect, so Pull all pulls beta.
    { ready: function() { return settled() && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      panel.prefs.save("trustedRepositories", shell.settingsTrust.concat([approval("beta")]))
      check(panel.trustPromptSaving && panel.prefs.saving && panel.prefs.waiting.length === 1, "a later save of the list waits behind the prompt's")
      gate.start("ok")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) { gate.start("fail") } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.prefs.canRetry && panel.prefs.error !== "", "Settings can retry its failed removal of zeta while keeping the saved approval for beta")
      check(panel.trustPrompt !== null && panel.trustPromptSaving && panel.trustPromptError === "",
        "the later failure doesn't hide the saved trust: " + panel.trustPromptError)
      reflect({ trustedRepositories: shell.savedTrust.concat([approval("beta")]) })
    } },
    { ready: function() { return panel.trustPrompt === null && idle() && !Plugin.Service.busy }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository", "the saved trust pulled beta: " + service.actionStatus + " / " + service.operationError)
      // Retry the failed Settings edit after the prompt has finished. A
      // successful removal queued behind it must retire the older Retry.
      check(panel.trustSave === null && panel.prefs.retry(), "Settings can retry zeta's removal after the prompt closes")
      panel.setTrusted(approval("beta"), false)
      check(panel.prefs.saving && panel.prefs.waiting.length === 1, "beta's removal waits for the Settings retry")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && panel.prefs.saving && panel.prefs.waiting.length === 0 }, run: function(service) { gate.start("ok") } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(!panel.prefs.canRetry && panel.prefs.error === "", "a successful Settings removal retires the older Retry after the prompt closes")
      reflect({ trustedRepositories: shell.settingsTrust })
      change.start(shell.resetScript, ["@ROOT@/beta"])
    } },
    { ready: function() { return change.done }, run: function(service) {
      reflect({ trustedRepositories: shell.savedTrust })
      service.refresh()
    } },
    // (o) The save fails after the folders, or the repositories, changed
    // while it ran: the prompt closes and says why; it doesn't offer the
    // old answer again.
    { ready: function() { return settled() && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      service.operationErrors = []
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
      check(panel.trustPrompt !== null && panel.trustPromptSaving && panel.prefs.saving, "the prompt waits for its save")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustPrompt === null && service.operationError === shell.changedText && panel.trustSave === null,
        "after other folders the failed save closes the prompt: " + prompted() + " / " + service.operationError)
      check(!panel.prefs.canRetry && panel.prefs.error === "", "Settings cannot retry old trust after a folder change")
      service.operationErrors = []
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
    } },
    { ready: function() { return settled() && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && panel.prefs.saving, "the prompt waits for its save")
      change.start(shell.resetScript, ["@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta","zeta"]' }, run: function(service) {
      check(panel.trustPrompt !== null && panel.trustPromptSaving, "the prompt still waits for its save")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustPrompt === null && service.operationError === shell.changedText && panel.trustSave === null,
        "after other repositories the failed save closes the prompt: " + prompted() + " / " + service.operationError)
      check(!panel.prefs.canRetry && panel.prefs.error === "", "Settings cannot retry old trust after a repository change")
      // The paths and identities still match both pull targets. A different
      // checkout's saved identity for zeta makes it newly untrusted.
      service.operationErrors = []
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "beta alone needs approval")
      named(view(), "githubTrustPromptTrust").clicked()
      reflect({ trustedRepositories: shell.savedTrust.map(function(entry) {
        return entry.path === "@ROOT@/zeta" ? {path: entry.path, identity: "3:3:3|4:4:4"} : entry
      }) })
    } },
    { ready: function() { return settled() && labels(Plugin.Service.untrustedPullable) === '["beta","zeta"]' }, run: function(service) {
      check(labels(service.pullableRepos) === '["beta","zeta"]' && panel.trustPromptSaving, "the same pull targets still await the save")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustPrompt === null && service.operationError === shell.changedText,
        "changed approval identities close the failed prompt: " + prompted() + " / " + service.operationError)
      check(!panel.prefs.canRetry, "Settings cannot retry trust after the approval identities change")
      reflect({ trustedRepositories: shell.savedTrust })
      service.operationErrors = []
      change.start('git -C "$1" reset -q --hard origin/main', ["@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    // (l) The legacy migration's save of the list (its first complete scan)
    // lands while Trust and pull's save waits behind a held CLI save: it
    // keeps beta. The saves after the held one are inline.
    { ready: function() { return !panel.prefs.busy }, run: function(service) {
      panel.prefs.reflectTimeoutMs = 300
      reflect({ trustRepositoryConfig: true, trustedRepositories: shell.savedTrust })
      service.refresh()
    } },
    { ready: function() { return settled() && Plugin.Service.legacyTrustAll && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      panel.prefs.reflectTimeoutMs = 10000
      panel.prefs.save("trustedRepositories", shell.settingsTrust)
      check(panel.prefs.saving, "a CLI save of the list runs")
      panel.bar.shell = shell.hostShell
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.trustPromptSaving && panel.prefs.waiting.length === 1, "Trust and pull's save waits")
      panel.legacyMigrated = false
      panel.migrateLegacyTrust()
      var queued = panel.prefs.waiting.filter(function(item) { return item.key === "trustedRepositories" })
      check(queued.length === 1 && queued[0].value.some(function(entry) { return entry.path === "@ROOT@/beta" && entry.identity === approval("beta").identity }),
        "the migration's save keeps the queued approval of beta: " + JSON.stringify(panel.prefs.waiting))
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !panel.prefs.busy }, run: function(service) {
      check(panel.trustPrompt !== null && panel.trustPromptSaving, "the prompt's trust is saved; it waits for the trust in effect")
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle() && service.operationError === shell.savedText, "Esc says the trust is saved: " + service.operationError)
      panel.bar.shell = null
      panel.prefs.reflectTimeoutMs = 300
      reflect({ trustRepositoryConfig: false })
    } },
    // A save through the CLI that outlasts reflectTimeoutMs: Pull all waits
    // for it, Esc still cancels, and its failure shows.
    { ready: function() { return settled() && !Plugin.Service.legacyTrustAll && !panel.prefs.busy && Object.keys(panel.prefs.pending).length === 0 && labels(Plugin.Service.untrustedPullable) === '["beta"]' }, run: function(service) {
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.prefs.saving && panel.trustPromptSaving && idle(), "the CLI save runs; Pull all waits")
      shell.saveStarted = Date.now()
    } },
    { ready: function() { return Date.now() - shell.saveStarted > 1200 }, run: function(service) {
      check(panel.prefs.saving && panel.trustPromptSaving && prompted() === '["beta"]' && idle(),
        "past reflectTimeoutMs the save still runs and nothing pulls: " + prompted())
      // Esc works while it saves.
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle(), "Esc closes the prompt while it saves")
      // P asks nothing more until that save ends.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle(), "P waits for the save still running")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.saving }, run: function(service) {
      check(service.operationError === "Couldn't save the setting.", "the failed save shows on the warning line: " + service.operationError)
      check(!panel.prefs.canRetry && panel.prefs.error === "", "Settings cannot retry old trust after Esc during the save")
      panel.close()
      panel.open()
    } },
    { ready: function() { return panel.popup.open && keysIn(view()) && settled() }, run: function(service) {
      check(panel.trustPrompt === null && idle(), "no stale prompt after the failed save")
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(prompted() === '["beta"]', "P asks again: " + prompted())
      named(view(), "githubTrustPromptTrust").clicked()
      check(panel.prefs.saving && panel.trustPromptSaving, "the second save runs")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !panel.prefs.saving }, run: function(service) {
      // A failure while the prompt shows stays in it, and it can be answered again.
      check(panel.trustPrompt !== null && !panel.trustPromptSaving && panel.trustPromptError === "Couldn't save the setting." && idle(),
        "the prompt shows the failed save: " + panel.trustPromptError)
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null, "Esc closes it")
      check(!panel.prefs.canRetry && panel.prefs.error === "", "Settings cannot retry old trust after Esc after the failure")
      change.start(shell.resetScript + ' && git -C "$2" reset -q --hard HEAD~2', ["@ROOT@/alpha", "@ROOT@/delta"])
    } },
    // (n) Repositories that can't be trusted (a status without their
    // identity, as without a birth time): the prompt names them apart, and
    // with no prompt the warning line counts them.
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && !panel.prefs.busy && labels(Plugin.Service.pullableRepos) === '["alpha","beta","delta"]' }, run: function(service) {
      service.operationErrors = []
      withoutIdentity(["delta"])
      check(labels(service.unapprovablePullable) === '["delta"]' && labels(service.untrustedPullable) === '["beta"]', "delta has no identity")
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      var section = named(view(), "githubTrustPromptUnapprovable")
      check(prompted() === '["beta"]' && labels(panel.trustPromptUnapprovable) === '["delta"]' && !!section && section.visible
        && section.text === "1 repository can't be trusted, so Pull all won't pull it", "the prompt names delta apart: " + (section ? section.text : "none"))
      check(JSON.stringify(shown("githubTrustPromptUnapprovableList")) === JSON.stringify([["delta", "@ROOT@/delta"]]),
        "the second list shows delta: " + JSON.stringify(shown("githubTrustPromptUnapprovableList")))
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      // beta without an identity too: no prompt, Pull all starts at once.
      withoutIdentity(["beta", "delta"])
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && service.pullingAll, "no prompt for repositories that can't be trusted")
    } },
    { ready: function() { return idle() && !Plugin.Service.busy }, run: function(service) {
      check(service.actionStatus === "Pulled 1 repository" && service.operationError === "2 repositories can't be trusted, so Pull all didn't pull them; pull each from its row.",
        "the warning line counts them: " + service.actionStatus + " / " + service.operationError)
    } }
  ]
  // The names and paths a prompt list shows, as drawn.
  function shown(name) {
    var list = named(view(), name)
    if (!list) return []
    return collect(list, function(i) { return i.modelData !== undefined && i.visible && i.children.length === 2 }).map(function(row) {
      return [row.children[0].text, row.children[1].text]
    })
  }
  // The status shown, with no identity for `names`.
  function withoutIdentity(names) {
    var status = JSON.parse(JSON.stringify(Plugin.Service.status))
    status.repos.forEach(function(repo) { if (names.indexOf(repo.label) >= 0) repo.identity = "" })
    Plugin.Service.applyStatus(JSON.stringify(status), Plugin.Service.statusTrust)
  }
  QtObject {
    id: step
    property int n: 0
    function next() {
      if (n >= shell.steps.length) { shell.finish(); return }
      wait.waitFor(shell.steps[n].ready, 30000, run, "step " + n + " ready")
    }
    function run() {
      shell.steps[n].run(Plugin.Service)
      n++
      next()
    }
  }
  Timer { interval: 150000; running: true; onTriggered: { check(false, "timed out"); shell.finish() } }
}
"""


def git(cwd, *args):
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
    )


def head(cwd):
    return subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


ROOT = Path(tempfile.mkdtemp(prefix="foamy-github-trustprompt-"))
atexit.register(shutil.rmtree, ROOT, True)
REMOTE = ROOT.parent / (ROOT.name + "-remote.git")
atexit.register(shutil.rmtree, REMOTE, True)
MARKS = ROOT.parent / (ROOT.name + "-marks")
atexit.register(shutil.rmtree, MARKS, True)
git(ROOT.parent, "init", "-q", "--bare", "-b", "main", str(REMOTE))
seed = ROOT.parent / (ROOT.name + "-seed")
atexit.register(shutil.rmtree, seed, True)
git(ROOT.parent, "clone", "-q", str(REMOTE), str(seed))
git(seed, "checkout", "-q", "-b", "main")
(seed / "a.txt").write_text("one\n")
git(seed, "add", "a.txt")
git(seed, "commit", "-q", "-m", "one")
git(seed, "push", "-q", "-u", "origin", "main")
MARKS.mkdir()
NAMES = ("alpha", "beta", "delta", "eta", "gamma", "zeta")
clones = {name: ROOT / name for name in NAMES}
for clone in clones.values():
    git(ROOT, "clone", "-q", str(REMOTE), str(clone))
for text in ("two", "three"):
    (seed / "a.txt").write_text(text + "\n")
    git(seed, "commit", "-q", "-am", text)
git(seed, "push", "-q")
remote_head = head(seed)
for name, clone in clones.items():
    git(clone, "fetch", "-q")
    if name == "zeta":
        git(clone, "merge", "-q", "--ff-only", "origin/main")
    # Each run of the hook adds a line: a trusted pull runs it.
    hook = clone / ".git/hooks/post-merge"
    hook.write_text(f"#!/bin/sh\necho ran >> '{MARKS}/{name}'\n")
    hook.chmod(0o755)
HELPER = PLUGIN / "bin" / platform.machine() / "foamy-github-helper"


def identity(path):
    return subprocess.run(
        [str(HELPER), "identity", str(path)], capture_output=True, text=True, check=True
    ).stdout.strip()


PATHS = {name: os.path.realpath(clone) for name, clone in clones.items()}
IDENTITIES = {PATHS[name]: identity(clone) for name, clone in clones.items()}
if not all(IDENTITIES.values()):
    sys.exit("runtime-trustprompt: no repository identity (bubblewrap is needed to trust a repository)")
# The host's CLI save (omarchy-shell shell setBarWidget, for a list) waits
# until the test writes its answer to GATE: "ok" or "fail".
GATE = ROOT.parent / (ROOT.name + "-gate")
atexit.register(lambda: GATE.unlink(missing_ok=True))
SAVE_GATE = f"""#!/bin/sh
i=0
while [ ! -s '{GATE}' ] && [ $i -lt 400 ]; do sleep 0.05; i=$((i + 1)); done
answer=$(cat '{GATE}' 2>/dev/null)
rm -f '{GATE}'
[ "$answer" = ok ] && echo ok && exit 0
echo "save refused" >&2
exit 1
"""
# alpha's approval, and one for a checkout that no longer exists.
TRUSTED = [
    {"path": PATHS["alpha"], "identity": IDENTITIES[PATHS["alpha"]]},
    {"path": os.path.realpath(ROOT) + "/gone", "identity": "1:1:1|2:2:2"},
]

shell = (
    SHELL.replace("@TRUSTED@", json.dumps(TRUSTED))
    .replace("@IDENTITIES@", json.dumps(IDENTITIES))
    .replace("@ROOT@", os.path.realpath(ROOT))
    .replace("@GATE@", str(GATE))
)
for name in NAMES:
    shell = shell.replace(f"@{name.upper()}@", PATHS[name])

status = 0
for host in harness.available_hosts(what="runtime-trustprompt"):
    for mode in ("false", "true"):  # timed polling, then live monitoring
        what = f"{host} ({'live monitoring' if mode == 'true' else 'polling'})"
        # Each run starts from the same state.
        for name, clone in clones.items():
            git(clone, "reset", "-q", "--hard", "origin/main" if name == "zeta" else remote_head + "~2")
        (clones["gamma"] / "changed.txt").unlink(missing_ok=True)
        for mark in MARKS.iterdir():
            mark.unlink()
        run = harness.Run(
            host,
            shell.replace("@INOTIFY@", mode),
            plugin=PLUGIN,
            prefix=f"foamy-github-trustprompt-{host}-",
            fakebin={"omarchy-shell": SAVE_GATE},
        )
        run.run(timeout=180)
        hooks = {name: len((MARKS / name).read_text().splitlines()) if (MARKS / name).exists() else 0 for name in NAMES}
        # alpha by Skip and with beta and delta that can't be trusted; beta,
        # delta, eta and zeta by Trust and pull, beta again without a prompt,
        # under the legacy switch, after the failed Settings save and after
        # the failed later save; gamma never.
        expected = {"alpha": 2, "beta": 5, "delta": 1, "eta": 1, "gamma": 0, "zeta": 1}
        if hooks != expected:
            run.ok = False
            print(f"hook runs {hooks}, expected {expected}")
        behind = sorted(name for name, clone in clones.items() if head(clone) != remote_head)
        if behind != ["beta", "delta", "gamma"]:
            run.ok = False
            print(f"clones behind at the end: {behind}, expected beta, delta and gamma")
        if run.host_commands():
            run.ok = False
            print("host commands ran:", *run.host_commands(), sep="\n  ")
        warnings = [
            line
            for line in run.log.splitlines()
            if "WARN" in line and "/plugin/" in line and "/plugin/kit/" not in line
        ]
        if warnings:
            run.ok = False
            print("\n".join(warnings))
        if run.ok:
            print(f"{what}: trust prompt passed")
            run.cleanup()
        else:
            status = 1
            print(f"{what}: trust prompt FAILED; log at {run.base}/qs.log")
            print("\n".join(run.failures() or run.log.splitlines()[-30:]))
sys.exit(status)
