#!/usr/bin/env python3
"""Pull all's trust prompt, end to end: the real Panel.qml and Service in an
isolated offscreen Quickshell (foamy-kit's harness) over local Git
repositories, driven with the keys the host sends. It runs twice: with
timed polling and with live monitoring (the helper's watcher).

  python3 tests/runtime-trustprompt.py

The first launch imports a matching legacy pin and rejects a mismatched
pin. Local Git hooks and commit IDs record the result of each pull. A gate
around the real trust-store helper holds individual updates so the prompt
can be cancelled, the targets changed or another save attempted. Two panels
also share this gate while the panel that requested a write is destroyed. A fresh
shell then opens the same machine-local store with different legacy data.
Requires ~/GitHub/Personal/foamy-kit (or FOAMY_KIT), the bundled native
helper and an Omarchy 4.5 host (or FOAMY_HOST_45)."""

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
  property Item peer: null
  property int pulls: 0
  readonly property string scene: "@SCENE@"
  property int checks: 0
  property int savedBefore: 0
  readonly property var store: Plugin.Service.localTrust
  readonly property bool restarted: @RESTART@
  readonly property var identities: @IDENTITIES@
  readonly property string changedText: "The repositories changed, so Pull all didn't start. Try Pull all again."
  readonly property string savedChangedText: "Trust saved, but the repositories changed, so Pull all didn't start. Try Pull all again."
  function check(ok, what) { checks++; if (!ok) console.log("FOAMY FAIL " + what) }
  function collect(item, test) {
    var found = test(item) ? [item] : []
    for (var i = 0; i < item.children.length; i++) found = found.concat(collect(item.children[i], test))
    return found
  }
  function named(item, name) { return collect(item, function(i) { return i.objectName === name })[0] }
  function trustGlyph() {
    return collect(named(view(), "githubTrustPromptTrust"), function(i) { return i.visible && i.strokeWidth !== undefined })[0]
  }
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
  function trustKey(list) { return JSON.stringify((list || []).map(function(entry) { return entry.path + "=" + entry.identity }).sort()) }
  function approval(name) { return { path: "@ROOT@/" + name, identity: identities["@ROOT@/" + name] } }
  function hasPins(names) { return trustKey(store.entries) === trustKey(names.map(approval)) }
  function openPrompt() { ev.keyClick(Qt.Key_P, Qt.NoModifier, -1) }
  function grant() { named(view(), "githubTrustPromptTrust").clicked() }
  function toggle(name) { return trustToggles().find(function(t) { return t.label === name }) }
  // What the host's inline save would hand the panel back.
  function reflect(changes) { panel.settings = Object.assign({}, panel.settings, changes) }
  // The rows of Settings → Trusted repositories, the page openTrust() shows.
  function trustToggles() { return collect(view(), function(i) { return i.objectName === "githubTrustRow" && i.visible }) }
  function openTrust() { panel.openSettings(); view().openTrustPage() }
  function finish() {
    if (panel && !restarted)
      check(panel.bar.saved.length === savedBefore, "trust actions must not write to shared preferences")
    console.log("FOAMY CHECKS " + checks); console.log("FOAMY DONE"); Qt.quit()
  }

  // No Pull all starts before the status shown was scanned with the trust
  // in effect (with live monitoring, the watcher restarts on a trust change).
  Connections {
    target: Plugin.Service
    function onPullingAllChanged() {
      if (!Plugin.Service.pullingAll) return
      shell.pulls++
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
  // Release one update through the helper wrapper.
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

  FileView { id: updates; path: "@GATE@.updates"; blockLoading: true; printErrors: false }
  function updateCount() { updates.reload(); return String(updates.text() || "").trim().split("\n").filter(Boolean).length }
  function newPanel(settings) {
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    if (component.status !== Component.Ready) { check(false, "load " + component.errorString()); Qt.quit(); return null }
    var bar = barComponent.createObject(shell, { moduleName: "foamy.github" })
    return component.createObject(host, { bar: bar, x: 1500, y: 0, width: 40, height: 34, settings: settings })
  }
  Component.onCompleted: {
    if (!store) { check(false, "Service has no machine-local trust store"); Qt.callLater(finish); return }
    if (!restarted) store.commandOverride = ["trust-store-gate"]
    panel = newPanel({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }], inotifyEnabled: @INOTIFY@,
      refreshIntervalSec: 0, fetchIntervalSec: 86400, trustRepositoryConfig: true,
      trustedRepositories: restarted ? [approval("beta")] : [approval("alpha"), {path: "@ROOT@/beta", identity: approval("alpha").identity}] })
    panel.open()
    step.next()
  }

  FoamyWait { id: wait }
  // Each step: when it may run, and what it does.
  readonly property var steps: scene !== "" ? ownerSteps : restarted ? restartSteps : firstSteps
  // Both real panels use one store. Hold the first write through the loss of its owner.
  readonly property var ownerSteps: [
    { ready: function() { return store.ready && !store.busy && settled() && Plugin.Service.untrustedPullable.length === 4 }, run: function() {
      peer = newPanel(panel.settings)
      if (scene === "grant") {
        panel.requestPullAll()
        peer.requestPullAll()
        peer.acceptTrustPrompt()
      } else {
        peer.setTrusted(approval("beta"), true)
      }
    } },
    { ready: function() { return updateCount() === 1 }, run: function() {
      if (scene === "grant") gate.start("fail")
    } },
    { ready: function() { return scene !== "grant" || (gate.done && !store.busy && settled()) }, run: function() {
      if (scene === "grant") {
        check(peer.trustPromptError !== "" && panel.trustPrompt !== null && panel.trustPromptError === "",
          "a failed grant and reread report only to the panel that accepted")
        peer.acceptTrustPrompt()
      }
    } },
    { ready: function() { return updateCount() === (scene === "grant" ? 2 : 1) }, run: function() {
      panel.setTrusted(approval("alpha"), false)
      store.reload()
      peer.destroy()
    } },
    { ready: function() { return peer === null }, run: function() { gate.start(scene === "grant" ? "ok" : "fail") } },
    { ready: function() { return gate.done && updateCount() === (scene === "grant" ? 3 : 2) }, run: function() { gate.start("ok") } },
    { ready: function() { return gate.done && !store.busy && settled() }, run: function(service) {
      check(hasPins(scene === "grant" ? ["beta", "delta", "eta", "gamma"] : []), "the surviving panel revoked alpha")
      check(pulls === 0 && panel.settingsError === "" && service.operationError === "", "only the living owner gets its own result")
    } }
  ]
  readonly property var restartSteps: [
    { ready: function() { return store.ready && settled() && Plugin.Service.repos.length === 6 && keysIn(view()) }, run: function(service) {
      check(service.statusTrust !== "*", "restart granted global status trust")
      check(hasPins(["alpha", "delta", "eta", "zeta"]), "restart preserves grants and beta's revocation: " + JSON.stringify(store.entries))
      openPrompt()
      check(prompted() === '["beta"]' && idle(), "legacy beta and global trust still require a prompt after restart: " + prompted())
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
    } }
  ]
  readonly property var firstSteps: [
    { ready: function() { return store.ready && (!@INOTIFY@ || Plugin.Service.monitoring) && Plugin.Service.repos.length === 6 && settled() && view() !== null && keysIn(view()) }, run: function(service) {
      check(service.statusTrust !== "*", "the legacy switch granted global status trust")
      check(hasPins(["alpha"]), "only the matching local legacy pin is imported: " + JSON.stringify(store.entries))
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
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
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
      check(hasPins(["alpha"]) && !store.busy && panel.bar.saved.length === shell.savedBefore, "Skip saves nothing")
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
      var trust = named(view(), "githubTrustPromptTrust")
      check(trustGlyph().name === "check", "Trust and pull shows its checkmark before saving")
      ev.mouseClick(trust, trust.width / 2, trust.height / 2, Qt.LeftButton, Qt.NoModifier, -1)
      check(trustGlyph().name === "refresh-cw", "Trust and pull shows the loading indicator while saving")
      check(store.busy && panel.trustPromptSaving && idle(), "Pull all waits for the local write")
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && panel.trustPrompt === null && (Plugin.Service.operationError !== "" || pulls > 1) }, run: function(service) {
      check(hasPins(["alpha","beta","delta","eta","zeta"]), "Trust and pull saved exactly the displayed identities")
      check(service.operationError === shell.savedChangedText && idle() && pulls === 1 && service.actionStatus === "",
        "A -> B -> A during the grant cancels this pull: pulls=" + pulls + ", result=" + service.operationError)
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
      change.start('mv "$1" "$2"', ["@ROOT@/zeta", "@PARK@/zeta"])
    } },
    // The grant starts a status scan. Wait for it before requesting a scan of the moved checkout.
    { ready: function() { return change.done && settled() }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && Plugin.Service.repos.length === 5 }, run: function(service) { openTrust() } },
    { ready: function() { return panel.editingSettings && trustToggles().length === 5 }, run: function(service) {
      var toggles = trustToggles()
      check(JSON.stringify(toggles.map(function(t) { return t.label })) === '["alpha","beta","delta","eta","zeta"]'
        && toggles.every(function(t) { return t.checked && t.enabled }), "Settings lists all local pins")
      check(toggle("zeta").description === "@ROOT@/zeta · not found", "a missing checkout can still be revoked")
      toggle("beta").clicked()
      check(store.busy, "the Settings removal waits for the helper")
      // A second full-list save cannot replace the active edit.
      var rejected = false
      store.save(store.entries, [], shell, function(ok, message) { rejected = !ok && !!message })
      check(rejected && store.error === "", "the concurrent whole-list save was refused")
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && !toggle("beta") }, run: function(service) {
      check(hasPins(["alpha","delta","eta","zeta"]), "only the first removal took effect")
      toggle("zeta").clicked()
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && !toggle("zeta") }, run: function(service) {
      check(hasPins(["alpha","delta","eta"]), "the explicit second removal revoked the missing checkout")
      panel.closeSettings()
      change.start('mv "$1" "$2"', ["@PARK@/zeta", "@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return !panel.editingSettings && settled() && labels(Plugin.Service.untrustedPullable) === '["beta","zeta"]' }, run: function(service) {
      // A synced legacy grant arriving after initialization has no authority.
      reflect({ trustedRepositories: [approval("beta"), approval("zeta")], trustRepositoryConfig: true })
      openPrompt()
      check(prompted() === '["beta","zeta"]' && idle(), "both revoked checkouts still need approval: " + prompted())
      panel.setTrusted(approval("alpha"), false)
      check(store.busy, "a Settings write is active when the user answers the prompt")
      grant()
      check(!panel.trustPromptSaving && panel.trustPromptError !== "" && idle(), "the prompt reports a busy writer")
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !store.busy }, run: function(service) {
      check(hasPins(["alpha","delta","eta"]) && prompted() === '["beta","zeta"]', "failed Settings write preserved all pins")
      grant()
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !store.busy && !panel.trustPromptSaving }, run: function(service) {
      check(prompted() === '["beta","zeta"]' && panel.trustPromptError !== "" && idle() && hasPins(["alpha","delta","eta"]),
        "a failed grant leaves the prompt open and both checkouts untrusted: " + panel.trustPromptError)
    } },
    // (b) Tab and Return answer Trust and pull.
    { ready: function() { return panel.trustPrompt !== null && !panel.trustPromptSaving }, run: function(service) {
      var trust = named(view(), "githubTrustPromptTrust")
      check(trustGlyph().name === "check" && trustGlyph().rotation === 0, "failed trust write restores the upright checkmark for retry")
      for (var i = 0; i < 6 && !keysIn(trust); i++) ev.keyClick(Qt.Key_Tab, Qt.NoModifier, -1)
      check(keysIn(trust), "Tab reaches Trust and pull")
      ev.keyClick(Qt.Key_Return, Qt.NoModifier, -1)
      check(store.busy && panel.trustPromptSaving && idle(), "Return retries the failed grant")
      gate.start("ok")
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
    { ready: function() { return change.done && settled() }, run: function(service) { openTrust() } },
    { ready: function() { return panel.editingSettings && toggle("beta") }, run: function(service) {
      toggle("beta").clicked()
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && !toggle("beta") }, run: function(service) {
      panel.closeSettings()
      service.refresh()
    } },
    { ready: function() { return settled() && labels(Plugin.Service.untrustedPullable) === '["beta"]' && keysIn(view()) }, run: function(service) {
      openPrompt()
      grant()
      check(panel.trustPromptSaving && named(view(), "githubTrustPromptSavingNote").visible && idle(),
        "the prompt explains that closing it cancels the pull")
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle(), "Esc closes a pending grant")
      // Pull all again before the cancelled save ends: no new prompt and no
      // pull until the old save's result has been reported.
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle() && store.busy, "P waits for the cancelled save: " + prompted())
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !store.busy && Plugin.Service.operationError !== "" }, run: function(service) {
      check(panel.trustPrompt === null && idle() && hasPins(["alpha","delta","eta","zeta"]),
        "the cancelled grant failed without reopening the prompt: " + service.operationError)
      service.operationErrors = []
      // After the old save's result, P asks again.
      openPrompt()
      check(prompted() === '["beta"]' && panel.trustPromptError === "" && !panel.trustPromptSaving, "a new prompt opens after the failed save: " + prompted())
      grant()
      ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      ev.keyClick(Qt.Key_P, Qt.NoModifier, -1)
      check(panel.trustPrompt === null && idle() && store.busy, "P waits for the second cancelled save: " + prompted())
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && settled() && Plugin.Service.operationError !== "" }, run: function(service) {
      check(idle() && panel.trustPrompt === null && hasPins(["alpha","beta","delta","eta","zeta"])
        && service.operationError === "Trust saved; Pull all didn't start. Try Pull all again.",
        "Esc kept the successful grant and cancelled the pull: " + service.operationError)
      openTrust()
    } },
    { ready: function() { return panel.editingSettings && toggle("beta") }, run: function(service) {
      toggle("beta").clicked()
      gate.start("ok")
    } },
    { ready: function() { return gate.done && !store.busy && !toggle("beta") }, run: function(service) {
      panel.closeSettings()
      service.operationErrors = []
    } },
    { ready: function() { return settled() && labels(Plugin.Service.untrustedPullable) === '["beta"]' && keysIn(view()) }, run: function(service) {
      openPrompt()
      grant()
      change.start(shell.resetScript, ["@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta","zeta"]' }, run: function(service) {
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !store.busy && panel.trustPrompt === null }, run: function(service) {
      check(idle() && service.operationError === shell.changedText, "changed targets retire the failed prompt: " + service.operationError)
      change.start('git -C "$1" reset -q --hard origin/main', ["@ROOT@/zeta"])
    } },
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta"]' }, run: function(service) {
      openPrompt()
      check(prompted() === '["beta"]', "beta is still untrusted")
      grant()
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 1 }] })
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
      gate.start("fail")
    } },
    { ready: function() { return gate.done && !store.busy && panel.trustPrompt === null }, run: function(service) {
      check(idle() && service.operationError === shell.changedText, "changed folders retire the failed prompt: " + service.operationError)
      service.operationErrors = []
      reflect({ repositoryFolders: [{ path: "@ROOT@", depth: 2 }] })
      service.refresh()
    } },
    { ready: function() { return settled() && labels(Plugin.Service.pullableRepos) === '["beta"]' }, run: function(service) {
      openPrompt()
      grant()
      // Replace the checkout after the user consented, before the real helper sees the update.
      change.start('mv "$1" "$2" && mv "$3" "$1"', ["@ROOT@/beta", "@PARK@/original", "@PARK@/replacement"])
    } },
    { ready: function() { return change.done }, run: function(service) { gate.start("ok") } },
    { ready: function() { return gate.done && !store.busy && !panel.trustPromptSaving }, run: function(service) {
      check(hasPins(["alpha","delta","eta","zeta"]) && idle(), "replacement at the approved path did not gain trust")
      check(panel.trustPromptError !== "" || service.operationError !== "", "the replacement is reported")
      if (panel.trustPrompt !== null) ev.keyClick(Qt.Key_Escape, Qt.NoModifier, -1)
      change.start('mv "$1" "$3" && mv "$2" "$1" && git -C "$4" reset -q --hard HEAD~2 && git -C "$5" reset -q --hard HEAD~2',
        ["@ROOT@/beta", "@PARK@/original", "@PARK@/replacement", "@ROOT@/alpha", "@ROOT@/delta"])
    } },
    // (n) Repositories that can't be trusted (a status without their
    // identity, as without a birth time): the prompt names them apart, and
    // with no prompt the warning line counts them.
    { ready: function() { return change.done }, run: function(service) { service.refresh() } },
    { ready: function() { return settled() && !store.busy && labels(Plugin.Service.pullableRepos) === '["alpha","beta","delta"]' }, run: function(service) {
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
    function run(ok) {
      if (!ok) { shell.finish(); return }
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
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
        },
    )


def head(cwd):
    return subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


FIXTURE = Path(tempfile.mkdtemp(prefix="foamy-github-trustprompt-", dir="/tmp"))
atexit.register(shutil.rmtree, FIXTURE, True)
ROOT = FIXTURE / "repos"
ROOT.mkdir()
PARK = FIXTURE / "park"
PARK.mkdir()
REMOTE = FIXTURE / "remote.git"
MARKS = FIXTURE / "marks"
git(ROOT.parent, "init", "-q", "--bare", "-b", "main", str(REMOTE))
seed = FIXTURE / "seed"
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
replacement = PARK / "replacement"
git(PARK, "clone", "-q", str(REMOTE), str(replacement))
git(replacement, "reset", "-q", "--hard", remote_head + "~2")
hook = replacement / ".git/hooks/post-merge"
hook.write_text(f"#!/bin/sh\necho ran >> '{MARKS}/replacement'\n")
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
# First launches gate update requests only. Even on the healthy path the
# native helper validates the actual request, checks identities and writes.
SAVE_GATE = r"""#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time
from pathlib import Path

data = sys.stdin.buffer.read()
if json.loads(data)["op"] == "update":
    gate = Path(os.environ["TRUST_TEST_GATE"])
    with gate.with_suffix(".updates").open("a") as log:
        print("update", file=log)
    deadline = time.monotonic() + 15
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not gate.exists():
        sys.exit("no answer to the held trust update")
    answer = gate.read_text()
    gate.unlink()
    if answer != "ok":
        sys.exit("test store refused the update")
sys.exit(subprocess.run([os.environ["TRUST_TEST_HELPER"], "trust-store"], input=data).returncode)
"""


def run_shell(host, mode, mode_dir, restarted, scene=""):
    gate = mode_dir / "gate"
    shell = (
        SHELL.replace("@IDENTITIES@", json.dumps(IDENTITIES))
        .replace("@ROOT@", str(ROOT.resolve()))
        .replace("@PARK@", str(PARK))
        .replace("@GATE@", str(gate))
        .replace("@INOTIFY@", mode)
        .replace("@SCENE@", scene)
        .replace("@RESTART@", "true" if restarted else "false")
    )
    run = harness.Run(
        host,
        shell,
        plugin=PLUGIN,
        prefix="foamy-github-trustprompt-",
        fakebin={"trust-store-gate": SAVE_GATE},
    )
    # Keep the simulated host's theme in the shared temporary state home.
    shutil.copytree(Path(run.env["XDG_STATE_HOME"]) / "omarchy", mode_dir / "omarchy", dirs_exist_ok=True)
    run.env.update(
        XDG_STATE_HOME=str(mode_dir),
        TRUST_TEST_GATE=str(gate),
        TRUST_TEST_HELPER=str(HELPER),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="file",
    )
    run.run(timeout=180)
    if run.host_commands():
        run.ok = False
        print("host commands ran:", *run.host_commands(), sep="\n  ")
    warnings = [
        line for line in run.log.splitlines() if "WARN" in line and "/plugin/" in line and "/plugin/kit/" not in line
    ]
    if warnings:
        run.ok = False
        print("\n".join(warnings))
    if run.ok:
        run.cleanup()
    else:
        print(f"trust prompt FAILED; log at {run.base}/qs.log")
        print("\n".join(run.failures() or run.log.splitlines()[-30:]))
    return run.ok


def reset_clones():
    for name, clone in clones.items():
        git(clone, "reset", "-q", "--hard", "origin/main" if name == "zeta" else remote_head + "~2")
    (clones["gamma"] / "changed.txt").unlink(missing_ok=True)
    for mark in MARKS.iterdir():
        mark.unlink()


status = 0
for host in harness.available_hosts(what="runtime-trustprompt"):
    for scene in ("grant", "settings"):
        reset_clones()
        state = FIXTURE / f"state-{host}-{scene}"
        state.mkdir(mode=0o700)
        if not run_shell(host, "false", state, False, scene):
            status = 1
            continue
        pins = json.loads((state / "foamy-github/trusted-repositories.json").read_text())
        paths = {row["path"]: row["identity"] for row in pins}
        kept = ("beta", "delta", "eta", "gamma") if scene == "grant" else ()
        if paths != {PATHS[name]: IDENTITIES[PATHS[name]] for name in kept}:
            sys.exit(f"{host} {scene}: queued revocation did not reach disk")
        print(f"{host}: destroyed {scene} owner and surviving panel's revocation passed")
    for mode in ("false", "true"):
        what = f"{host} ({'live monitoring' if mode == 'true' else 'polling'})"
        mode_dir = FIXTURE / f"state-{host}-{mode}"
        mode_dir.mkdir(mode=0o700)
        reset_clones()
        if not run_shell(host, mode, mode_dir, False):
            sys.exit(f"{what}: first launch failed")
        if not (mode_dir / "foamy-github/trusted-repositories.json").is_file():
            sys.exit(f"{what}: the machine-local store was not created")
        if not run_shell(host, mode, mode_dir, True):
            sys.exit(f"{what}: restart failed")
        hooks = {mark.name: len(mark.read_text().splitlines()) for mark in MARKS.iterdir()}
        expected = {"alpha": 2, "beta": 2, "delta": 1, "eta": 1, "zeta": 1}
        if hooks != expected:
            status = 1
            print(f"{what}: hook runs {hooks}, expected {expected}")
        behind = sorted(name for name, clone in clones.items() if head(clone) != remote_head)
        if behind != ["beta", "delta", "gamma"] or head(replacement) == remote_head:
            status = 1
            print(
                f"{what}: expected beta, delta, gamma and the replacement behind; found {behind}, replacement {head(replacement)}"
            )
        updates = (mode_dir / "gate.updates").read_text().splitlines()
        if len(updates) != 13:
            status = 1
            print(f"{what}: expected 13 explicit updates across grants, refusals and removals; got {len(updates)}")
        if not status:
            print(f"{what}: trust prompt and restart passed")
sys.exit(status)
