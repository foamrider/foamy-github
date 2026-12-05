#!/usr/bin/env python3
"""Exercise timed status and automatic watcher recovery after a real watch-limit error."""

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


for host in harness.available_hosts(what="runtime-watch-limit"):
    exercise(host)
