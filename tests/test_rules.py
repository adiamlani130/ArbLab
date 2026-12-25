"""The Python rule engine (arblab/rules.py) must place exactly the bets the browser places (app/paths.js), on every
league, for every kind of moment, side, condition and early exit. The live runner relies on this: a strategy
exported from the builder makes the same decision live as it did in the backtest.
Run: python -m unittest discover tests"""
import json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from arblab import data, rules as R

APP = os.path.join(os.path.dirname(__file__), "..", "app")
HARNESS = os.path.join(os.path.dirname(__file__), "rules_harness.js")

# One rule per moment and side type, plus every kind of condition and exit.
RULES = [
    dict(moment="pre", side="fav"),
    dict(moment="pre", side="dog", pmin=20, pmax=45),
    dict(moment="h1", side="home", filters=[{"key": "weekday", "val": "Sunday"}]),
    dict(moment="h24", side="fav", filters=[{"key": "pick_fav", "val": True}]),
    dict(moment="t", side="leader", params={"t": 61}),
    dict(moment="t", side="trailer", params={"t": 30}, filters=[{"key": "fav_pre", "min": 0.6, "max": 0.8}]),
    dict(moment="below", side="trig", params={"w": "fav", "x": 30}),
    dict(moment="above", side="other", params={"w": "either", "x": 90}),
    dict(moment="drop", side="trig", params={"w": "home", "x": 20}, exit={"tp": 8, "sl": 10}),
    dict(moment="rise", side="dog", params={"w": "dog", "x": 20}, filters=[{"key": "elapsed", "min": 20}]),
    dict(moment="crash", side="trig", params={"w": "fav", "x": 15, "m": 10}, exit={"tp": 8}),
    dict(moment="spike", side="other", params={"w": "either", "x": 15, "m": 10}, exit={"tm": 20},
         filters=[{"key": "chg10", "max": 0.3}, {"key": "move_1h", "min": -0.05}, {"key": "match", "val": "a"}]),
    dict(moment="below", side="fav", params={"w": "away", "x": 40},
         filters=[{"key": "off_high", "min": 0.1}, {"key": "stage", "val": "Regular season"}, {"key": "hour", "min": 19}]),
]
LEAGUES = ["nfl", "nba", "epl", "atp"]          # two-outcome, three-outcome (soccer) and detected-start (tennis)


class BrowserParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(RULES, f)
        try:
            out = subprocess.run(["node", HARNESS, APP, f.name, *LEAGUES], capture_output=True, text=True, timeout=600)
        except FileNotFoundError:
            raise unittest.SkipTest("node is not installed")
        finally:
            os.unlink(f.name)
        if out.returncode:
            raise RuntimeError(out.stderr[-800:])
        cls.js = json.loads(out.stdout)
        cls.games = [g for lg in LEAGUES for g in data.load(lg)]

    def test_every_rule_places_the_same_bets(self):
        for rule, expect in zip(RULES, self.js):
            got = [[b["game"]["lg"], b["game"]["date"], b["game"]["names"][0], b["pick"], round(b["p"], 4),
                    None if b.get("sell") is None else round(b["sell"], 4), b["won"]]
                   for b in R.bets(self.games, rule)]
            net = sum(b["net"] for b in R.bets(self.games, rule))
            with self.subTest(rule=rule):
                self.assertGreater(len(expect), 5, "rule too narrow to test anything")
                self.assertEqual(len(got), len(expect))
                # compare as sets of normalized rows (a long assertEqual diff would take minutes to print)
                norm = lambda rows: {json.dumps([float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                                                 for v in r]) for r in rows}
                a, b = norm(got), norm([r[:-1] for r in expect])
                self.assertAlmostEqual(net, sum(r[-1] for r in expect), delta=1e-4 * len(expect) + 1e-6)
                self.assertFalse(a ^ b, f"python-only {sorted(a - b)[:3]} / browser-only {sorted(b - a)[:3]}")


class Semantics(unittest.TestCase):
    def test_missing_params_never_fire_like_javascript(self):
        g = data.load("nfl")[0]
        self.assertIsNone(R.find(g, "below", {}))
        self.assertIsNone(R.find(g, "t", {}))

    def test_hindsight_conditions_are_not_live_feedable(self):
        for k in ("best_after", "worst_after", "mins", "flips", "fav_low", "dog_high", "vol", "was_draw"):
            self.assertNotIn(k, R.LIVE_FEEDABLE_KEYS)
        self.assertIn("off_high", R.LIVE_FEEDABLE_KEYS)


if __name__ == "__main__":
    unittest.main()
