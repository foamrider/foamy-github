pragma ComponentBehavior: Bound
import QtQuick
import "../kit"
import ".." as Plugin
import "../Model.js" as Model

// Preview states for the foamy-kit harness (no processes, mock data only).
Item {
  id: preview
  required property QtObject bar
  required property Item anchorItem
  property var previewStates: ["repositories", "lfs-untrusted", "lfs-trusted", "clean", "clean-warning", "empty", "unavailable", "settings", "settings-folder", "settings-advanced", "settings-first", "settings-polling", "settings-skip", "settings-skip-manual", "settings-no-trust", "settings-error", "settings-trust", "settings-trust-search", "settings-trust-no-match", "settings-trust-error", "fetching", "pulled", "trust-prompt", "trust-prompt-many", "trust-prompt-saving"]
  property string previewState: "repositories"
  // The states that open a note or the trusted repositories' page do it
  // after the body has settled (lfsTimer).
  property int settleMs: skipState || trustState ? 1200 : 600
  // Settings → Monitoring with large repositories skipped: the threshold
  // row and the note naming the repositories on timed refresh ("-manual":
  // timed refresh off, so they refresh by hand).
  readonly property bool skipState: previewState.indexOf("settings-skip") === 0
  // Settings → Trusted repositories, its own page: every row kind,
  // searched ("-search", "-no-match"), or locked by a failed load with
  // Retry ("-error").
  readonly property bool trustState: previewState.indexOf("settings-trust") === 0
  readonly property string trustQuery: previewState === "settings-trust-search" ? "work" : previewState === "settings-trust-no-match" ? "zzz" : ""
  readonly property var popup: previewPopup
  readonly property double now: Date.now() / 1000
  readonly property var trusted: [
    {
      path: "/home/me/GitHub/Work/design-system",
      identity: "65:1024:1"
    },
    {
      path: "/home/me/GitHub/Work/old-site",
      identity: "65:4096:1"
    },
    {
      path: "/home/me/GitHub/Work/moved-away",
      identity: "65:8192:1"
    }
  ]
  // The trusted repositories' page: enough rows to scroll and search, with
  // one of each kind. Two share the label "Personal/notes" (their rows show
  // the path), one is on a filesystem without trust, and the saved approval
  // of Work/moved-away matches no repository found.
  readonly property var trustedMany: trusted.concat([
    {
      path: "/home/me/GitHub/Personal/notes",
      identity: "65:300:1"
    },
    {
      path: "/home/me/GitHub/Work/api-gateway",
      identity: "65:301:1"
    },
    {
      path: "/home/me/GitHub/Work/infra",
      identity: "65:302:1"
    }
  ])
  readonly property var trustRepos: [row(".dotfiles", "main", 0, 0, 1, {
      identity: "65:512:1"
    }), row("Personal/game-assets", "main", 0, 0, 12, {
      usesLfs: true,
      identity: "65:2048:1"
    }), row("Personal/notes", "main", 0, 0, 0, {
      identity: "65:300:1"
    }), row("Personal/notes", "main", 0, 0, 0, {
      path: "/home/me/Archive/2019/Personal/notes",
      usesLfs: true,
      identity: "65:303:1"
    }), row("Personal/photo-library", "main", 0, 0, 0, {
      usesLfs: true,
      identity: "65:304:1"
    }), row("Mounts/nfs-share", "main", 0, 0, 0, {
      path: "/mnt/share/Mounts/nfs-share",
      usesLfs: true,
      identity: ""
    }), row("Work/api-gateway", "main", 0, 2, 0, {
      identity: "65:301:1"
    }), row("Work/design-system", "main", 0, 0, 0, {
      usesLfs: true,
      trusted: true,
      identity: "65:1024:1"
    }), row("Work/infra", "main", 0, 0, 0, {
      identity: "65:302:1"
    }), row("Work/old-site", "main", 0, 0, 0, {
      trusted: true,
      identity: "65:4096:1"
    }), row("Work/video-archive-with-a-long-name-that-wraps-in-the-row", "main", 0, 0, 0, {
      usesLfs: true,
      identity: "65:305:1"
    })]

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
      trusted: false
    }, extra || {})
  }

  readonly property var sample: [row(".dotfiles", "main", 0, 0, 1), row("Personal/foamy-kit", "main", 0, 0, 10, {
      syncError: "No origin remote configured. Add one in lazygit, then refresh."
    }), row("Personal/foamy-weather", "fix/omarchy-4.5-review", 3, 0, 0), row("Work/api-gateway", "feature/rate-limit-burst-handling", 0, 2, 4, {
      syncError: "git@github.com: Permission denied (publickey)."
    }), row("Work/infra", "main", 0, 0, 0, {
      syncError: "fatal: unable to access 'https://git.example.com/infra.git/': Could not resolve host: git.example.com"
    })]

  // Pull all's trust prompt: one repository, or many with long paths.
  readonly property var promptOne: [
    {
      label: "Work/api-gateway",
      path: "/home/me/GitHub/Work/api-gateway",
      identity: "65:16:1"
    }
  ]
  readonly property var promptMany: ["Work/api-gateway", "Personal/foamy-weather", "Clients/northwind-traders/infrastructure-as-code-terraform-modules", "Experiments/a-repository-with-an-unusually-long-name-that-wraps", "Personal/dotfiles-archive"].map(function (label, index) {
    return {
      label: label,
      path: "/home/me/Projects/very/deeply/nested/workspace/folders/" + label,
      identity: "65:" + (index + 100) + ":1"
    }
  })
  // "trust-prompt-many" also names one that can't be trusted (no identity).
  readonly property var promptUnapprovable: [
    {
      label: "Mounts/nfs-share",
      path: "/mnt/share/Mounts/nfs-share",
      identity: ""
    }
  ]
  readonly property bool lfsTrusted: previewState === "lfs-trusted"
  readonly property var lfsSample: [row("Personal/game-assets", "main", 0, 0, 12, {
      usesLfs: true,
      trusted: lfsTrusted,
      identity: "65:2048:1"
    }), row(".dotfiles", "main", 0, 0, 1), row("Personal/foamy-kit", "main", 0, 0, 10, {
      syncError: "No origin remote configured. Add one in lazygit, then refresh."
    }), row("Work/api-gateway", "main", 0, 2, 0)]

  QtObject {
    id: mock
    readonly property bool lfsState: preview.previewState.indexOf("lfs-") === 0
    // "clean-warning": every repository clean while a kept failure (here the
    // watcher's) is on the warning line; the status check itself works.
    readonly property bool warned: preview.previewState === "clean-warning"
    readonly property bool clean: preview.previewState === "clean" || warned
    readonly property bool empty: preview.previewState === "empty"
    readonly property bool unavailable: preview.previewState === "unavailable"
    readonly property bool monitoring: !warned && !unavailable && preview.previewState !== "settings-polling"
    readonly property bool fetching: preview.previewState === "fetching"
    // After a Pull all: one repository pulled, one failed with Git's error
    // and one refused by the helper with a text that names it.
    readonly property bool pulled: preview.previewState === "pulled"
    readonly property var affectedRepos: clean || empty ? [] : unavailable ? [preview.row("Work/monorepo", "main", 0, 0, 0, {
        complete: false,
        error: "Git inspection timed out. Open the repository in lazygit and retry."
      })] : lfsState ? preview.lfsSample : preview.sample
    // "settings-skip": live monitoring leaves three repositories to the
    // refresh interval, one of them not among those found (its path shows).
    readonly property var status: ({
        repoCount: empty ? 0 : 48,
        affectedCount: unavailable ? 1 : clean ? 0 : 4,
        watchUsage: monitoring ? {
          used: 8217,
          limit: 16384
        } : null,
        timedRepositories: preview.skipState ? ["/home/me/GitHub/Work/monorepo", "/home/me/GitHub/Personal/game-assets", "/mnt/archive/linux"] : []
      })
    readonly property var totals: ({
        aheadRepos: clean || empty || unavailable ? 0 : 1,
        behindRepos: clean || empty || unavailable ? 0 : 1,
        dirtyRepos: clean || empty || unavailable ? 0 : 2,
        failedRepos: clean || empty || unavailable ? 0 : 3,
        unavailableRepos: unavailable ? 1 : 0
      })
    readonly property var sync: ({
        stale: false,
        syncing: false,
        lastSuccess: preview.now - 600,
        failures: clean || empty || unavailable ? [] : [1, 2, 3]
      })
    readonly property var refusal: Model.actionMessage({
      ok: false,
      message: "Work/docs has no upstream branch",
      key: "%1 has no upstream branch",
      values: ["Work/docs"]
    }, "")
    // "pulled": also two repositories that can't be trusted (no identity).
    readonly property var pullFailures: [
      {
        label: "fatal: '/home/me/GitHub/old-host/notes.git' does not appear to be a git repository"
      },
      refusal]
    readonly property string lastError: unavailable || warned ? "Live monitoring unavailable; using timed refresh." : pulled ? Model.messageText(Model.pullAllErrors([], pullFailures, 2), FoamyI18n.t, FoamyI18n.tn) : ""
    readonly property double lastChecked: preview.now
    readonly property string actionStatus: pulled ? FoamyI18n.tn("Pulled %1 repositories", 1) : ""
    readonly property bool syncing: fetching
    readonly property bool refreshing: false
    readonly property bool repositoryActionRunning: false
    readonly property bool busy: fetching
    // Every repository found. Settings → Trusted repositories lists those
    // using LFS and the other trusted ones: Work/old-site, which stopped
    // using LFS and keeps its trust, not .dotfiles.
    // "settings-first" is a new user's: no folders saved, so none.
    // "settings-no-trust": nothing uses LFS and nothing is trusted, so
    // the trust page opens on its empty state.
    readonly property var repos: preview.previewState === "settings-first" ? [] : preview.previewState === "settings-no-trust" ? preview.sample : preview.trustState ? preview.trustRepos : [preview.row("Work/monorepo", "main", 0, 0, 0, {
        identity: "65:256:1"
      }), preview.row(".dotfiles", "main", 0, 0, 1, {
        identity: "65:512:1"
      }), preview.row("Personal/game-assets", "main", 0, 0, 12, {
        usesLfs: true,
        trusted: false,
        identity: "65:2048:1"
      }), preview.row("Work/design-system", "main", 0, 0, 0, {
        usesLfs: true,
        trusted: true,
        identity: "65:1024:1"
      }), preview.row("Work/old-site", "main", 0, 0, 0, {
        trusted: true,
        identity: "65:4096:1"
      })]
    readonly property var pullableRepos: Model.pullableRepos(affectedRepos)
    readonly property var untrustedPullable: Model.untrustedPullable(pullableRepos.map(function (repo) {
      return Object.assign({
        identity: "65:" + repo.label.length + ":1"
      }, repo)
    }), preview.trusted)
    readonly property bool pullingAll: false
    function fetch() {
    }
    function pullAll() {
    }
    function pushRepository(repo) {
    }
    function pullRepository(repo) {
    }
  }

  FoamyPopup {
    id: previewPopup
    anchorItem: preview.anchorItem
    bar: preview.bar
    open: true
    body: Component {
      Plugin.GithubView {
        trustedList: preview.previewState === "settings-first" || preview.previewState === "settings-no-trust" ? [] : preview.trustState ? preview.trustedMany : preview.trusted
        service: mock
        settings: ({
            repositoryFolders: preview.previewState === "settings-first" ? [] : [
              {
                path: "~/GitHub",
                depth: 2
              },
              {
                path: "~/.dotfiles",
                depth: 0
              }
            ],
            inotifyEnabled: preview.previewState !== "settings-polling",
            refreshIntervalSec: preview.previewState === "settings-skip-manual" ? 0 : 30,
            fetchIntervalSec: 900,
            watchLimit: 16384,
            skipLargeRepos: preview.skipState,
            repoWatchLimit: preview.skipState ? 2048 : 4096
          })
        opened: true
        editingSettings: preview.previewState.indexOf("settings") === 0
        settingsError: preview.previewState === "settings-error" ? "Couldn't save the setting." : preview.previewState === "settings-trust-error" ? "Could not load local repository trust. Check the state file and try again." : ""
        retryable: preview.previewState === "settings-error" || preview.previewState === "settings-trust-error"
        trustLocked: preview.previewState === "settings-trust-error"
        trustPrompt: preview.previewState === "trust-prompt" || preview.previewState === "trust-prompt-saving" ? preview.promptOne : preview.previewState === "trust-prompt-many" ? preview.promptMany : null
        trustPromptSaving: preview.previewState === "trust-prompt-saving"
        trustPromptUnapprovable: preview.previewState === "trust-prompt-many" ? preview.promptUnapprovable : []
        allRepositories: mock.repos
        untrustedPullable: mock.untrustedPullable
      }
    }
  }

  // Open the first row's Git LFS note, with the pointer's cursor on its LFS
  // button; "fetching": that cursor on the footer's spinning Refresh;
  // Settings: the folder rows of this state's settings, which the page
  // loads only as it opens, and the page this state shows: the general
  // one (with the timed repositories' note open when it has one) or the
  // trusted repositories' (restarted on every state: the body is kept
  // between states).
  Timer {
    id: lfsTimer
    interval: 300
    running: !!preview.popup.bodyItem
    onTriggered: {
      preview.popup.bodyItem.clearCursor()
      if (preview.previewState === "lfs-untrusted")
        preview.popup.bodyItem.showLfsInfo(0)
      if (preview.previewState === "fetching")
        preview.popup.bodyItem.showRefreshCursor()
      if (preview.previewState.indexOf("settings") === 0) {
        preview.popup.bodyItem.loadFolders()
        preview.popup.bodyItem.advancedExpanded = preview.previewState === "settings-advanced" || preview.previewState === "settings-polling" || preview.skipState
        if (preview.previewState === "settings-folder")
          preview.popup.bodyItem.openFolder(0)
        if (preview.trustState)
          preview.popup.bodyItem.showTrustSearch(preview.trustQuery)
        else
          preview.popup.bodyItem.closeTrustPage()
        if (preview.skipState)
          preview.popup.bodyItem.showTimedRepositories()
      }
    }
  }
  onPreviewStateChanged: if (preview.popup.bodyItem) {
    preview.popup.bodyItem.clearCursor()
    lfsTimer.restart()
  }
}
