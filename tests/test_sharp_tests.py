import unittest

import numpy as np

from arblab import hedge_tests as ht
from arblab import sharp_tests as st


def item(ka_a, kb_a, fair_a, won=0, date="2026-11-01"):
    n = st.BEFORE + 1
    ka = np.array([[ka_a] * n, [100 - kb_a] * n], float)
    kb = np.array([[kb_a] * n, [100 - ka_a] * n], float)
    nan = np.full((2, n), np.nan)
    g = ht.Game(date, start=st.BEFORE * 60, t0=0, won=won, kb=kb, ka=ka, pb=nan, pa=nan, name="A v B")
    return dict(g=g, league="nba", fc=(fair_a, 100 - fair_a), fo=(fair_a, 100 - fair_a), a_home=True)


class BookLines(unittest.TestCase):
    def test_fair_removes_margin(self):
        a, b = st.fair(-110, -110)
        self.assertAlmostEqual(a, 50)
        a, b = st.fair(-200, 170)
        self.assertAlmostEqual(a + b, 100)
        self.assertGreater(a, 64)

    def test_team_match(self):
        raw = dict(start=1_000_000, names=["Los Angeles C", "Golden State"], codes=["LAC", "GSW"])
        odds = [dict(ts=1_000_000 + 600, home="Golden State", away="LA", home_abbr="GS", away_abbr="LAC"),
                dict(ts=1_000_000 + 600, home="Boston", away="Miami", home_abbr="BOS", away_abbr="MIA")]
        r, a_home = st.match(raw, odds)
        self.assertEqual(r["home"], "Golden State")
        self.assertFalse(a_home)
        self.assertIsNone(st.match(dict(raw, start=raw["start"] + 6 * 3600), odds))


class Trade(unittest.TestCase):
    def test_buys_only_past_the_buffer_and_pays_fees(self):
        # A asks 40 on Kalshi; 10 contracts pay ceil(0.07*10*.4*.6*100)=17c -> 1.7c each; all-in 41.7 vs fair 45.
        it = item(40, 39, 45, won=0)
        rows = st.value_bets([it], "kalshi", st.BEFORE - 1, 3, 10)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0][1], 100 - 41.7)
        self.assertEqual(st.value_bets([it], "kalshi", st.BEFORE - 1, 4, 10), [])

    def test_split_dates(self):
        it = item(40, 39, 45, date="2026-05-01")
        self.assertEqual(st.value_bets([it], "kalshi", st.BEFORE - 1, 0, 10, since=st.SPLIT), [])


if __name__ == "__main__":
    unittest.main()
