// Usage: npx expo export --platform android --source-maps --output-dir <out>; npm audit --json > audit.json;
//        node scripts/audit-bundle-xref.js <out>/_expo/static/js/android/<entry>.hbc.map audit.json rows.json
// Cross-reference npm audit findings with the modules actually present in the shipped JS bundle.
const fs = require("fs");
const [mapPath, auditPath, outPath] = process.argv.slice(2);
const map = JSON.parse(fs.readFileSync(mapPath, "utf8"));
const bundled = new Set();
for (const s of map.sources) {
  const parts = s.split(/[\\/]/);
  const idx = parts.lastIndexOf("node_modules");
  if (idx >= 0 && parts[idx + 1]) {
    bundled.add(parts[idx + 1].startsWith("@") ? `${parts[idx + 1]}/${parts[idx + 2]}` : parts[idx + 1]);
  }
}
const audit = JSON.parse(fs.readFileSync(auditPath, "utf8"));
const order = { critical: 0, high: 1, moderate: 2, low: 3, info: 4 };
const rows = Object.entries(audit.vulnerabilities).map(([name, v]) => ({
  name,
  severity: v.severity,
  direct: v.isDirect,
  in_app_bundle: bundled.has(name),
  advisories: v.via.filter((x) => typeof x === "object").map((x) => `${x.title} (${(x.url || "").split("/").pop()})`),
  via: v.via.filter((x) => typeof x === "string"),
  fix:
    v.fixAvailable === true
      ? "non-breaking fix"
      : typeof v.fixAvailable === "object"
        ? `${v.fixAvailable.name}@${v.fixAvailable.version}${v.fixAvailable.isSemVerMajor ? " (MAJOR)" : ""}`
        : "none",
}));
rows.sort((a, b) => b.in_app_bundle - a.in_app_bundle || order[a.severity] - order[b.severity] || a.name.localeCompare(b.name));
fs.writeFileSync(outPath, JSON.stringify(rows, null, 1));
console.log("totals", JSON.stringify(audit.metadata.vulnerabilities), "bundled modules", bundled.size);
console.log("in app bundle:", rows.filter((r) => r.in_app_bundle).map((r) => `${r.name}[${r.severity}]`).join(", ") || "none");
for (const r of rows) console.log(`${r.severity.padEnd(8)} ${r.in_app_bundle ? "BUNDLE" : "build "} ${r.name.padEnd(34)} fix=${r.fix} :: ${r.advisories.join("; ").slice(0, 150) || "via " + r.via.join(",")}`);
