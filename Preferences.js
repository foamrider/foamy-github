// Widget settings schema (mirrors manifest.json barWidget.schema). Reading and
// saving go through kit/FoamyPrefs.js; the folder list is validated by Model.js.
var fields = [
  { key: "inotifyEnabled", type: "boolean", defaultValue: true },
  { key: "watchLimit", type: "integer", min: 8192, max: 16384, step: 8192, defaultValue: 8192 },
  { key: "skipLargeRepos", type: "boolean", defaultValue: false },
  { key: "repoWatchLimit", type: "integer", min: 1024, max: 8192, step: 1024, defaultValue: 4096 },
  { key: "refreshIntervalSec", type: "integer", min: 0, max: 3600, step: 5, defaultValue: 30 },
  { key: "fetchIntervalSec", type: "integer", min: 300, max: 86400, step: 300, defaultValue: 900 }
]
if (typeof module !== "undefined") module.exports = { fields: fields }
