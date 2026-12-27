// Runs the Arb lab engine (app/arbengine.js) in Node and prints every trade, so tests/test_arb.py can compare it
// with the Python mirror (arblab/arb.py).   node tests/arb_harness.js <app dir> <cases.json> <step> <league> [...]
// ARB_SOURCE=us reads the Polymarket US files (xvus*_<league>.js) instead of the international ones.
const fs = require("fs"), vm = require("vm");
const [app, casesPath, step, ...leagues] = process.argv.slice(2);
const w = {}; w.window = w;
const ctx = vm.createContext({ window: w, Math, Object, Float64Array, Infinity, NaN, isNaN });
vm.runInContext(fs.readFileSync(app + "/data/xv_index.js", "utf8"), ctx);
const tag = (process.env.ARB_SOURCE === "us" ? "us" : "") + (step === "60" ? "1" : "5");
for (const lg of leagues) vm.runInContext(fs.readFileSync(`${app}/data/xv${tag}_${lg}.js`, "utf8"), ctx);
vm.runInContext(fs.readFileSync(app + "/arbengine.js", "utf8"), ctx);
const A = w.ARB, games = leagues.flatMap((lg) => A.build(w.ARB_DATA[`xv${tag}_${lg}`], w.ARB_INDEX, lg, +step));
const r = (v) => (v == null || Number.isNaN(v) ? null : Math.round(v * 1e6) / 1e6);
const cases = JSON.parse(fs.readFileSync(casesPath, "utf8"));
console.log(JSON.stringify(cases.map(([strat, o]) => A.run(games, strat, o).map((t) =>
  [t.game.event, t.i, t.e, t.kind, t.legs.map((l) => [l.inst, l.side, r(l.buy)]), r(t.net), r(t.fees)]))));
