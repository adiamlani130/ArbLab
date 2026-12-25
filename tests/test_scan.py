"""Offline checks for the live scanners (arblab.scan): sizing, linked markets, the catalog, and the arb strategy file."""
import json
import unittest
from pathlib import Path

import pandas as pd

from arblab import arb
from arblab.scan import bankroll, relations, scan
from arblab.scan.catalog import STRATEGIES
from arblab.scan.fees import kalshi_series_fee, poly_intl_fee
from arblab.strategy import Strategy, StrategyError

ROOT = Path(__file__).resolve().parents[1]


class Sizing(unittest.TestCase):
    def tearDown(self):
        bankroll.set_bankroll(100, 100)

    def test_bankroll_drives_size(self):
        legs = [{"price": 0.40, "depth": 1000, "series": "KXNBAGAME"}, {"price": 0.55, "depth": 1000, "series": "KXNBAGAME"}]
        fee = lambda leg, k: kalshi_series_fee(leg["price"], k)
        bankroll.set_bankroll(kalshi=100)
        small = scan._size_legs(legs, 1.0, "kalshi", fee)["sets"]
        bankroll.set_bankroll(kalshi=1000)
        big = scan._size_legs(legs, 1.0, "kalshi", fee)["sets"]
        self.assertGreater(big, small)
        # every leg fits 2% of the bankroll, fee included
        self.assertLessEqual(big * 0.55 + kalshi_series_fee(0.55, big), 1000 * bankroll.RISK + 1e-9)

    def test_fees_round_up(self):
        self.assertEqual(kalshi_series_fee(0.5, 1), 0.02)          # 0.0175 -> 2 cents
        self.assertAlmostEqual(poly_intl_fee(0.5, 10, 0.05), 0.125)


class Relations(unittest.TestCase):
    def test_winner_spread_total(self):
        g = pd.DataFrame([
            {"kind": "ml", "team": "PHI", "floor_strike": None, "ticker": "ML-PHI"},
            {"kind": "ml", "team": "BOS", "floor_strike": None, "ticker": "ML-BOS"},
            {"kind": "spread", "team": "PHI", "floor_strike": 5.5, "ticker": "SP-PHI5"},
            {"kind": "total", "team": "", "floor_strike": 210.5, "ticker": "TO-210"},
            {"kind": "total", "team": "", "floor_strike": 220.5, "ticker": "TO-220"},
        ])
        rel = set(relations.game_relations(g))
        self.assertIn(("pair", "ML-PHI", "ML-BOS"), rel)
        self.assertIn(("nested", "ML-PHI", "SP-PHI5"), rel)        # PHI by 6+ implies PHI wins
        self.assertIn(("exclusive", "SP-PHI5", "ML-BOS"), rel)
        self.assertIn(("nested", "TO-210", "TO-220"), rel)          # over 220 implies over 210


class Catalog(unittest.TestCase):
    def test_every_pattern_has_a_reason_and_a_source(self):
        for s in STRATEGIES:
            self.assertTrue(s["mechanism"] and s["source"], s["name"])
            if not s["scanned"]:
                self.assertTrue(s.get("why_not"), s["name"])

    def test_no_personal_settings_in_package(self):
        for p in (ROOT / "arblab").rglob("*.py"):
            text = p.read_text()
            self.assertNotIn("70.0, \"poly\": 35.0", text, p)


class ArbStrategyFile(unittest.TestCase):
    DOC = {"format": "arblab.strategy/1", "kind": "arb", "name": "test lock",
           "rule": {"strategy": "lock", "params": {"legA": "best", "legB": "best", "minEdge": 1}, "window": "all",
                    "leagues": [{"id": "nba", "series": "KXNBAGAME"}]},
           "execution": {"delay_samples": 1, "grid_seconds": 300, "exec": "market", "contracts": 10, "poly_fee": "us",
                         "poly_half_spread": 1, "poly_blackout_min": 10, "paper": True}}

    def test_round_trip_matches_engine(self):
        s = Strategy.load(json.loads(json.dumps(self.DOC)))
        self.assertEqual(s.series(), ["KXNBAGAME"])
        o = s.arb_options()
        self.assertEqual((o["delay"], o["polyFee"], o["halfSpread"]), (1, "us", 1))
        games = arb.load(["nba"], step=300)
        a = arb.run(games, "lock", **o)
        b = arb.run(games, "lock", legA="best", legB="best", minEdge=1)
        self.assertEqual([(t["game"]["event"], t["i"], t["net"]) for t in a], [(t["game"]["event"], t["i"], t["net"]) for t in b])

    def test_rejects_unknown(self):
        bad = json.loads(json.dumps(self.DOC)); bad["rule"]["strategy"] = "martingale"
        with self.assertRaises(StrategyError):
            Strategy.load(bad)
        bad = json.loads(json.dumps(self.DOC)); bad["rule"]["params"]["peek"] = 1
        with self.assertRaises(StrategyError):
            Strategy.load(bad)


if __name__ == "__main__":
    unittest.main()
