"""The live arb runner (arblab.arb_live) must make the backtest's trades when fed the stored prices quote by quote."""
import math
import unittest

from arblab import arb
from arblab.arb_live import ArbDecider, PairTape
from arblab.strategy import Strategy, StrategyError


def strategy(name, params, step=300, **execution):
    return Strategy.load({"format": "arblab.strategy/1", "kind": "arb", "name": name,
                          "rule": {"strategy": name, "params": params, "window": "all", "leagues": ["nba"]},
                          "execution": {"grid_seconds": step, **execution}})


def replay(g, strat):
    """Feed one stored game into a PairTape sample by sample; return the actions in order."""
    tape = PairTape(start=g["start"], step=g["step"], codes=g["codes"], kalshi=("KA", "KB"), poly_slug=g["slug"],
                    poly_fee_rate=g["polyRate"])
    bot = ArbDecider(strat, tape)
    out = []
    for i in range(g["n"]):
        t = g["t0"] + i * g["step"]
        for s in (0, 1):
            tape.push_quote(t, "kalshi", s, g["k"][s]["bid"][i], g["k"][s]["ask"][i])
        tape.push_quote(t, "poly", 0, g["p"][i], g["p"][i])
        out += [(i, a) for a in bot.update(t + 1)]
    return out


CASES = [
    ("lock", {"legA": "best", "legB": "best", "minEdge": 1}, {"delay_samples": 0}),
    ("lock", {"legA": "best", "legB": "best", "minEdge": 1}, {"delay_samples": 1, "exec": "limit"}),
    ("gap", {"buyOn": "kalshi", "gap": 4, "exit": "converge", "close": 1, "hold": 30}, {}),
    ("gap", {"buyOn": "poly", "gap": 3, "exit": "hold"}, {}),
    ("lag", {"leader": "poly", "move": 6, "lag": 4, "minutes": 10, "exit": "time", "hold": 15}, {}),
]


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.games = arb.load(["nba"], step=300)[:120]

    def test_live_matches_backtest(self):
        for name, params, ex in CASES:
            strat = strategy(name, params, **ex)
            o = strat.arb_options()
            want = {t["game"]["event"]: t for t in arb.run(self.games, name, **o)}
            got = 0
            for g in self.games:
                acts = replay(g, strat)
                t = want.get(g["event"])
                if t is None:
                    self.assertEqual(acts, [], (name, g["event"]))
                    continue
                buys = [(i, a) for i, a in acts if a.kind == "buy"]
                legs = [l for l in t["legs"] if l["buy"] is not None]
                self.assertEqual(len(buys), len(legs), (name, g["event"]))
                for (i, a), l in zip(buys, legs):
                    self.assertEqual(i, t["e"], (name, g["event"]))           # sent when the backtest fills
                    self.assertAlmostEqual(a.price * 100, l["buy"], places=6)
                    self.assertEqual(a.side, l["side"])
                sells = [(i, a) for i, a in acts if a.kind == "sell"]
                if t.get("exitAt") is not None:
                    self.assertEqual([(i, round(a.price * 100, 6)) for i, a in sells], [(t["exitAt"], round(t["sell"], 6))])
                elif t["kind"] != "legged":
                    self.assertEqual(sells, [])
                got += 1
            self.assertGreater(got, 0, name)


class Instruments(unittest.TestCase):
    def test_no_on_other_market(self):
        tape = PairTape(start=10_000, step=300, codes=("LAL", "BOS"), kalshi=("T-LAL", "T-BOS"), poly_slug="nba-x")
        bot = ArbDecider(strategy("gap", {"buyOn": "kalshi", "gap": 4}), tape)
        a = bot._action("buy", {"inst": "kalshi_no", "side": 0}, 40, {}, "x")
        self.assertEqual((a.venue, a.market, a.outcome, a.price), ("kalshi", "T-BOS", "no", 0.4))
        p = bot._action("buy", {"inst": "poly", "side": 1}, 61, {}, "x")
        self.assertEqual((p.venue, p.market, p.outcome), ("poly", "nba-x", "BOS"))

    def test_stale_and_grid_checks(self):
        tape = PairTape(start=10_000, step=300)
        tape.push_quote(10_000 - 3600, "kalshi", 0, 40, 42)
        g = tape.game(10_000 - 3600 + 300 * 5)
        self.assertEqual(g["k"][0]["ask"][:4], [42, 42, 42, 42])
        self.assertTrue(math.isnan(g["k"][0]["ask"][4]))                    # older than 3 samples: missing
        with self.assertRaises(StrategyError):
            ArbDecider(strategy("lock", {}, step=60), tape)


if __name__ == "__main__":
    unittest.main()
