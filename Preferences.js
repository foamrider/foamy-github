// Widget settings schema (mirrors manifest.json barWidget.schema). Reading and
// saving go through kit/FoamyPrefs.js; the folder list is validated by Model.js.
var fields = [
  { key: "inotifyEnabled", type: "boolean", defaultValue: true },
  { key: "refreshIntervalSec", type: "integer", min: 0, max: 3600, step: 5, defaultValue: 30 },
  { key: "fetchIntervalSec", type: "integer", min: 300, max: 86400, step: 300, defaultValue: 900 }
]
if (typeof module !== "undefined") module.exports = { fields: fields }
