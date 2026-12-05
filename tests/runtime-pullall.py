#!/usr/bin/env python3
"""Pull all, end to end: the real Panel.qml and Service in an isolated
offscreen Quickshell (foamy-kit's harness) over local Git repositories.

  python3 tests/runtime-pullall.py

Five clones of one local remote are two commits behind it: alpha, beta,
delta, epsilon and gamma, which also has two changed files; beta's origin
points at a path that does not exist. All but gamma are trusted, and alpha
and epsilon have a post-merge hook. The bar shows how many repositories are
behind and changed, which differs from the commit and file counts. The keys
walk the rows, Pull all, Settings and Refresh, and Pull all draws the keys'
border. Then delta loses its upstream (after the status the panel shows),
and Enter on Pull all pulls the four clean clones one after the other.
Alpha's hook holds its pull while epsilon's checkout is swapped for a
replacement (also behind, with its own hook) and the approval at that path
becomes the replacement's. Epsilon's queued step carries only the approval
Pull all started with, so it is left out: nothing pulled, no hook run, and
epsilon named on the warning line. Beta fails with Git's error, the helper refuses delta with a
text that names it, the queue goes on, the count and the rest are reported,
and gamma is left alone. After a live switch to Norwegian, epsilon's and
delta's texts are in Norwegian and Git's error as it is.
Enter on gamma's row opens lazygit through uwsm-app (a stand-in that
records its argv) with the path as its own argument. Requires
~/GitHub/Personal/foamy-kit (or FOAMY_KIT).

Runs on Omarchy 4.5: the installed /usr/share/omarchy/shell, or the tree in
FOAMY_HOST_45."""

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
import Quickshell
import Quickshell.Io
import "harness"
import "plugin" as Plugin
import "plugin/kit" as Kit

ShellRoot {
  id: shell
  property var panel: null
  property int checks: 0
  // beta's failure (Git's own text) once Pull all has reported it.
  property string betaFailure: ""
  // Every clean clone but gamma is trusted at its identity.
  readonly property var trusted: @TRUSTED@
  // Lets alpha's post-merge hook, which holds alpha's pull, finish.
  Process {
    id: release
    property bool done: false
    command: ["touch", "@RELEASE@"]
    onExited: function(exitCode) {
      shell.check(exitCode === 0, "alpha's hook is released: exit " + exitCode)
      done = true
    }
  }
  // Swaps epsilon's checkout for the replacement (outside the folder).
  Process {
    id: swapEpsilon
    property bool done: false
    command: ["sh", "-c", 'mv "$1" "$2" && mv "$3" "$1"', "_", "@EPSILON@", "@EPSILON_OLD@", "@REPLACEMENT@"]
    onExited: function(exitCode) {
      shell.check(exitCode === 0, "epsilon is swapped: exit " + exitCode)
      done = true
    }
  }
  FileView { id: language; path: Quickshell.env("OMARCHY_LANGUAGE_FILE") }
  // delta loses its upstream after the status the panel shows, so the
  // helper's own check before pulling refuses it.
  Process {
    id: unsetUpstream
    property bool done: false
    command: ["git", "-C", "@DELTA@", "branch", "--unset-upstream"]
    onExited: function(exitCode) {
      shell.check(exitCode === 0, "delta's upstream is unset: exit " + exitCode)
      done = true
    }
  }
  function check(ok, what) { checks++; if (!ok) console.log("FOAMY FAIL " + what) }
  function collect(item, test) {
    var found = test(item) ? [item] : []
    for (var i = 0; i < item.children.length; i++) found = found.concat(collect(item.children[i], test))
    return found
  }
  function named(item, name) { return collect(item, function(i) { return i.objectName === name })[0] }
  // The repository rows, by label. The harness's popup has no window, so
  // its list never runs the layout pass that creates rows as they scroll
  // into view: run it first, as a shown window would.
  function rows(view) {
    collect(view, function(i) { return typeof i.forceLayout === "function" && i.cacheBuffer !== undefined })
      .forEach(function(list) { list.forceLayout() })
    var found = {}
    collect(view, function(i) { return i.repo !== undefined && i.meta !== undefined && i.rowStop !== undefined && !!i.repo })
      .forEach(function(row) { found[row.repo.label] = row })
    return found
  }
  // The bar's counts, as shown, in order.
  function barCounts() {
    return collect(panel, function(i) { return i.shown !== undefined && i.text !== undefined && i.visible })
      .map(function(i) { return i.text })
  }
  // FoamyIcon falls back to "settings" for a name it does not have (an
  // empty name is a button without an icon, which hides it).
  function unknownIcons(item) {
    return collect(item, function(i) { return i.known === false && i.name !== undefined && i.name !== "" }).map(function(i) { return i.name })
  }
  // Where the cursor is: a row's label, "pull all", "settings" or "refresh".
  // Rows are created as they scroll into view, so look them up each time.
  function cursorAt(view) {
    var byLabel = rows(view)
    var at = Object.keys(byLabel).filter(function(label) { return byLabel[label].hasCursor })
    if (at.length === 1) return at[0]
    if (named(view, "pullAllAction").hasCursor) return "pull all"
    // The band and the header inside it both say so.
    if (collect(view, function(i) { return i.trailing !== undefined && i.settingsHasCursor === true }).length > 0) return "settings"
    return named(view, "githubFooter").refreshHasCursor ? "refresh" : "?"
  }
  function finish() { console.log("FOAMY CHECKS " + checks); console.log("FOAMY DONE"); Qt.quit() }

  FloatingWindow {
    // Tall enough that the popup lists every row without scrolling.
    implicitWidth: 1920; implicitHeight: 1080
    Item { id: host; width: 1920; height: 1080 }
  }
  Component { id: barComponent; MockBar { barSize: 34 } }

  Component.onCompleted: {
    var component = Qt.createComponent(Qt.resolvedUrl("plugin/Panel.qml"))
    if (component.status !== Component.Ready) { console.log("FOAMY FAIL load " + component.errorString()); Qt.quit(); return }
    var bar = barComponent.createObject(shell, { moduleName: "foamy.github" })
    panel = component.createObject(host, { bar: bar, width: 40, height: 34,
      settings: { repositoryFolders: [{ path: "@ROOT@", depth: 2 }], inotifyEnabled: false,
                  refreshIntervalSec: 0, fetchIntervalSec: 86400, trustedRepositories: trusted } })
    panel.open()
    poll.start()
  }

  // Wait for the first status, walk the cursor with the keys (one move per
  // tick: rows are created as the list scrolls), start Pull all, wait for it
  // to finish, then open gamma's row.
  property var order: []
  property var metas: ({})
  Timer {
    id: poll
    interval: 200
    repeat: true
    property int phase: 0
    onTriggered: {
      var service = Plugin.Service
      var view = panel.popup.bodyItem
      if (phase === 0) {
        if (!service.localTrust.ready || service.repos.length < 5 || service.busy || view === null
            || service.repos.filter(function(repo) { return repo.trusted }).length !== 4) return
        // A pull has its own checkout budget even when a short push would time out.
        service.actionTimeoutMs = 1
        check(service.pullableRepos.length === 4, "four clean clones can pull: " + service.pullableRepos.length)
        // Five repositories behind (ten commits), one changed (two files),
        // and the remote state unknown: nothing was fetched.
        check(JSON.stringify(barCounts()) === JSON.stringify(["5↓", "1*", "?"]), "the bar's counts: " + JSON.stringify(barCounts()))
        var unknown = unknownIcons(view).concat(unknownIcons(panel))
        check(unknown.length === 0, "every icon is one the kit draws: " + JSON.stringify(unknown))
        view.moveRequested(0, 1)
        phase = 1
      } else if (phase === 1) {
        // Down walks the rows, then Pull all, Settings and Refresh; each row
        // says how far behind it is.
        var at = cursorAt(view)
        shell.order = shell.order.concat([at])
        if (rows(view)[at]) shell.metas[at] = rows(view)[at].meta
        if (shell.order.length < 8) { view.moveRequested(0, 1); return }
        check(JSON.stringify(shell.order) === JSON.stringify(["alpha", "beta", "delta", "epsilon", "gamma", "pull all", "settings", "refresh"]),
          "the cursor order: " + JSON.stringify(shell.order))
        check(JSON.stringify(shell.metas) === JSON.stringify({ alpha: "main · ↓2 commits", beta: "main · ↓2 commits",
          delta: "main · ↓2 commits", epsilon: "main · ↓2 commits", gamma: "main · ↓2 commits · 2 changed" }),
          "each row's status line: " + JSON.stringify(shell.metas))
        view.moveRequested(0, -1)
        view.moveRequested(0, -1)
        unsetUpstream.running = true
        phase = 2
      } else if (phase === 2) {
        if (!unsetUpstream.done) return
        check(cursorAt(view) === "pull all" && named(view, "pullAllAction").actionEnabled, "Up twice: back on Pull all, which can run")
        check(named(view, "pullAllAction").border.width > 0, "Up twice: Pull all draws the keys' border")
        view.activateRequested(Qt.NoModifier)
        check(service.pullingAll && service.repositoryActionRunning, "Enter on Pull all starts it")
        // P while it runs starts nothing more (the clones' heads show it).
        view.textKey("p", Qt.NoModifier)
        phase = 3
      } else if (phase === 3) {
        // While alpha's hook holds its pull, epsilon's checkout is swapped
        // for a replacement, and the approval at its path becomes the
        // replacement's. Epsilon's queued step may pull only the identity
        // Pull all started with, so it must leave the path out.
        check(service.pullingAll && service.pullAllResult.current === "alpha", "alpha is pulled first")
        swapEpsilon.running = true
        phase = 31
      } else if (phase === 31) {
        if (!swapEpsilon.done) return
        var before = service.localTrust.entries
        var next = before.map(function(entry) {
          return entry.path === "@EPSILON@" ? { path: entry.path, identity: "@REPLACEMENT_ID@" } : entry
        })
        phase = 32
        service.localTrust.save(before, next, shell, function(ok) {
          check(ok && service.trustedRepositories.some(function(entry) {
            return entry.path === "@EPSILON@" && entry.identity === "@REPLACEMENT_ID@"
          }), "the replacement is approved while alpha holds Pull all")
          release.running = true
        })
      } else if (phase === 32) {
        if (!release.done) return
        phase = 4
      } else if (phase === 4) {
        if (!release.done || service.pullingAll || service.busy) return
        check(service.actionStatus === "Pulled 1 repository", "count reported: " + JSON.stringify(service.actionStatus))
        // After the status refresh that followed Pull all: epsilon left
        // out, then beta's and delta's failures.
        var failures = service.operationError.split(" · ")
        check(failures.length === 3 && failures[0] === "Not pulled: epsilon. Pull all pulls only trusted repositories; pull it from its row."
          && failures[1].indexOf("missing-origin") >= 0 && failures[2] === "delta has no upstream branch",
          "epsilon left out, beta's and delta's failures are reported: " + service.operationError)
        check(service.lastError === service.operationError, "the warning line shows them: " + service.lastError)
        shell.betaFailure = failures[1]
        check(JSON.stringify(service.pullableRepos.map(function(repo) { return repo.label })) === JSON.stringify(["beta", "epsilon"]),
          "beta and epsilon are left to pull")
        check(JSON.stringify(Object.keys(rows(view)).sort()) === JSON.stringify(["beta", "epsilon", "gamma"]), "the pulled clones leave the list: " + Object.keys(rows(view)))
        // Three repositories behind.
        check(barCounts().indexOf("3↓") >= 0, "the bar counts three behind: " + JSON.stringify(barCounts()))
        for (var up = 0; up < 8; up++) view.moveRequested(0, -1)
        for (var down = 0; down < 3; down++) view.moveRequested(0, 1)
        language.setText("no\n")
        phase = 5
      } else if (phase === 5) {
        // The kept texts follow the switch: epsilon's and delta's in
        // Norwegian, Git's error as it is.
        if (Kit.FoamyI18n.language !== "no") return
        check(service.operationError === "@EPSILON_NO@ · " + shell.betaFailure + " · @DELTA_NO@", "the failures in Norwegian: " + service.operationError)
        check(cursorAt(view) === "pull all", "Pull all stays while beta and epsilon can pull: " + cursorAt(view))
        view.moveRequested(0, -1)
        phase = 6
      } else if (phase === 6) {
        // Enter on gamma's row opens lazygit and closes the popup.
        check(cursorAt(view) === "gamma", "Up from Pull all: gamma's row: " + cursorAt(view))
        var gamma = rows(view).gamma
        console.log("FOAMY GAMMA " + (gamma ? gamma.repo.path : ""))
        view.activateRequested(Qt.NoModifier)
        check(!panel.opened, "opening lazygit closes the popup")
        stop()
        finish()
      }
    }
  }
  Timer { interval: 40000; running: true; onTriggered: { check(false, "timed out"); shell.finish() } }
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


ROOT = Path(tempfile.mkdtemp(prefix="foamy-github-pullall-"))
atexit.register(shutil.rmtree, ROOT, True)
REMOTE = ROOT.parent / (ROOT.name + "-remote.git")
atexit.register(shutil.rmtree, REMOTE, True)
git(ROOT.parent, "init", "-q", "--bare", "-b", "main", str(REMOTE))
seed = ROOT.parent / (ROOT.name + "-seed")
atexit.register(shutil.rmtree, seed, True)
git(ROOT.parent, "clone", "-q", str(REMOTE), str(seed))
git(seed, "checkout", "-q", "-b", "main")
(seed / "a.txt").write_text("one\n")
git(seed, "add", "a.txt")
git(seed, "commit", "-q", "-m", "one")
git(seed, "push", "-q", "-u", "origin", "main")
clones = [ROOT / name for name in ("alpha", "beta", "delta", "gamma", "epsilon")]
for clone in clones:
    git(ROOT, "clone", "-q", str(REMOTE), str(clone))
# Two commits, so the commit counts differ from the repository counts.
for text in ("two", "three"):
    (seed / "a.txt").write_text(text + "\n")
    git(seed, "commit", "-q", "-am", text)
git(seed, "push", "-q")
for clone in clones:
    git(clone, "fetch", "-q")
# Swapped in at epsilon's path during Pull all (kept outside the folder).
REPLACEMENT = ROOT.parent / (ROOT.name + "-replacement")
atexit.register(shutil.rmtree, REPLACEMENT, True)
EPSILON_OLD = ROOT.parent / (ROOT.name + "-epsilon-old")
atexit.register(shutil.rmtree, EPSILON_OLD, True)
git(ROOT.parent, "clone", "-q", str(REMOTE), str(REPLACEMENT))
# beta's pull fails: its origin is gone.
git(clones[1], "remote", "set-url", "origin", str(ROOT.parent / (ROOT.name + "-missing-origin.git")))
(clones[3] / "local.txt").write_text("uncommitted\n")
(clones[3] / "other.txt").write_text("uncommitted\n")
remote_head = head(seed)
# Post-merge hooks (a trusted pull runs them): alpha's records that it ran,
# then waits for the panel's release; epsilon's records that it ran.
MARKS = ROOT.parent / (ROOT.name + "-marks")
atexit.register(shutil.rmtree, MARKS, True)
MARKS.mkdir()
HOOKS = {
    clones[0]: f"""#!/bin/sh
: > '{MARKS}/alpha-hook'
i=0
while [ ! -e '{MARKS}/release' ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i + 1)); done
""",
    clones[4]: f"#!/bin/sh\n: > '{MARKS}/epsilon-hook'\n",
    REPLACEMENT: f"#!/bin/sh\n: > '{MARKS}/replacement-hook'\n",
}
for clone, text in HOOKS.items():
    hook = clone / ".git/hooks/post-merge"
    hook.write_text(text)
    hook.chmod(0o755)
HELPER = PLUGIN / "bin" / platform.machine() / "foamy-github-helper"


def identity(path):
    return subprocess.run(
        [str(HELPER), "identity", str(path)], capture_output=True, text=True, check=True
    ).stdout.strip()


REPLACEMENT_ID = identity(REPLACEMENT)
TRUSTED = [{"path": os.path.realpath(clone), "identity": identity(clone)} for clone in clones if clone.name != "gamma"]
if not all(entry["identity"] for entry in TRUSTED):
    sys.exit("runtime-pullall: no repository identity (bubblewrap is needed to trust a repository)")
NO = json.loads((PLUGIN / "i18n" / "no.json").read_text())
# What the panel shows in Norwegian when the helper refuses delta's pull,
# and for epsilon, which Pull all left out.
NO_UPSTREAM = NO["%1 has no upstream branch"].replace("%1", "delta")
NO_SKIPPED = NO["Not pulled: %1. Pull all pulls only trusted repositories; pull each from its row."]["one"].replace(
    "%1", "epsilon"
)
# Stands in for uwsm-app, so opening a repository never starts a terminal.
FAKE_UWSM = """#!/bin/sh
printf '%s\\0' "$@" > "$FOAMY_OUT/uwsm-args.tmp" && mv "$FOAMY_OUT/uwsm-args.tmp" "$FOAMY_OUT/uwsm-args"
"""

status = 0
for host in harness.available_hosts(what="runtime-pullall"):
    if EPSILON_OLD.exists():  # a previous host swapped epsilon: swap back
        clones[4].rename(REPLACEMENT)
        EPSILON_OLD.rename(clones[4])
    for clone in [*clones, REPLACEMENT]:  # each host starts behind again, delta with its upstream
        if head(clone) == remote_head:
            git(clone, "reset", "-q", "--hard", "HEAD~2")
    git(clones[2], "branch", "-q", "--set-upstream-to=origin/main")
    for mark in MARKS.iterdir():
        mark.unlink()
    run = harness.Run(
        host,
        SHELL.replace("@ROOT@", str(ROOT))
        .replace("@DELTA@", str(clones[2]))
        .replace("@DELTA_NO@", json.dumps(NO_UPSTREAM)[1:-1])
        .replace("@EPSILON@", TRUSTED[-1]["path"])
        .replace("@EPSILON_OLD@", str(EPSILON_OLD))
        .replace("@REPLACEMENT@", str(REPLACEMENT))
        .replace("@REPLACEMENT_ID@", REPLACEMENT_ID)
        .replace("@EPSILON_NO@", json.dumps(NO_SKIPPED)[1:-1])
        .replace("@RELEASE@", str(MARKS / "release"))
        .replace("@TRUSTED@", json.dumps(TRUSTED)),
        plugin=PLUGIN,
        prefix=f"foamy-github-pullall-{host}-",
        fakebin={"uwsm-app": FAKE_UWSM},
    )
    stand_in = shutil.which("uwsm-app", path=run.env["PATH"])
    if stand_in != str(run.base / "bin/uwsm-app"):
        sys.exit(f"runtime-pullall: uwsm-app resolves to {stand_in}, not the stand-in")
    run.run(timeout=60)
    pulled = [head(clone) == remote_head for clone in clones]
    if pulled != [True, False, False, False, False]:
        run.ok = False
        print(f"pulled clones {pulled}, expected [True, False, False, False, False]")
    if head(EPSILON_OLD) == remote_head:
        run.ok = False
        print("the checkout swapped out of epsilon's path was pulled")
    hooks = sorted(mark.name for mark in MARKS.iterdir() if mark.name.endswith("-hook"))
    if hooks != ["alpha-hook"]:
        run.ok = False
        print(f"hooks that ran: {hooks}, expected alpha's only (epsilon's step carries only its own approval)")
    # Quickshell starts uwsm-app detached: it may write after qs quit.
    args_file = run.out / "uwsm-args"
    harness.wait_for(args_file.exists, timeout=10)
    shown = [line.split("FOAMY GAMMA", 1)[1].strip() for line in run.log.splitlines() if "FOAMY GAMMA" in line]
    gamma = shown[0] if shown else ""
    expected = [
        "--",
        "xdg-terminal-exec",
        "--app-id=org.omarchy.terminal",
        "--title=lazygit - gamma",
        "-e",
        "bash",
        "-c",
        'cd -- "$1" && exec lazygit',
        "_",
        gamma,
    ]
    argv = args_file.read_bytes().split(b"\0")[:-1] if args_file.exists() else None
    if gamma != os.path.realpath(clones[3]) or argv != [arg.encode() for arg in expected]:
        run.ok = False
        print(f"lazygit argv {argv}, expected {expected} with the path {os.path.realpath(clones[3])}")
    # The isolated harness stubs every omarchy command; none may run.
    if run.host_commands():
        run.ok = False
        print("host commands ran:", *run.host_commands(), sep="\n  ")

    if run.ok:
        print(f"{host}: pull all passed")
        run.cleanup()
    else:
        status = 1
        print(f"{host}: pull all FAILED; log at {run.base}/qs.log")
        print("\n".join(run.failures() or run.log.splitlines()[-30:]))
sys.exit(status)
