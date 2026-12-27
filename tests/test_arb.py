"""The Arb lab's engine (app/arbengine.js, in the browser) and its Python mirror (arblab/arb.py) must make the same
trades on the same games, and the engine must not peek. Run: python -m unittest discover tests"""
import json, math, os, random, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from arblab import arb

APP = os.path.join(os.path.dirname(__file__), "..", "app")
HAVE = os.path.exists(os.path.join(APP, "data", "xv_index.js"))
HAVE_US = HAVE and any(f.startswith("xvus") for f in os.listdir(os.path.join(APP, "data")))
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
    source = "intl"

    def check(self, step):
        pre = "xvus" if self.source == "us" else "xv"
        leagues = [lg for lg in ("nba", "nhl", "nfl", "ncaaf", "ncaab")
                   if os.path.exists(os.path.join(APP, "data", f"{pre}{'5' if step == 300 else '1'}_{lg}.js"))]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(CASES, f)
        try:
            out = subprocess.run(["node", os.path.join(os.path.dirname(__file__), "arb_harness.js"), APP, f.name, str(step), *leagues],
                                 capture_output=True, text=True, timeout=600,
                                 env={**os.environ, "ARB_SOURCE": self.source})
        except FileNotFoundError:
            self.skipTest("node is not installed")
        finally:
            os.unlink(f.name)
        self.assertEqual(out.returncode, 0, out.stderr[-600:])
        games = arb.load(leagues, step=step, source=self.source)
        for (strat, o), js in zip(CASES, json.loads(out.stdout)):
            py = py_rows(games, strat, o)
            with self.subTest(strat=strat, o=o, step=step):
                self.assertEqual(len(py), len(js))
                diff = [(a, b) for a, b in zip(py, js) if norm(a) != norm(b)]
                self.assertFalse(diff, diff[:2])

    def test_five_minute_grid(self): self.check(300)
    def test_one_minute_grid(self): self.check(60)


@unittest.skipUnless(HAVE_US, "run scripts/pull_crossvenue_us.py first")
class BrowserParityUS(BrowserParity):
    """The same comparison on the Polymarket US games, which carry Polymarket's real bid and ask."""
    source = "us"


class PolymarketUSBook(unittest.TestCase):
    """With a real Polymarket bid and ask, buying pays the ask and selling gets the bid; no half-spread is added."""
    def game(self, pb, pa):
        n = len(pb)
        q = lambda v: [v] * n
        return dict(step=60, t0=0, start=10 ** 9, n=n, won=0, polyRate=0, event="t", k=[dict(bid=q(40), ask=q(42)), dict(bid=q(57), ask=q(59))],
                    p=[(b + a) / 2 for b, a in zip(pb, pa)], pb=pb, pa=pa)

    def test_prices(self):
        g, o = self.game([45.0, 45.0], [47.5, 47.5]), arb.options("lock", halfSpread=3)
        self.assertEqual(arb.buy_price(g, "poly", 0, 0, o), 47.5)       # team A at its ask
        self.assertEqual(arb.buy_price(g, "poly", 1, 0, o), 55.0)       # team B at 100 - team A's bid
        self.assertEqual(arb.sell_price(g, "poly", 0, 0, o), 45.0)
        self.assertEqual(arb.sell_price(g, "poly", 1, 0, o), 52.5)

    def test_one_sided_or_crossed_book_is_not_live(self):
        o = arb.options("lock")
        for pb, pa in ((0.0, 50.0), (50.0, 100.0), (51.0, 50.0), (float("nan"), 50.0)):
            self.assertTrue(math.isnan(arb.buy_price(self.game([pb], [pa]), "poly", 0, 0, o)), (pb, pa))

    def test_lock_uses_the_ask(self):
        # Kalshi YES on team B costs 59; Polymarket team A asks 30: 89 before fees, a lock
        g = self.game([28.0] * 3, [30.0] * 3)
        t = arb.run([g], "lock", legA="poly", legB="kalshi_yes", minEdge=0, delay=1, polyBlackout=0)
        self.assertEqual(len(t), 1)
        self.assertEqual([l["buy"] for l in t[0]["legs"]], [30.0, 59.0])


class PullPolymarketUS(unittest.TestCase):
    """scripts/pull_crossvenue_us.py turns Polymarket US's long/short display prices into each team's bid and ask."""
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
        try:
            import pull_crossvenue_us
        except ImportError as e:                       # needs `requests`
            raise unittest.SkipTest(str(e))
        cls.u = pull_crossvenue_us

    def test_team_quotes(self):
        h = [{"timestamp": 60, "longPrice": 0.623, "shortPrice": 0.378}]
        self.assertEqual(self.u.team_quotes(h, 0), {60: [62.2, 62.3]})   # long team: bid 1 - short, ask long
        self.assertEqual(self.u.team_quotes(h, 1), {60: [37.7, 37.8]})   # other team: bid 1 - long, ask short

    def test_match_by_codes_when_names_differ(self):
        # Polymarket US names NHL teams by nickname and writes some codes its own way (veg for Kalshi's VGK)
        kg = {"date": "2026-12-22", "teams": [dict(code="VGK", name="Vegas", won=True), dict(code="ANA", name="Anaheim", won=False)]}
        pg = {"date": "2026-12-22", "codes": ["ana", "veg"], "names": ["Ducks", "Golden Knights"], "winner": 1, "slug": "x"}
        self.assertEqual(self.u.match(kg, {"2026-12-22": [pg]}), (pg, (1, 0)))
        pg_lost = dict(pg, winner=0)                     # the venues disagree on the winner: not the same game
        self.assertEqual(self.u.match(kg, {"2026-12-22": [pg_lost]}), (None, None))
        other = dict(pg, codes=["sj", "sea"], names=["Sharks", "Kraken"])
        self.assertEqual(self.u.match(kg, {"2026-12-22": [other]}), (None, None))

    def test_winner(self):
        self.assertEqual(self.u.winner_from([{"longPrice": 0.6}, {"longPrice": 1}]), 0)
        self.assertEqual(self.u.winner_from([{"longPrice": 0.6}, {"longPrice": 0}]), 1)
        self.assertIsNone(self.u.winner_from([{"longPrice": 0.5}]))
        self.assertIsNone(self.u.winner_from([]))


@unittest.skipUnless(HAVE, "run scripts/pull_crossvenue.py first")
class NoPeeking(unittest.TestCase):
    """Scramble every price after a trade's fill and flip the result: the decision and its fill must not change."""
    def test_decisions_ignore_the_future(self):
        self.check(arb.load(["nba"])[:120])

    @unittest.skipUnless(HAVE_US, "run scripts/pull_crossvenue_us.py first")
    def test_decisions_ignore_the_future_polymarket_us(self):
        self.check(arb.load(["nba"], step=60, source="us")[:80])

    def check(self, games):
        rnd = random.Random(7)
        for strat, o in CASES:
            opt = arb.options(strat, **o)
            for g in games:
                t = arb.STRATS[strat](g, opt)
                if not t: continue
                cut = t["e"]
                h = json.loads(json.dumps(g))
                for arr in (h["k"][0]["bid"], h["k"][0]["ask"], h["k"][1]["bid"], h["k"][1]["ask"], h["p"], *([h["pb"], h["pa"]] if "pa" in h else [])):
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
