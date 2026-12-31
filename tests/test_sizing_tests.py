import itertools
import unittest

import numpy as np

from arblab import hedge_tests as ht
from arblab import sizing_tests as st


def game(kA, pA, start_i=2, won=0):
    kb = np.array([[b for b, a in kA], [100 - a for b, a in kA]], float)
    ka = np.array([[a for b, a in kA], [100 - b for b, a in kA]], float)
    b = np.array([x for x, _ in pA], float)
    a = np.array([y for _, y in pA], float)
    return ht.Game("2026-09-01", start=start_i * 60, t0=0, won=won, kb=kb, ka=ka,
                   pb=np.array([b, 100 - a]), pa=np.array([a, 100 - b]), name="A v B")


class Algebra(unittest.TestCase):
    def test_no_split_wins_both_ways_when_pair_costs_a_dollar_or_more(self):
        for x, y in [(71.5, 33.6), (50, 50), (90, 10.5)]:
            for a, b in itertools.product(range(1, 30), repeat=2):
                C = a * x + b * y
                self.assertFalse(100 * a > C and 100 * b > C, (x, y, a, b))

    def test_equal_split_is_best_when_pair_is_under_a_dollar(self):
        x, y = 60, 37                                   # 97c: 3c sure profit per pair
        best = max(((min(100 * a, 100 * b) - a * x - b * y) / (a + b), a, b)
                   for a, b in itertools.product(range(1, 21), repeat=2))
        self.assertEqual(best[1], best[2])

    def test_hedge_sizes(self):
        self.assertEqual(st.hedge_size("equal", 10, 70, 35), 10)
        self.assertEqual(st.hedge_size("half", 10, 70, 35), 5)
        # lose nothing if the hedge team wins: 100b >= 700 + 35b -> b >= 10.77
        self.assertEqual(st.hedge_size("breakeven", 10, 70, 35), 11)


class HedgeGame(unittest.TestCase):
    def test_hold_and_equal_hedge(self):
        # A is the favourite at 70/71 before the start; in the game A jumps to 90/91, so B costs 10 on Kalshi.
        g = game([(70, 71), (70, 71), (90, 91), (90, 91), (90, 91)], [(np.nan, np.nan)] * 5, won=0)
        hold = st.hedge_game(g, "fav", ("lock", 0), "hold", "kalshi")
        fee71 = ht.fee(ht.K_TAKER, 71, 10)
        self.assertAlmostEqual(hold["net"], 100 - 71 - fee71)
        eq = st.hedge_game(g, "fav", ("lock", 0), "equal", "kalshi")
        self.assertTrue(eq["hedged"])
        self.assertEqual(eq["b"], 10)
        self.assertAlmostEqual(eq["net"], 100 - 71 - fee71 - 10 - ht.fee(ht.K_TAKER, 10, 10))


if __name__ == "__main__":
    unittest.main()
