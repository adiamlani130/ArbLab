import math
import unittest

import numpy as np

from arblab import hedge_tests as ht


def game(kA, pA, start_i=2, won=0):
    """kA: list of (bid, ask) for Kalshi team A (team B mirrored); pA: list of (bid, ask) on Polymarket US for team A."""
    n = len(kA)
    kb = np.array([[b for b, a in kA], [100 - a for b, a in kA]], float)
    ka = np.array([[a for b, a in kA], [100 - b for b, a in kA]], float)
    b = np.array([x for x, _ in pA], float)
    a = np.array([y for _, y in pA], float)
    return ht.Game("2026-03-01", start=start_i * 60, t0=0, won=won, kb=kb, ka=ka,
                   pb=np.array([b, 100 - a]), pa=np.array([a, 100 - b]), name="A v B")


class Fees(unittest.TestCase):
    def test_rounds_up_per_order(self):
        self.assertEqual(ht.fee(0.07, 50, 1), 2)          # 1.75c -> 2c
        self.assertAlmostEqual(ht.fee(0.07, 50, 10), 1.8)  # 17.5c -> 18c over 10
        self.assertEqual(ht.fee(0.0, 50, 10), 0)


class Ideas(unittest.TestCase):
    def test_make_on_poly_fills_and_hedges(self):
        # Kalshi B asks 100-57=43, +1.8 fee = 44.8; bid A on Poly at floor(100-44.8-1)=54 under the 57 ask; ask 54 next.
        g = game([(57, 58)] * 4, [(54, 57), (50, 54), (50, 54), (50, 54)])
        t = ht.make(g, "poly", 1, "all", 0, 10)
        self.assertTrue(t["hedged"])
        self.assertEqual(t["x"], 54)
        self.assertAlmostEqual(t["net"], 100 - 54 - 44.8)

    def test_make_no_fill_when_ask_stays_above(self):
        g = game([(57, 58)] * 4, [(54, 57)] * 4)
        self.assertIsNone(ht.make(g, "poly", 1, "all", 0, 10))

    def test_lock_uses_prices_at_fill_time(self):
        g = game([(40, 41), (55, 56)], [(45, 47), (45, 47)])
        # minute 0: A 47+1.8 on Poly, B 60+1.7 on Kalshi: no lock. Minute 1: B 45+1.8: lock of 4.4c
        t = ht.lock(g, "all", 0, 10)
        self.assertIsNotNone(t)
        self.assertGreater(t["net"], 0)

    def test_shift_moves_poly(self):
        raw = dict(k=[dict(bid=[40, 41, 42], ask=[41, 42, 43]), dict(bid=[57, 56, 55], ask=[60, 59, 58])],
                   pb=[39, 40, 41], pa=[41, 42, 43], date="2026-03-01", start=60, t0=0, won=0, names=["A", "B"])
        g = ht._prepare(raw, 1)
        self.assertTrue(math.isnan(g.pa[0, 0]))
        self.assertEqual(g.pa[0, 1], 41)
        g = ht._prepare(raw, -1)
        self.assertEqual(g.pa[0, 0], 42)
        self.assertTrue(math.isnan(g.pa[0, 2]))

    def test_holm(self):
        self.assertEqual(ht.holm([0.01, 0.04, 0.5]), [0.03, 0.08, 0.5])


if __name__ == "__main__":
    unittest.main()
