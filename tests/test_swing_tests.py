"""Close-game swing tests (arblab/swing_tests.py): the strategy must not peek, and on fair prices with no costs it must
average zero. Run: python -m unittest discover tests"""
import os, sys, unittest
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from arblab import swing_tests as w


def fair_side(rng, n=200, p0=50.0, s0=30, spread=2.0):
    """A random fair price path (a martingale in [1, 99] that ends at 0 or 100) as a Side, with its mirror image."""
    p = [p0 / 100]
    for _ in range(n - 1):
        x = p[-1]
        step = rng.normal(0, 0.04) * np.sqrt(x * (1 - x)) * 2
        p.append(min(max(x + step, 0.0), 1.0))
    won = int(rng.random() < p[-1])
    mid = np.array(p) * 100
    bid = np.clip(np.round(mid - spread / 2), 1, 98)
    ask = np.clip(bid + spread, 2, 99)
    a = w.Side("nba", "2026-01-15", 0, won, 1, bid.astype(float), ask.astype(float), s0)
    b = w.Side("nba", "2026-01-15", 0, 1 - won, 1, 100 - ask.astype(float), 100 - bid.astype(float), s0)
    a.other, b.other = b, a
    return a, b


class NoPeek(unittest.TestCase):
    def test_future_after_the_lock_does_not_change_the_trade(self):
        """Replace every quote after a locked trade's last fill and flip the result: the trade must not change."""
        rng = np.random.default_rng(1)
        checked = 0
        vs = [v for v in w.variants_a() if v.fam == "core" and v.exit != "half"]
        for t in range(200):
            a, b = fair_side(rng)
            junk, _ = fair_side(rng)
            for v in vs[::7]:
                r = w.run_one(a, v)
                if r is None or any(x != "locked" for x in r[2]):
                    continue
                cut = r[3] + 1
                bid = np.concatenate([a.bid[:cut], junk.bid[cut:]])
                ask = np.concatenate([a.ask[:cut], junk.ask[cut:]])
                c = w.Side(a.lg, a.date, 0, 1 - a.won, 1, bid, ask, a.s0)
                d = w.Side(a.lg, a.date, 0, a.won, 1, 100 - ask, 100 - bid, a.s0)
                c.other, d.other = d, c
                r2 = w.run_one(c, v)
                self.assertIsNotNone(r2, v.key())
                self.assertAlmostEqual(r2[0], r[0], msg=v.key())
                checked += 1
        self.assertGreater(checked, 100)


class FairPricesAverageZero(unittest.TestCase):
    def test_frictionless_lock_is_zero_on_martingales(self):
        rng = np.random.default_rng(7)
        sides = []
        for g in range(4000):
            a, b = fair_side(rng, spread=0.0)
            a.gid = b.gid = g
            sides += [a, b]
        rows = w.frictionless(sides, margins=(3, 10), exits=("hold",))
        v = np.array([r["v"] for r in rows])
        se = v.std() / np.sqrt(v.size) * 2       # two sides per game are mirror images
        self.assertLess(abs(v.mean()), 3 * se + 0.3)

    def test_fee_rounds_up_per_order(self):
        self.assertEqual(float(w.fee(0.07, 50)), 2.0)       # 1.75c rounds up to 2c on a 1-contract order
        self.assertEqual(float(w.fee(0.0175, 50)), 1.0)
        self.assertAlmostEqual(float(w.fee(0.07, 50, 10)), 1.8)


if __name__ == "__main__":
    unittest.main()


class Round2(unittest.TestCase):
    def test_buy_fills_after_the_signal_and_respects_the_limit(self):
        from arblab import swing_more as s2
        a = w.Side("nba", "2026-01-15", 0, 1, 1, np.array([40., 50, 60]), np.array([42., 52, 62]), 0)
        self.assertEqual(s2.buy(a, 0), None)                # next ask 52 > 42 + 3: no fill
        a.ask[1] = 44
        k, cost = s2.buy(a, 0)
        self.assertEqual(k, 1)
        self.assertAlmostEqual(cost, 44 + 2)                # 0.07 x .44 x .56 = 1.72c, rounded up to 2c

    def test_empty_book_at_the_end_is_the_result(self):
        from arblab import swing_more as s2
        a = w.Side("nba", "2026-01-15", 0, 1, 1, np.array([90., 97, np.nan]), np.array([92., 99, np.nan]), 0)
        self.assertEqual(s2.settle_fill(a)[-1], 100.0)
        self.assertEqual(s2.bid_at(a, 2), 100.0)


class Round3(unittest.TestCase):
    def test_team_labels_match_espn(self):
        from arblab import swing_moments as sm
        e = dict(home="VGK", away="LAK", home_loc="Vegas", away_loc="Los Angeles", home_name="Vegas Golden Knights",
                 away_name="Los Angeles Kings")
        self.assertEqual(sm._side_of("VGK Golden Knights", e), "h")
        self.assertEqual(sm._side_of("Los Angeles K", e), "a")
        self.assertEqual(sm._side_of("Seattle", e), None)

    def test_entry_waits_a_minute_after_the_play(self):
        from arblab import swing_moments as sm
        s = w.Side("nhl", "2026-01-15", 0, 1, 1, np.array([40.] * 10), np.array([42.] * 10), 0, t0=1000)
        self.assertEqual(sm.index_after(s, 1000), 1)       # quote stamped 1060 is the first one 60 s after
        self.assertEqual(sm.index_after(s, 1001), 2)
