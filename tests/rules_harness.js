// Runs the strategy builder's engine (app/paths.js) in Node and prints every bet each rule places, so
// tests/test_rules.py can check the Python port (arblab/rules.py) bet for bet.
//   node tests/rules_harness.js <app dir> <rules.json> <league> [league ...]
// The filter and staking code below is copied from app/lab.js (passes, bets), which is tied to the page.
const fs = require("fs"), vm = require("vm");
const [app, rulesPath, ...leagues] = process.argv.slice(2);
const w = { DATASETS: {}, PRESETS: [] }; w.window = w;
const ctx = vm.createContext({ window: w, Intl, Date, Math, Float32Array, Uint8Array, Object, document: {} });
vm.runInContext(fs.readFileSync(app + "/data/sports_index.js", "utf8"), ctx);
for (const lg of leagues) vm.runInContext(fs.readFileSync(`${app}/data/sports_${lg}.js`, "utf8"), ctx);
const src = fs.readFileSync(app + "/paths.js", "utf8")
  .replace("const loaded = {}, loading = {};", "const loaded = {}, loading = {}; window.__build = (l) => build(l);");
vm.runInContext(src, ctx);
const ds = w.DATASETS.paths, rows = leagues.flatMap((lg) => w.__build(lg));
const col = (k) => ds.cols.find((c) => c.key === k);

// ---- from app/lab.js
const STAKE = 10;
const fee = (p, c) => Math.ceil(0.07 * c * p * (1 - p) * 100 - 1e-9) / 100;
const pnl = (p, won) => { const c = STAKE / p; return (won ? c - STAKE : -STAKE) - fee(p, c); };
const sellPnl = (p, q) => { const c = STAKE / p; return c * q - STAKE - fee(p, c) - fee(q, c); };
function passes(v, f) {
  const c = col(f.key); if (!c) return true;
  if (c.type === "text") return !f.val || (v != null && String(v).toLowerCase().includes(String(f.val).toLowerCase()));
  if (v == null) return false;
  if (c.type === "bool") return f.val === "" || f.val == null || v === (f.val === true || f.val === "true");
  if (c.type === "cat") return !f.val || v === f.val;
  const lo = f.min === "" || f.min == null ? -Infinity : +f.min, hi = f.max === "" || f.max == null ? Infinity : +f.max;
  return c.type === "date" ? (!f.min || v >= f.min) && (!f.max || v <= f.max) : v >= lo && v <= hi;
}
function bets(S) {
  const out = [], stat = S.filters.filter((f) => !(col(f.key) || {}).dyn), dyn = S.filters.filter((f) => (col(f.key) || {}).dyn);
  for (const r of rows) {
    if (!stat.every((f) => passes(r[f.key], f))) continue;
    const b = ds.bet(r, S.moment, S.side, S.params, S.exit);
    if (!b || b.p == null || !(b.p > 0.009 && b.p < 0.991)) continue;
    if (b.p * 100 < S.pmin - 1e-9 || b.p * 100 > S.pmax + 1e-9) continue;
    if (!dyn.every((f) => passes(b.x ? b.x[f.key] : null, f))) continue;
    b.r = r; b.net = b.sell != null ? sellPnl(b.p, b.sell) : pnl(b.p, b.won);
    if (b.sell != null) { b.held = b.won; b.won = b.net > 0; }
    out.push(b);
  }
  return out.sort((a, b) => a.r.date.localeCompare(b.r.date));
}
// ----

const rules = JSON.parse(fs.readFileSync(rulesPath, "utf8"));
console.log(JSON.stringify(rules.map((S) => bets(Object.assign({ filters: [], params: {}, exit: {}, pmin: 1, pmax: 99 }, S))
  .map((b) => [b.r.lg, b.r.date, b.r.names[0], b.pick, +b.p.toFixed(4), b.sell == null ? null : +b.sell.toFixed(4), b.won, +b.net.toFixed(4)]))));
