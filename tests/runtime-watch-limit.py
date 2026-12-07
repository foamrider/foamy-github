#!/usr/bin/env python3
"""Exercise global fallback, mixed live and timed updates, and watcher recovery."""

import os
import subprocess
import sys
from pathlib import Path

KIT = Path(os.environ.get("FOAMY_KIT", Path.home() / "GitHub/Personal/foamy-kit"))
sys.path.insert(0, str(KIT / "preview"))
import harness  # noqa: E402


PLUGIN = Path(__file__).resolve().parents[1]
SHELL = """
import QtQuick
import Quickshell
import "harness"
import "plugin" as Plugin

ShellRoot {
  FloatingWindow {
    implicitWidth: 200; implicitHeight: 100
    MockBar { id: mockBar; moduleName: "foamy.github"; barSize: 34 }
    Plugin.Panel {
      bar: mockBar
      settings: ({ repositoryFolders: [{path: Quickshell.env("HOME") + "/repo", depth: 0}],
                   inotifyEnabled: true, refreshIntervalSec: 5, fetchIntervalSec: 86400 })
    }
  }
  Timer {
    interval: 50; repeat: true; running: true
    property int phase: 0
    onTriggered: {
      const service = Plugin.Service
      if (service.refreshing || service.repos.length !== 1 || !service.repos[0].complete) return
      const dirty = service.repos[0].dirty
      if (phase === 0 && !dirty && service.lastError.includes("using timed refresh")
          && service.lastError.includes("Directory watch limit reached")) {
        console.log("FOAMY WATCH LIMIT")
        phase++
      } else if (phase === 1 && dirty && service.watchFailed && !service.monitoring) {
        console.log("FOAMY TIMED EDIT")
        phase++
      } else if (phase === 2 && dirty && service.monitoring && service.lastError === "") {
        console.log("FOAMY LIVE AGAIN")
        phase++
      } else if (phase === 3 && !dirty && service.monitoring) {
        console.log("FOAMY DONE")
        Qt.quit()
      }
    }
  }
}
"""


def exercise(host):
    run = harness.Run(host, SHELL, plugin=PLUGIN, language="en", prefix=f"foamy-github-watch-limit-{host}-")
    home = Path(run.env["HOME"])
    repo = home / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], env=run.env, check=True, timeout=10)
    oversized = repo / "large"
    oversized.mkdir()
    for index in range(8200):
        (oversized / str(index)).mkdir()
    edit = repo / "new-file"
    try:
        run.start()
        for message, timeout, action in (
            ("FOAMY WATCH LIMIT", 25, lambda: edit.write_text("new")),
            ("FOAMY TIMED EDIT", 15, lambda: oversized.rename(home / "removed")),
            ("FOAMY LIVE AGAIN", 45, edit.unlink),
            ("FOAMY DONE", 10, None),
        ):
            if not run.wait_for_log(message, timeout):
                sys.exit(f"{host}: missing {message}, log at {run.base}/qs.log")
            if action:
                action()
    finally:
        run.stop()
    if run.failures() or run.host_commands():
        sys.exit(f"{host}: watch limit test failed, log at {run.base}/qs.log")
    run.cleanup()
    print(f"{host}: timed refresh reported the edit and live monitoring recovered")


MIXED_SHELL = """
import QtQuick
import Quickshell
import "harness"
import "plugin" as Plugin

ShellRoot {
  FloatingWindow {
    implicitWidth: 200; implicitHeight: 100
    MockBar { id: mockBar; moduleName: "foamy.github"; barSize: 34 }
    Plugin.Panel {
      id: panel
      bar: mockBar
      settings: ({ repositoryFolders: [{path: Quickshell.env("HOME") + "/repos", depth: 1}],
                   inotifyEnabled: true, watchLimit: 16384, skipLargeRepos: true,
                   repoWatchLimit: 1024, refreshIntervalSec: 0, fetchIntervalSec: 86400 })
    }
  }
  Timer {
    interval: 50; repeat: true; running: true
    property int phase: 0
    onTriggered: {
      const service = Plugin.Service
      if (!service.monitoring || service.busy || service.repos.length !== 2) return
      const large = service.repos.find(repo => repo.name === "large")
      const small = service.repos.find(repo => repo.name === "small")
      if (!large?.complete || !small?.complete) return
      const timed = service.status.timedRepositories
      if (phase === 0 && timed.length === 1 && timed[0] === large.path) {
        phase++
        console.log("FOAMY MIXED READY")
      } else if (phase === 1 && small.dirty && !large.dirty) {
        phase++
        panel.settings = Object.assign({}, panel.settings, { refreshIntervalSec: 5 })
      } else if (phase === 2 && small.dirty && large.dirty && timed.length === 1) {
        phase++
        panel.settings = Object.assign({}, panel.settings, { refreshIntervalSec: 0 })
        console.log("FOAMY MANUAL READY")
      } else if (phase === 3 && !small.dirty && large.dirty) {
        phase++
        if (service.fetch() !== "offline") console.log("FOAMY FAIL expected offline fetch result")
      } else if (phase === 4 && !large.dirty && timed.length === 1) {
        phase++
        panel.settings = Object.assign({}, panel.settings, { repoWatchLimit: 2048 })
      } else if (phase === 5 && timed.length === 0 && !large.dirty) {
        phase++
        console.log("FOAMY BOTH LIVE")
      } else if (phase === 6 && large.dirty && !small.dirty) {
        console.log("FOAMY DONE")
        Qt.quit()
      }
    }
  }
}
"""


def exercise_mixed(host):
    run = harness.Run(host, MIXED_SHELL, plugin=PLUGIN, language="en", prefix=f"foamy-github-mixed-{host}-")
    repos = Path(run.env["HOME"]) / "repos"
    large, small = repos / "large", repos / "small"
    for repo in (large, small):
        subprocess.run(["git", "init", "-q", str(repo)], env=run.env, check=True, timeout=10)
    for index in range(1050):
        (large / str(index)).mkdir()
    try:
        run.start()
        if not run.wait_for_log("FOAMY MIXED READY", 20):
            sys.exit(f"{host}: missing mixed status, log at {run.base}/qs.log")
        (large / "0" / "edit").write_text("large")
        (small / "edit").write_text("small")
        if not run.wait_for_log("FOAMY MANUAL READY", 20):
            sys.exit(f"{host}: missing timed refresh, log at {run.base}/qs.log")
        (large / "0" / "edit").unlink()
        (small / "edit").unlink()
        if not run.wait_for_log("FOAMY BOTH LIVE", 25):
            sys.exit(f"{host}: missing timed edit or threshold change, log at {run.base}/qs.log")
        (large / "0" / "edit").write_text("live edit")
        if not run.wait_for_log("FOAMY DONE", 10):
            sys.exit(f"{host}: large repository did not resume live status, log at {run.base}/qs.log")
    finally:
        run.stop()
    if run.failures() or run.host_commands():
        sys.exit(f"{host}: mixed monitoring test failed, log at {run.base}/qs.log")
    run.cleanup()
    print(f"{host}: mixed monitoring respected Off, polled the large repository, and applied a new threshold")


for host in harness.available_hosts(what="runtime-watch-limit"):
    exercise(host)
    exercise_mixed(host)
