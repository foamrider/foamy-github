pragma ComponentBehavior: Bound
import QtQuick
import QtCore
import Quickshell.Io
import "Model.js" as Model
import "kit/FoamyNative.js" as FoamyNative

// One writer for all bar instances. Only the helper's confirmed response
// becomes active trust. The helper also compares the prior list under its lock.
Item {
  id: root
  required property bool active
  required property var legacy
  required property string pluginDir
  property var commandOverride: []
  property var entries: []
  property bool ready: false
  property string error: ""
  property var job: null
  property var callback: null
  property string failedWrite: ""
  property bool retriedBusy: false
  property bool reread: false
  property bool initialized: false
  property int generation: 0
  property bool draining: false
  property var edits: []
  readonly property bool busy: job !== null || edits.length > 0
  readonly property string statePath: FoamyNative.localPath(StandardPaths.writableLocation(StandardPaths.GenericStateLocation)) + "/foamy-github/trusted-repositories.json"

  function reload() {
    if (!active)
      return
    if (busy || draining) {
      reread = true
      return
    }
    launch({
      op: "read"
    }, null)
  }

  // A panel can disappear between the write and its confirming read. Keep
  // the request in the writer and deliver its result only to a live owner.
  function completion(owner, done) {
    return function (ok, message) {
      if (done && Qt.isQtObject(owner))
        done(ok, message)
    }
  }

  function save(before, next, owner, done) {
    const report = completion(owner, done)
    if (!active || !ready || busy || Model.validTrustedList(next) !== true) {
      report(false, error || (busy ? "A trust change is in progress. Try again." : "Could not save local repository trust."))
      return false
    }
    launch({
      op: "update",
      before: before,
      entries: next
    }, report)
    return true
  }

  // Queue individual Settings edits, never old whole-list snapshots. The
  // helper compares each edit with the last confirmed state before writing.
  function edit(entry, trusted, owner, done) {
    const report = completion(owner, done)
    if (!active || !ready || edits.length >= 256) {
      report(false, error || (ready ? "A trust change is in progress. Try again." : "Could not save local repository trust."))
      return
    }
    edits = edits.concat([
      {
        entry: entry,
        trusted: trusted,
        done: report
      }
    ])
    advance()
  }

  function advance() {
    if (job !== null || edits.length === 0)
      return
    var item = edits[0]
    edits = edits.slice(1)
    launch({
      op: "update",
      before: entries,
      entries: Model.withTrust(entries, item.entry, item.trusted)
    }, item.done)
  }

  function launch(request, done) {
    job = request
    callback = done
    worker.command = commandOverride.length ? commandOverride : FoamyNative.command(pluginDir, "foamy-github-helper", ["trust-store"])
    worker.stdinEnabled = true
    deadline.restart()
    worker.running = true
    if (!worker.running && job === request)
      finish(-1)
  }

  // Quickshell emits runningChanged after exited. Start the next operation
  // on the next turn so that the old exit cannot complete it.
  function follow(request) {
    job = {
      op: "starting"
    }
    const owner = generation
    Qt.callLater(function () {
      if (owner === root.generation && root.active)
        root.launch(request, root.callback)
    })
  }

  function finish(code) {
    if (job === null)
      return
    deadline.stop()
    var reply = null
    try {
      reply = JSON.parse(result.text)
    } catch (_) {}
    var ok = active && code === 0 && Model.validTrustedList(reply) === true
    var reason = reply ? reply.code : ""
    // The helper already waited for the lock. Give reads one more chance
    // when another shell is finishing a write, then leave Retry to the user.
    if (active && job.op !== "update" && reason === "BUSY" && !retriedBusy) {
      ready = false
      entries = []
      retriedBusy = true
      reread = false
      follow(job)
      return
    }
    if (active && !initialized && job.op === "read" && reply && reply.code === "UNINITIALIZED") {
      follow({
        op: "init",
        entries: legacy
      })
      return
    }
    if (ok && !initialized) {
      // The first read or migration confirms that the file exists. Arm its
      // watch, then read again before exposing any approvals to the service.
      initialized = true
      reread = false
      follow({
        op: "read"
      })
      return
    }
    if (ok && job.op === "read" && reread) {
      reread = false
      follow({
        op: "read"
      })
      return
    }
    if (active && job.op === "update" && !ok && !FoamyNative.unavailable(code)) {
      // A refused update committed nothing. Consult the locked file before
      // reporting the result, including when another writer changed it.
      failedWrite = reply && reply.code === "UNVERIFIED" ? "Repository changed; refresh and try again." : "Could not save local repository trust."
      follow({
        op: "read"
      })
      return
    }
    retriedBusy = false
    var completed = ok && failedWrite === ""
    var done = callback
    var readAgain = reread
    reread = false
    callback = null
    if (ok) {
      ready = true
      if (JSON.stringify(entries) !== JSON.stringify(reply))
        entries = reply
      error = ""
    } else {
      entries = []
      ready = false
      if (FoamyNative.unavailable(code))
        error = FoamyNative.UNAVAILABLE_TEXT
      else if (reason === "INVALID_STATE")
        error = "The repository trust migration marker is damaged. Restore the marker from a local backup."
      else if (reason === "BUSY")
        error = "A trust change is in progress. Try again."
      else if (job.op === "init" && reason === "INVALID_TRUST")
        error = "The trusted repositories saved in shell.json aren't valid, so no repository is trusted. Fix the list in shell.json."
      else if (job.op === "init" && reason === "UNVERIFIED")
        error = "Could not verify local repository approvals. Check that bubblewrap works and try again."
      else if (job.op === "init" && reason === "INSPECTION_FAILED")
        error = "Could not check the saved repositories. Check folder access and try again."
      else
        error = "Could not load local repository trust. Check the state file and try again."
    }
    const operationError = error || failedWrite
    failedWrite = ""
    const cancelled = ok ? [] : edits
    if (!ok)
      edits = []
    job = null
    // Settle the writer and schedule its remaining work before reporting to UI.
    if (edits.length > 0)
      Qt.callLater(root.advance)
    if (active && readAgain)
      Qt.callLater(root.reload)
    cancelled.forEach(function (item) {
      item.done(false, operationError)
    })
    if (done)
      done(completed, operationError)
  }

  onLegacyChanged: if (active && !initialized)
    Qt.callLater(root.reload)
  onActiveChanged: {
    if (active)
      Qt.callLater(root.reload)
    else {
      // The old owner's deferred reads and callbacks cannot publish into a new bar.
      generation++
      deadline.stop()
      job = null
      callback = null
      failedWrite = ""
      reread = false
      retriedBusy = false
      error = ""
      initialized = false
      ready = false
      entries = []
      edits = []
      if (worker.running) {
        draining = true
        worker.signal(9)
      }
    }
  }
  Component.onCompleted: if (active)
    Qt.callLater(root.reload)

  // Watch for replacement by another panel process. Reads go through the
  // helper's size, type, owner and permission checks, including after a rename.
  FileView {
    path: root.active && root.initialized ? root.statePath : ""
    watchChanges: true
    preload: false
    printErrors: false
    onFileChanged: Qt.callLater(root.reload)
  }
  Timer {
    id: deadline
    interval: 20000
    onTriggered: if (worker.running)
      worker.signal(9)
  }
  Process {
    id: worker
    onStarted: {
      if (root.draining || !root.job)
        return
      write(Model.helperJson(root.job))
      stdinEnabled = false
    }
    stdout: StdioCollector {
      id: result
      waitForEnd: true
    }
    onExited: function (exitCode) {
      if (!root.draining)
        root.finish(exitCode)
    }
    onRunningChanged: {
      if (running)
        return
      if (root.draining) {
        root.draining = false
        if (root.active)
          Qt.callLater(root.reload)
      } else if (root.job !== null && root.job.op !== "starting")
        root.finish(-1)
    }
  }
}
