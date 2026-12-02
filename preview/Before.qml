pragma ComponentBehavior: Bound
import QtQuick
import ".." as Dev

// The dev UI for `render.py --trio` (Before column). Loads dev's Panel (its
// helper sees zero repositories in the harness's temp HOME) and feeds the
// mock repositories into dev's Service singleton.
Item {
  id: preview
  required property QtObject bar
  required property Item anchorItem
  property var previewStates: ["repositories", "lfs-untrusted", "lfs-trusted", "settings"]
  property string previewState: "repositories"
  property int settleMs: 1200
  readonly property var popup: panel.popup
  readonly property double now: Date.now() / 1000

  function row(label, branch, ahead, behind, dirty, extra) {
    return Object.assign({
      path: "/home/me/GitHub/" + label,
      name: label.split("/").pop(),
      owner: "GitHub",
      label: label,
      branch: branch,
      upstream: "origin/" + branch,
      ahead: ahead,
      behind: behind,
      dirty: dirty > 0,
      dirtyCount: dirty,
      affected: ahead + behind + dirty > 0,
      complete: true,
      error: "",
      syncError: "",
      usesLfs: false,
      trusted: false,
      identity: "65:1024:1"
    }, extra || {})
  }

  readonly property bool lfsState: previewState.indexOf("lfs-") === 0
  readonly property bool lfsTrusted: previewState === "lfs-trusted"
  readonly property var sample: [row(".dotfiles", "main", 0, 0, 1, {}), row("Personal/foamy-kit", "main", 0, 0, 10, {
      syncError: "No origin remote configured. Add one in lazygit, then refresh."
    }), row("Personal/foamy-weather", "fix/omarchy-4.5-review", 3, 0, 0, {}), row("Work/api-gateway", "main", 0, 2, 0, {
      syncError: "git@github.com: Permission denied (publickey)."
    })]
  readonly property var lfsSample: [row("Personal/game-assets", "main", 0, 0, 12, {
      usesLfs: true,
      trusted: lfsTrusted,
      identity: "65:2048:1"
    })].concat(sample)
  readonly property var mockStatus: ({
      ok: true,
      repoCount: 48,
      affectedCount: 4,
      totals: {
        aheadRepos: 1,
        behindRepos: 1,
        dirtyRepos: 2,
        failedRepos: 3,
        aheadCommits: 3,
        behindCommits: 2,
        dirtyFiles: 11,
        unavailableRepos: 0
      },
      repos: lfsState ? lfsSample : sample,
      sync: {
        syncing: false,
        stale: false,
        lastAttempt: now - 600,
        lastSuccess: now - 600,
        mode: "fetch",
        updated: [],
        skipped: [],
        failures: [
          {
            path: "/home/me/GitHub/Personal/foamy-kit",
            label: "Personal/foamy-kit",
            message: "No origin remote configured. Add one in lazygit, then refresh."
          },
          {
            path: "/home/me/GitHub/Work/api-gateway",
            label: "Work/api-gateway",
            message: "git@github.com: Permission denied (publickey)."
          },
          {
            path: "/home/me/GitHub/Work/infra",
            label: "Work/infra",
            message: "fatal: unable to access remote"
          }
        ]
      }
    })

  Dev.Panel {
    id: panel
    parent: preview.anchorItem
    anchors.fill: parent
    bar: preview.bar
    settings: ({
        repositoryFolders: [
          {
            path: "~/GitHub",
            depth: 2
          },
          {
            path: "~/Work",
            depth: 1
          }
        ],
        inotifyEnabled: false,
        refreshIntervalSec: 0,
        fetchIntervalSec: 900
      })
  }

  Component.onCompleted: panel.open()

  // After dev's own (empty) status run, show the mock repositories.
  Timer {
    interval: 400
    running: true
    repeat: true
    onTriggered: {
      var body = panel.popup.bodyItem as Dev.GithubView
      if (Dev.Service.status !== preview.mockStatus) {
        Dev.Service.status = preview.mockStatus
        Dev.Service.lastChecked = preview.now
      }
      Dev.Service.actionMessages = []
      if (preview.previewState === "settings" && !panel.editingSettings)
        panel.openSettings()
      if (preview.previewState !== "settings" && panel.editingSettings)
        panel.closeSettings()
      if (body && preview.previewState === "lfs-untrusted" && body.lfsNotePath === "")
        body.showLfsInfo(0)
      if (body && preview.previewState !== "lfs-untrusted" && body.lfsNotePath !== "")
        body.clearCursor()
    }
  }
}
