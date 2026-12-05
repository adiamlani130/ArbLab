"""Ladder arbitrage math (analysis/ladders.py): a real lock is found, fees can erase it, and a consistent ladder
shows nothing. Run: python -m unittest discover tests"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "analysis"))
import ladders as LD

def rung(k, d="up", tk=None): return dict(ticker=tk or f"T{k}", strike=k, dir=d, result="no")

class Ladders(unittest.TestCase):
    def test_inverted_above_ladder_is_a_lock(self):
        r = [rung(100), rung(110), rung(120)]
        # "above 100" asks 40 while "above 110" bids 50: buy YES 100 at 40 + NO 110 at 50 = 90c for a $1+ payoff
        q = {"T100": {0: (38, 40)}, "T110": {0: (50, 52)}, "T120": {0: (20, 22)}}
        got = LD.lock_pairs(r, q, 0)
        self.assertEqual([(a, b) for a, b, *_ in got], [("T100", "T110")])
        self.assertGreater(got[0][2], 5)

    def test_fees_can_erase_a_one_cent_gap(self):
        r = [rung(100), rung(110), rung(120)]
        q = {"T100": {0: (48, 50)}, "T110": {0: (51, 53)}, "T120": {0: (20, 22)}}      # gross 1c, fees ~3.5c
        self.assertEqual(LD.lock_pairs(r, q, 0), [])

    def test_consistent_ladders_show_nothing_both_directions(self):
        up = [rung(100), rung(110), rung(120)]
        q = {"T100": {0: (70, 72)}, "T110": {0: (50, 52)}, "T120": {0: (20, 22)}}
        self.assertEqual(LD.lock_pairs(up, q, 0), [])
        down = [rung(100, "down"), rung(110, "down"), rung(120, "down")]
        q = {"T100": {0: (20, 22)}, "T110": {0: (50, 52)}, "T120": {0: (70, 72)}}
        self.assertEqual(LD.lock_pairs(down, q, 0), [])

    def test_inverted_below_ladder_buys_yes_on_the_higher_cap(self):
        down = [rung(100, "down"), rung(110, "down"), rung(120, "down")]
        q = {"T100": {0: (60, 62)}, "T110": {0: (30, 32)}, "T120": {0: (75, 77)}}    # "below 100" bid 60 > "below 110" ask 32
        got = LD.lock_pairs(down, q, 0)
        self.assertIn(("T110", "T100"), [(a, b) for a, b, *_ in got])

if __name__ == "__main__":
    unittest.main()
