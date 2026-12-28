import unittest

import numpy as np

from arblab import linked_tests as lt
from arblab.linked_tests import INF, Contract, Group


def group(contracts, bids, asks, family="weather"):
    ts = np.arange(len(bids)) * 60 + 1_000_000
    g = Group("K", family, contracts, ts, np.array(bids, float), np.array(asks, float))
    g.exhaustive = lt.exhaustive(contracts)
    return g


WEATHER = [Contract("lo", -INF, 40, "no", "40 or below"), Contract("mid", 41, 42, "yes", "41-42"),
           Contract("hi", 43, INF, "no", "43 or above")]


class Intervals(unittest.TestCase):
    def test_weather_strikes(self):
        self.assertEqual(lt.interval({"strike_type": "less", "cap": 41.0}, 1.0), (-INF, 40))
        self.assertEqual(lt.interval({"strike_type": "between", "floor": 41.0, "cap": 42.0}, 1.0), (41, 42))
        self.assertEqual(lt.interval({"strike_type": "greater", "floor": 48.0}, 1.0), (49, INF))

    def test_crypto_strikes_line_up(self):
        above = lt.interval({"strike_type": "greater", "floor": 39099.99}, 0.01)
        bucket = lt.interval({"strike_type": "between", "floor": 39100.0, "cap": 39199.99}, 0.01)
        below = lt.interval({"strike_type": "less", "cap": 39100.0}, 0.01)
        self.assertEqual(above[0], bucket[0])
        self.assertEqual(below[1] + 1, above[0])

    def test_exhaustive(self):
        self.assertTrue(lt.exhaustive(WEATHER))
        self.assertFalse(lt.exhaustive(WEATHER[:2]))


class Locks(unittest.TestCase):
    def test_fee_rounds_up_per_order(self):
        self.assertAlmostEqual(float(lt.fee(0.5, 1)), 0.02)
        self.assertAlmostEqual(float(lt.fee(0.5, 10)), 0.018)
        self.assertAlmostEqual(float(lt.fee(0.02, 1)), 0.01)

    def test_cover_finds_cheap_basket(self):
        # asks 20 + 30 + 20 = 70c, fees 2c + 2c + 2c: locks 24c
        g = group(WEATHER, [[0.1, 0.2, 0.1]] * 3, [[0.2, 0.3, 0.2]] * 3)
        self.assertAlmostEqual(float(lt.cover_screen(g)[0]), 0.24, places=6)
        cost, legs = lt.best_cover(g, 0)
        self.assertAlmostEqual(1 - cost, 0.24, places=6)
        self.assertEqual(len(legs), 3)

    def test_disjoint_sells_rich_basket(self):
        # bids 40 + 40 + 40 = 120c: NO on all three costs 180c + fees, pays at least $2
        g = group(WEATHER, [[0.4, 0.4, 0.4]] * 2, [[0.45, 0.45, 0.45]] * 2)
        v, legs = lt.best_disjoint(g, 0)
        self.assertAlmostEqual(v, 1.2 - 3 * 0.02 - 1, places=6)
        self.assertAlmostEqual(float(lt.disjoint_screen(g)[0]), v, places=6)

    def test_nest_ladder(self):
        cs = [Contract("a90", 91, INF, "yes", "above 90"), Contract("a100", 101, INF, "no", "above 100")]
        # above 100 bid 50c while above 90 asks 40c: YES 90 + NO 100 costs 40 + 50 + fees
        g = group(cs, [[0.35, 0.5]] * 3, [[0.4, 0.55]] * 3, family="btc")
        hits = lt.replay(g)
        nest = [h for h in hits if h.kind == "nest"]
        self.assertEqual(len(nest), 1)
        self.assertAlmostEqual(nest[0].real, 1 - 0.42 - 0.52, places=6)
        self.assertTrue(nest[0].payout_ok)

    def test_touch_market_is_only_the_big_leg(self):
        touch = Contract("max", 101, INF, "yes", "touches 100", touch=True)
        level = Contract("lvl", 101, INF, "yes", "above 100 at the end")
        self.assertEqual(lt.nest_pairs([touch, level]), [(0, 1)])

    def test_no_lock_in_fair_book(self):
        g = group(WEATHER, [[0.29, 0.39, 0.29]] * 3, [[0.31, 0.41, 0.31]] * 3)
        self.assertEqual(lt.replay(g), [])

    def test_lock_gone_next_minute_is_not_real(self):
        g = group(WEATHER, [[0.1, 0.2, 0.1], [0.3, 0.4, 0.3]], [[0.2, 0.3, 0.2], [0.32, 0.42, 0.32]])
        hits = lt.replay(g)
        self.assertEqual(len(hits), 1)
        self.assertGreater(hits[0].seen, 0)
        self.assertLess(hits[0].real, 0)


if __name__ == "__main__":
    unittest.main()


class Calendar(unittest.TestCase):
    def ladder(self, front_res, back_res):
        from arblab import calendar_tests as ct  # noqa: F401
        day = 86400
        f = {"label": "Jan 15", "deadline": 100 * day, "result": front_res, "fee_rate": 0.0,
             "history": [[93 * day - 3600, 0.40]]}
        b = {"label": "Jan 31", "deadline": 116 * day, "result": back_res, "fee_rate": 0.0,
             "history": [[93 * day - 3600, 0.43]]}
        return [{"slug": "x", "title": "X by ...?", "rungs": [f, b]}]

    def test_window_pays_two_dollars(self):
        from arblab import calendar_tests as ct
        r = ct.pairs(self.ladder("no", "yes"), 7, 0.0)[0]
        self.assertTrue(r["in_window"])
        self.assertAlmostEqual(r["calendar"], 2 - 0.60 - 0.43)

    def test_outside_window_loses_the_spread(self):
        from arblab import calendar_tests as ct
        for fr, br in (("yes", "yes"), ("no", "no")):
            r = ct.pairs(self.ladder(fr, br), 7, 0.0)[0]
            self.assertAlmostEqual(r["calendar"], 1 - 0.60 - 0.43)

    def test_stale_price_is_skipped(self):
        from arblab import calendar_tests as ct
        lad = self.ladder("no", "yes")
        lad[0]["rungs"][0]["history"] = [[0, 0.4]]
        self.assertEqual(ct.pairs(lad, 7, 0.0), [])


class MakerBaskets(unittest.TestCase):
    def test_day_window(self):
        from arblab import maker_baskets as mb
        a, b = mb.day_window("26DEC20")
        self.assertEqual(b - a, 8 * 3600)
        self.assertEqual(a % 86400, 15 * 3600)
