#!/usr/bin/env python3
"""Invalid stored lists, end to end: the real Panel.qml and Service in an
isolated offscreen Quickshell (foamy-kit's harness) with the real helper
over no folders.

  python3 tests/runtime-stored.py

An invalid folder list locks its editor until shell.json is repaired. A
malformed local trust file remains intact through a denied edit; after it
is repaired, the panel uses local approvals even with invalid shared trust
settings. Temp HOME; no network. Requires foamy-kit (or FOAMY_KIT).

Runs on Omarchy 4.5: the installed /usr/share/omarchy/shell, or the tree in
FOAMY_HOST_45."""

import json
import os
import sys
from pathlib import Path

KIT = Path(os.environ.get("FOAMY_KIT", Path.home() / "GitHub/Personal/foamy-kit"))
sys.path.insert(0, str(KIT / "preview"))
import harness  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
FOLDERS = "The repository folders saved in shell.json aren't valid, so no folders are checked. Fix them in shell.json."
CORRUPT = "invalid local trust file"

SHELL = r"""
import QtQuick
import Quickshell
import Quickshell.Io
import "harness"
import "plugin" as Plugin

ShellRoot {
  id: shell
  property var panel: null
  property int checks: 0
  readonly property var service: Plugin.Service
  function check(ok, what) { checks++; if (!ok) console.log("FOAMY FAIL " + what) }
  function collect(item, test) {
    var found = item && test(item) ? [item] : []
    var kids = item ? item.children || [] : []
    for (var i = 0; i < kids.length; i++) found = found.concat(collect(kids[i], test))
    return found
  }
  function savedKeys() {
    var keys = {}
    panel.bar.saved.forEach(function(entry) {
      Object.keys(entry.settings || {}).forEach(function(key) { keys[key] = (keys[key] || []).concat([entry.settings[key]]) })
    })
    return keys
  }
  function settingsWith(folders, trusted) {
    return { repositoryFolders: folders, inotifyEnabled: false, refreshIntervalSec: 0, fetchIntervalSec: 86400,
             trustRepositoryConfig: true, trustedRepositories: trusted }
  }

  FloatingWindow {
    implicitWidth: 1920; implicitHeight: 1080
    ScreenSim {}
    Item { id: host; width: 1920; height: 1080 }
  }
  Component { id: barComponent; MockBar { barSize: 34 } }
  FoamyWait { id: wait }

  readonly property string foldersText: @FOLDERS@
  FileView {
    id: trustFile
    path: Quickshell.env("XDG_STATE_HOME") + "/foamy-github/trusted-repositories.json"
    blockLoading: true
    printErrors: false
  }
  function trustText() { trustFile.reload(); return trustFile.text() }

  Component.onCompleted: {
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    if (component.status !== Component.Ready) { console.log("FOAMY FAIL load " + component.errorString()); Qt.quit(); return }
    panel = component.createObject(host, { bar: barComponent.createObject(shell, { moduleName: "foamy.github" }),
                                           x: 1500, y: 0, width: 40, height: 34 })
    panel.settings = settingsWith([{ path: "relative", depth: 2 }], [{ path: "relative", identity: "x" }])
    wait.waitFor(function() { return service.lastChecked > 0 && !service.refreshing }, 15000, stepFolders, "the first scan")
  }

  function stepFolders() {
    check(panel.pageError === foldersText, "the invalid folder list is named: " + panel.pageError)
    check(service.folderArguments === "[]", "an invalid folder list checks no folders")
    check(service.helperArguments().indexOf("--trust-repository-config") < 0,
      "a shared global switch must never grant blanket trust to the helper")
    panel.openSettings()
    wait.waitFor(function() { return panel.popup.bodyItem !== null && panel.editingSettings }, 10000, function() {
      var add = collect(panel.popup.bodyItem, function(item) { return item.iconName === "plus" && item.actionEnabled !== undefined })
      check(add.length === 1 && add[0].actionEnabled === false, "Add folder is off while the folder list is invalid")
      panel.saveFolders([{ path: "~/GitHub", depth: 2 }])
      check(!(savedKeys().repositoryFolders || []).some(function(value) { return JSON.stringify(value).indexOf("~/GitHub") >= 0 }),
        "no folder list is saved over the invalid one")
      check(panel.pageError === foldersText, "a folder edit says why it wasn't saved: " + panel.pageError)
      panel.settingsError = ""
      panel.settings = settingsWith([], [{ path: "relative", identity: "x" }])
      wait.waitFor(function() {
        return service.localTrust.error !== "" && panel.pageError !== "" && panel.pageError !== foldersText
      }, 10000, stepTrust, "Settings reports the invalid local trust file")
    }, "settings open")
  }

  function stepTrust() {
    var add = collect(panel.popup.bodyItem, function(item) { return item.iconName === "plus" && item.actionEnabled !== undefined })
    check(add.length === 1 && add[0].actionEnabled === true, "Add folder is on again with a valid folder list")
    check(!service.localTrust.ready && service.trustedRepositories.length === 0,
      "an unreadable local list grants no trust, including with the legacy global switch on")
    panel.setTrusted({ path: "/r/a", identity: "1:1:1|2:2:2" }, false)
    wait.waitFor(function() { return !service.localTrust.busy && panel.pageError !== "" }, 10000, function() {
      check(trustText() === @CORRUPT@, "a trust edit preserves the invalid file")
      check(savedKeys().trustedRepositories === undefined, "the failed local edit did not save shared settings")
      trustFile.setText("[]")
      wait.waitFor(function() { return trustText() === "[]" }, 10000, function() {
        var buttons = collect(panel.popup.bodyItem, function(item) { return item.visible && item.iconName === "refresh-cw" && item.label === "Retry" })
        check(buttons.length === 1, "Settings offers Retry for an unreadable file: " + buttons.length + " " + panel.popup.bodyItem.retryable)
        if (buttons.length === 1) buttons[0].clicked()
        wait.waitFor(function() { return service.localTrust.ready && !service.localTrust.busy }, 10000, function() {
          check(service.localTrust.error === "" && panel.pageError === "",
            "repair clears the error despite the invalid shared list: " + panel.pageError)
          check(service.trustedRepositories.length === 0 && service.helperArguments().indexOf("--trust-repository-config") < 0,
            "the repaired empty file gives helpers no approvals")
          // External edits must revoke in-memory authority without a panel reload.
          trustFile.setText(@CORRUPT@)
          wait.waitFor(function() { return !service.localTrust.busy && !service.localTrust.ready }, 10000, function() {
            check(service.trustedRepositories.length === 0 && panel.pageError !== "", "the watcher reports the damaged file")
            trustFile.setText("[]")
            wait.waitFor(function() { return !service.localTrust.busy && service.localTrust.ready }, 10000, function() {
              check(panel.pageError === "", "the watcher sees the next repair")
              console.log("FOAMY CHECKS " + checks)
              console.log("FOAMY DONE")
              Qt.quit()
            }, "a second replacement is detected")
          }, "a change from outside the plugin is detected")
        }, "the repaired trust file loads")
      }, "the repair reaches disk")
    }, "a blocked trust edit explains the failure")
  }

  Timer { interval: 60000; running: true; onTriggered: { check(false, "timed out"); console.log("FOAMY DONE"); Qt.quit() } }
}
""".replace("@FOLDERS@", json.dumps(FOLDERS)).replace("@CORRUPT@", json.dumps(CORRUPT))


STARTUP = r"""
import QtQuick
import Quickshell
import "harness"
import "plugin" as Plugin

ShellRoot {
  id: root
  readonly property var store: Plugin.Service.localTrust
  property bool publishedOld: false
  Connections {
    target: root.store
    function onEntriesChanged() { if (root.store.entries.length) root.publishedOld = true }
  }
  FloatingWindow { Item { id: host; width: 800; height: 600 } }
  Component { id: bar; MockBar { barSize: 34 } }
  FoamyWait { id: wait }
  Component.onCompleted: {
    store.commandOverride = ["trust-startup-gate"]
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    component.createObject(host, {bar: bar.createObject(host, {moduleName: "foamy.github"}),
      settings: {repositoryFolders: [], inotifyEnabled: false}})
    wait.waitFor(function() { return store.ready && !store.busy }, 10000, function() {
      if (root.publishedOld || store.entries.length) console.log("FOAMY FAIL published a revoked startup approval")
      console.log("FOAMY DONE")
      Qt.quit()
    }, "startup approvals confirmed")
  }
}
"""

# Simulate a second shell revoking trust after a locked read but before its
# reply reaches the first shell. All operations use the real helper.
STARTUP_GATE = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
request = sys.stdin.buffer.read()
cmd = [os.environ["TRUST_HELPER"], "trust-store"]
reply = subprocess.run(cmd, input=request, capture_output=True)
if reply.returncode == 0:
    old = json.loads(reply.stdout)
    if old:
        subprocess.run(cmd, input=json.dumps({"op":"update","before":old,"entries":[]}).encode(),
                       stdout=subprocess.DEVNULL, check=True)
sys.stdout.buffer.write(reply.stdout)
sys.exit(reply.returncode)
"""


def startup(host):
    run = harness.Run(host, STARTUP, plugin=PLUGIN, prefix="fgh-start-", fakebin={"trust-startup-gate": STARTUP_GATE})
    run.env["TRUST_HELPER"] = str(PLUGIN / "bin" / os.uname().machine / "foamy-github-helper")
    folder = Path(run.env["XDG_STATE_HOME"]) / "foamy-github"
    folder.mkdir(mode=0o700)
    state = folder / "trusted-repositories.json"
    state.write_text(json.dumps([{"path": "/startup", "identity": "1:2:3|4:5:6"}]))
    state.chmod(0o600)
    run.run(timeout=25)
    if run.ok and json.loads(state.read_text()) == []:
        run.cleanup()
        return True
    print("startup revocation failed:", run.base / "qs.log", run.failures())
    return False


# The store helper reports a code; Settings translates it for this shell.
ERROR_CASE = r"""
import QtQuick
import Quickshell
import "harness"
import "plugin" as Plugin

ShellRoot {
  id: shell
  readonly property var store: Plugin.Service.localTrust
  FloatingWindow { Item { id: host; width: 800; height: 600 } }
  Component { id: bar; MockBar { barSize: 34 } }
  FoamyWait { id: wait }
  Component.onCompleted: {
    store.commandOverride = ["trust-error"]
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    var panel = component.createObject(host, {bar: bar.createObject(host, {moduleName: "foamy.github"}),
      settings: {repositoryFolders: [], inotifyEnabled: false}})
    wait.waitFor(function() { return !store.busy && store.error !== "" }, 7000, function() {
      if (panel.pageError !== @MESSAGE@ || store.ready) console.log("FOAMY FAIL wrong recovery message: " + panel.pageError)
      console.log("FOAMY DONE")
      Qt.quit()
    }, "trust error reported")
  }
}
"""
ERROR_GATE = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
op = json.load(sys.stdin)["op"]
with (Path(os.environ["HOME"]) / "trust-calls").open("a") as out:
    print(op, file=out)
code = os.environ["TRUST_ERROR"]
if code == "UNAVAILABLE":
    sys.exit(127)
if op == "read" and code not in ("BUSY", "INVALID_STATE"):
    code = "UNINITIALIZED"
print(json.dumps({"ok":False, "code":code}))
sys.exit(1)
"""


def error_case(host, code, message, calls):
    run = harness.Run(
        host,
        ERROR_CASE.replace("@MESSAGE@", json.dumps(message)),
        plugin=PLUGIN,
        prefix="fgh-store-err-",
        fakebin={"trust-error": ERROR_GATE},
    )
    run.env["TRUST_ERROR"] = code
    run.run(timeout=20)
    actual = (Path(run.env["HOME"]) / "trust-calls").read_text().splitlines()
    if run.ok and actual == calls:
        run.cleanup()
        return True
    print("trust error:", code, actual, run.base / "qs.log", run.failures())
    return False


# Pause an update in a private helper to unload the store before its reply.
LIFECYCLE_GATE = r"""#!/usr/bin/env python3
import json, os, signal, subprocess, sys
from pathlib import Path
data = sys.stdin.buffer.read()
request = json.loads(data)
if any(row["path"] == "/held" for row in request.get("entries", [])):
    Path(os.environ["HOME"], "held").write_text("started")
    signal.pause()
    sys.exit(2)
sys.exit(subprocess.run([os.environ["TRUST_HELPER"], "trust-store"], input=data).returncode)
"""

STORE_LIFECYCLE = r"""
import QtQuick
import Quickshell
import Quickshell.Io
import "harness"
import "plugin" as Plugin

ShellRoot {
  id: shell
  property bool oldCallback: false
  property int reports: 0
  property bool firstFailed: false
  property bool revoked: false
  readonly property var old: ({path:"/saved", identity:"1:2:3|4:5:6"})
  function check(ok, message) { if (!ok) console.log("FOAMY FAIL " + message) }
  FoamyWait { id: wait }
  Plugin.LocalTrust { id: store; active: true; legacy: []; pluginDir: ""; commandOverride: ["trust-lifecycle"] }
  FileView { id: progress; path: Quickshell.env("HOME") + "/held"; blockLoading: true; printErrors: false }
  Component.onCompleted: {
    wait.waitFor(function() { return store.ready && !store.busy }, 7000, function() {
      check(store.entries.length === 1, "the saved approval loaded")
      store.save(store.entries, store.entries.concat([{path:"/missing",identity:old.identity}]), shell, function(ok, error) {
        shell.firstFailed = !ok && !!error
        shell.reports++
      })
      store.edit(old, false, shell, function(ok) { shell.revoked = ok; shell.reports++ })
      wait.waitFor(function() { return shell.reports === 2 && !store.busy }, 7000, function() {
        check(shell.firstFailed && shell.revoked && store.entries.length === 0,
              "failed grant reports its error and the queued revocation reaches disk")
        check(store.error === "", "successful reread has no load error")
        store.save(store.entries, [{path:"/held", identity:old.identity}], shell, function() { shell.oldCallback = true })
        wait.waitFor(function() { progress.reload(); return progress.text() === "started" }, 7000, function() {
          store.active = false
          store.active = true
          wait.waitFor(function() { return store.ready && !store.busy }, 7000, function() {
            check(!shell.oldCallback && store.error === "" && store.entries.length === 0,
                  "a reply from the unloaded store cannot affect the next owner")
            console.log("FOAMY DONE")
            Qt.quit()
          }, "new owner reads its approvals")
        }, "helper started the pending save")
      }, "both original edit callbacks settled")
    }, "load local state")
  }
}
"""


def store_lifecycle(host):
    run = harness.Run(
        host, STORE_LIFECYCLE, plugin=PLUGIN, prefix="fgh-edits-", fakebin={"trust-lifecycle": LIFECYCLE_GATE}
    )
    run.env["TRUST_HELPER"] = str(PLUGIN / "bin" / os.uname().machine / "foamy-github-helper")
    folder = Path(run.env["XDG_STATE_HOME"]) / "foamy-github"
    folder.mkdir(mode=0o700)
    state = folder / "trusted-repositories.json"
    state.write_text(json.dumps([{"path": "/saved", "identity": "1:2:3|4:5:6"}]))
    state.chmod(0o600)
    run.run(timeout=35)
    if run.ok and json.loads(state.read_text()) == []:
        run.cleanup()
        return True
    print("trust edit lifecycle:", run.base / "qs.log", run.failures())
    return False


def main():
    status = 0
    for host in harness.available_hosts(what="runtime-stored"):
        for code, message, calls in [
            (
                "UNVERIFIED",
                "Could not verify local repository approvals. Check that bubblewrap works and try again.",
                ["read", "init"],
            ),
            (
                "INVALID_TRUST",
                "The trusted repositories saved in shell.json aren't valid, so no repository is trusted. Fix the list in shell.json.",
                ["read", "init"],
            ),
            (
                "INSPECTION_FAILED",
                "Could not check the saved repositories. Check folder access and try again.",
                ["read", "init"],
            ),
            ("UNAVAILABLE", "This plugin's helper isn't available for this CPU.", ["read"]),
            (
                "INVALID_STATE",
                "The repository trust migration marker is damaged. Restore the marker from a local backup.",
                ["read"],
            ),
            ("BUSY", "A trust change is in progress. Try again.", ["read", "read"]),
        ]:
            if not error_case(host, code, message, calls):
                status = 1
        if not store_lifecycle(host):
            status = 1
        if not startup(host):
            status = 1
        run = harness.Run(host, SHELL, plugin=PLUGIN, prefix="fgh-stored-")
        state_dir = Path(run.env["XDG_STATE_HOME"]) / "foamy-github"
        state_dir.mkdir(mode=0o700)
        state_file = state_dir / "trusted-repositories.json"
        state_file.write_text(CORRUPT)
        state_file.chmod(0o600)
        run.run(timeout=90)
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
        checks = [line for line in run.log.splitlines() if "FOAMY CHECKS" in line]
        if run.ok:
            print(
                f"{host}: stored lists passed ({checks[0].split('FOAMY CHECKS')[1].strip() if checks else '?'} checks)"
            )
            run.cleanup()
        else:
            status = 1
            print(f"{host}: stored lists FAILED; log at {run.base}/qs.log")
            print("\n".join(run.failures() or run.log.splitlines()[-30:]))
    return status


sys.exit(main())
