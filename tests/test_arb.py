"""The Arb lab's engine (app/arbengine.js, in the browser) and its Python mirror (arblab/arb.py) must make the same
trades on the same games, and the engine must not peek. Run: python -m unittest discover tests"""
import json, math, os, random, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from arblab import arb

APP = os.path.join(os.path.dirname(__file__), "..", "app")
HAVE = os.path.exists(os.path.join(APP, "data", "xv_index.js"))
CASES = [
    ["lock", {"delay": 0}], ["lock", {"delay": 1}], ["lock", {"delay": 1, "exec": "limit", "minEdge": 0}],
    ["lock", {"delay": 0, "legA": "kalshi_yes", "legB": "poly", "polyFee": "intl", "window": "live"}],
    ["lock", {"delay": 0, "polyFee": "none", "halfSpread": 0, "minEdge": 0.5, "polyBlackout": 0}],
    ["gap", {}], ["gap", {"buyOn": "poly", "exit": "converge", "window": "pre"}], ["gap", {"gap": 2, "exit": "time", "hold": 20}],
    ["lag", {}], ["lag", {"leader": "kalshi", "exit": "hold"}], ["lag", {"move": 4, "lag": 3, "exit": "converge", "delay": 0}],
]


def norm(x):
    """JSON numbers compared as floats (JavaScript writes 91, Python 91.0)."""
    if isinstance(x, list): return [norm(v) for v in x]
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x


def py_rows(games, strat, o):
    r = lambda v: None if v is None or v != v else round(v * 1e6) / 1e6
    return [[t["game"]["event"], t["i"], t["e"], t["kind"], [[l["inst"], l["side"], r(l["buy"])] for l in t["legs"]], r(t["net"]), r(t["fees"])]
            for t in arb.run(games, strat, **o)]


@unittest.skipUnless(HAVE, "run scripts/pull_crossvenue.py first")
class BrowserParity(unittest.TestCase):
    def check(self, step):
        leagues = [lg for lg in ("nba", "nhl", "nfl", "ncaaf", "ncaab")
                   if os.path.exists(os.path.join(APP, "data", f"xv{'5' if step == 300 else '1'}_{lg}.js"))]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(CASES, f)
        try:
            out = subprocess.run(["node", os.path.join(os.path.dirname(__file__), "arb_harness.js"), APP, f.name, str(step), *leagues],
                                 capture_output=True, text=True, timeout=600)
        except FileNotFoundError:
            self.skipTest("node is not installed")
        finally:
            os.unlink(f.name)
        self.assertEqual(out.returncode, 0, out.stderr[-600:])
        games = arb.load(leagues, step=step)
        for (strat, o), js in zip(CASES, json.loads(out.stdout)):
            py = py_rows(games, strat, o)
            with self.subTest(strat=strat, o=o, step=step):
                self.assertEqual(len(py), len(js))
                diff = [(a, b) for a, b in zip(py, js) if norm(a) != norm(b)]
                self.assertFalse(diff, diff[:2])

    def test_five_minute_grid(self): self.check(300)
    def test_one_minute_grid(self): self.check(60)


@unittest.skipUnless(HAVE, "run scripts/pull_crossvenue.py first")
class NoPeeking(unittest.TestCase):
    """Scramble every price after a trade's fill and flip the result: the decision and its fill must not change."""
    def test_decisions_ignore_the_future(self):
        games = arb.load(["nba"])[:120]
        rnd = random.Random(7)
        for strat, o in CASES:
            opt = arb.options(strat, **o)
            for g in games:
                t = arb.STRATS[strat](g, opt)
                if not t: continue
                cut = t["e"]
                h = json.loads(json.dumps(g))
                for arr in (h["k"][0]["bid"], h["k"][0]["ask"], h["k"][1]["bid"], h["k"][1]["ask"], h["p"]):
                    for j in range(cut + 1, len(arr)): arr[j] = rnd.uniform(1, 99)
                h["won"] = 1 - g["won"]
                u = arb.STRATS[strat](h, opt)
                with self.subTest(strat=strat, o=o, game=g["event"]):
                    key = lambda x: (x["i"], x["e"], [(l["inst"], l["side"], l["buy"]) for l in x["legs"]])
                    self.assertIsNotNone(u); self.assertEqual(key(u), key(t))


class Fees(unittest.TestCase):
    def test_kalshi_rounds_up_per_order(self):
        o = arb.options("lock")
        self.assertAlmostEqual(arb.fee_cents("kalshi", 50, 10, o, 0), 1.8)        # $0.175 for the order -> $0.18
        self.assertAlmostEqual(arb.fee_cents("kalshi", 50, 1, o, 0), 2.0)
    def test_poly_intl_uses_the_market_rate(self):
        o = arb.options("lock", polyFee="intl")
        self.assertAlmostEqual(arb.fee_cents("poly", 50, 100, o, 0.05), 1.25)


if __name__ == "__main__":
    unittest.main()
