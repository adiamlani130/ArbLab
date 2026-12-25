"""ArbLab's exported strategies running on the trading engine, decided by ArbLab's own code.

Skipped when the ``arblab`` package (the repository's ``arblab/`` folder) isn't importable.
"""
import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path

from arbtrade.config import Config
from arbtrade.core.clock import SimClock
from arbtrade.core.types import Venue
from arbtrade.engine import Engine
from arbtrade.marketdata.feeds import MarketData
from arbtrade.pairs import Pair, save_pairs
from arbtrade.strategy.loader import import_arblab, load
from arbtrade.universe import PublicData

from .helpers import K, P, set_book

try:
    arblab = import_arblab()
    HAVE = hasattr(arblab, "arb_live")
except ImportError:
    HAVE = False

KA, KB = "KXNBAGAME-26DEC25SASNYK-NYK", "KXNBAGAME-26DEC25SASNYK-SAS"
PM = "aec-nba-sas-nyk-2026-12-25"


class FakePublic:
    milestone_for = staticmethod(PublicData.milestone_for)

    def __init__(self, start: float):
        occ = datetime.fromtimestamp(start + 150 * 60, tz=timezone.utc).isoformat()
        self.event = {"event_ticker": "KXNBAGAME-26DEC25SASNYK", "title": "San Antonio at New York",
                      "markets": [{"ticker": KA, "yes_sub_title": "New York", "occurrence_datetime": occ},
                                  {"ticker": KB, "yes_sub_title": "San Antonio", "occurrence_datetime": occ}]}

    async def kalshi_milestones(self, **kw):
        return []

    async def kalshi_events(self, series, **kw):
        return [self.event]


def lock_doc(**params):
    return {"format": "arblab.strategy/1", "kind": "arb", "name": "NBA lock",
            "rule": {"strategy": "lock", "params": {"legA": "best", "legB": "best", "minEdge": 1, **params},
                     "window": "all", "leagues": [{"id": "nba", "series": "KXNBAGAME"}]},
            "execution": {"delay_samples": 0, "grid_seconds": 60, "exec": "market", "contracts": 1,
                          "poly_fee": "us", "poly_half_spread": 1}}


@unittest.skipUnless(HAVE, "arblab package not importable")
class ArbLabLock(unittest.TestCase):
    def build(self, verified=True):
        clock = SimClock()
        home = Path(tempfile.mkdtemp())
        save_pairs(home / "pairs.toml", [Pair("nba-sas-nyk", KA, KB, PM, polymarket_yes="b", league="nba",
                                              kalshi_event="KXNBAGAME-26DEC25SASNYK", team_a="New York",
                                              team_b="San Antonio", verified=verified)])
        start = clock.now() + 1800
        loaded = asyncio.run(load(lock_doc(), home=home, public=FakePublic(start), now=clock.now()))
        return clock, home, loaded

    def test_the_shipped_lab_export_example_loads(self):
        import json
        doc = json.loads((Path(__file__).resolve().parents[1] / "strategies" / "nba-lock-lab-export.arblab.json").read_text())
        clock = SimClock()
        home = Path(tempfile.mkdtemp())
        save_pairs(home / "pairs.toml", [Pair("nba-sas-nyk", KA, KB, PM, polymarket_yes="b", league="nba",
                                              kalshi_event="KXNBAGAME-26DEC25SASNYK")])
        loaded = asyncio.run(load(doc, home=home, public=FakePublic(clock.now() + 1800), now=clock.now()))
        self.assertEqual(len(loaded.strategy.games), 1)

    def test_loads_one_game_and_needs_verified_pairs_for_live(self):
        _, _, loaded = self.build(verified=False)
        self.assertEqual(loaded.strategy.kind, "arb:rule")
        self.assertEqual(len(loaded.strategy.games), 1)
        self.assertEqual(loaded.live_blockers, ["pair not verified: nba-sas-nyk"])
        self.assertEqual({k.venue for k in loaded.strategy.markets()}, {Venue.KALSHI, Venue.POLYMARKET_US})

    def test_a_lock_the_backtest_would_take_is_executed_as_one_complete_set(self):
        clock, home, loaded = self.build()

        async def go():
            md = MarketData(clock)
            e = Engine(Config(), [loaded], home=home / "run", clock=clock, md=md, feeds=False)
            await e.start_strategies()
            # NYK YES 40c on Kalshi; SAS (Polymarket YES) 48/50: 40 + 2 fee + 50 + 2 fee = 94c for $1
            set_book(md, K, KA, [(38, 100)], [(60, 100)])
            set_book(md, K, KB, [(57, 100)], [(41, 100)])
            set_book(md, P, PM, [(48, 100)], [(50, 100)])
            for b in list(md.books.values()):
                await md.publish(b)
            for _ in range(100):
                await asyncio.sleep(0)
            return e
        e = asyncio.run(go())
        s = e.strategies[0]
        self.assertEqual(s.stats.complete, 1, [g.actions for g in s.games])
        self.assertEqual(e.accounts[K].position(next(iter(e.accounts[K].positions))).contracts, D(1))
        self.assertEqual(len(e.accounts[P].open_positions()), 1)
        # the Polymarket leg bought SAS: YES on the slug (SAS is listed first = YES)
        self.assertEqual(e.accounts[P].open_positions()[0].held.value, "yes")


if __name__ == "__main__":
    unittest.main()


def game_doc():
    return {"format": "arblab.strategy/1", "kind": "game", "name": "Back the pre-game favorite",
            "rule": {"leagues": ["nba"], "moment": "pre", "side": "fav", "params": {}, "exit": {},
                     "pmin": 1, "pmax": 99, "filters": []}}


@unittest.skipUnless(HAVE, "arblab package not importable")
class ArbLabGameRule(unittest.TestCase):
    def test_pre_game_rule_buys_the_favorite_at_the_snapshot_ask(self):
        clock = SimClock()
        home = Path(tempfile.mkdtemp())
        sched = clock.now() + 400
        loaded = asyncio.run(load(game_doc(), home=home, public=FakePublic(sched), now=clock.now()))
        self.assertEqual(len(loaded.strategy.games), 1)

        async def go():
            md = MarketData(clock)
            e = Engine(Config(), [loaded], home=home / "run", clock=clock, md=md, feeds=False)
            await e.start_strategies()
            set_book(md, K, KA, [(60, 100)], [(38, 100)])    # NYK 60/62: the favorite
            set_book(md, K, KB, [(38, 100)], [(60, 100)])    # SAS 38/40
            for b in list(md.books.values()):
                await md.publish(b)
            clock.advance(130)                                # now 4.5 minutes before the start
            set_book(md, K, KA, [(60, 100)], [(38, 100)])    # same prices, fresh books
            set_book(md, K, KB, [(38, 100)], [(60, 100)])
            for s in e.strategies:
                await e.dispatch(s, s.on_timer(clock.now()))
            for _ in range(50):
                await asyncio.sleep(0)
            return e
        e = asyncio.run(go())
        orders = list(e.oms.orders.values())
        self.assertEqual(len(orders), 1, [g.actions for g in e.strategies[0].games])
        o = orders[0]
        self.assertEqual(str(o.request.instrument), f"kalshi:{KA}:yes")
        self.assertEqual(o.status.value, "filled")
