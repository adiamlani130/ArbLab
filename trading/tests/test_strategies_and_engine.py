"""Strategies, file loading, pairs and the whole engine running on simulated books."""
import asyncio
import gzip
import json
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from arbtrade.config import Config
from arbtrade.core.clock import SimClock
from arbtrade.core.types import Outcome, Venue
from arbtrade.engine import Engine, LiveNotAllowed
from arbtrade.marketdata.feeds import MarketData
from arbtrade.marketdata.tape import TapeRecorder, read_tape, replay
from arbtrade.pairs import kalshi_event_date, load_pairs, mark_verified, match_game, save_pairs
from arbtrade.strategy.loader import StrategyFileError, parse_arb, read_doc

from .helpers import K, P, inst, set_book

ROOT = Path(__file__).resolve().parents[1]
KA, KB, PM = "KXNBAGAME-26DEC25SASNYK-NYK", "KXNBAGAME-26DEC25SASNYK-SAS", "aec-nba-sas-nyk-2026-12-25"


def arb_doc(mode="taker", **arb):
    sets = [{"name": "NYK K + SAS PM", "legs": [f"kalshi:{KA}:yes", f"polymarket_us:{PM}:yes"]}]
    return {"format": "arblab.strategy/1", "name": "test lock", "kind": "arb",
            "arb": {"mode": mode, "sets": sets, "min_edge_cents": 1, "max_contracts": 3, **arb}}


def books(md, k_ask=45, p_ask=50, depth=100):
    set_book(md, K, KA, [(k_ask - 2, depth)], [(100 - k_ask, depth)])
    set_book(md, P, PM, [(p_ask - 2, depth)], [(100 - p_ask, depth)])


async def settle(engine, rounds=50):
    for _ in range(rounds):
        await asyncio.sleep(0)
        if not engine._tasks:
            return


class Loader(unittest.TestCase):
    def test_envelope_is_checked(self):
        with self.assertRaises(StrategyFileError):
            read_doc({"format": "other", "name": "x", "kind": "arb"})
        with self.assertRaises(StrategyFileError):
            read_doc({"format": "arblab.strategy/1", "name": "", "kind": "arb"})

    def test_arb_block_becomes_a_strategy_with_cents_converted(self):
        l = parse_arb(arb_doc(max_slippage_cents=1, execution={"hedge_max_loss_cents": 3}))
        s = l.strategy
        self.assertEqual(s.kind, "arb:taker")
        self.assertEqual(s.p.min_edge, D("0.01"))
        self.assertEqual(s.p.policy.max_hedge_loss, D("0.03"))
        self.assertEqual(s.p.max_slippage, D("0.01"))
        self.assertEqual(l.live_blockers, ["set not verified: NYK K + SAS PM"])

    def test_bad_sets_are_refused(self):
        bad = arb_doc()
        bad["arb"]["sets"][0]["legs"] = [f"kalshi:{KA}:yes"]
        with self.assertRaises(StrategyFileError):
            parse_arb(bad)
        bad["arb"]["sets"][0]["legs"] = [f"kalshi:{KA}:yes", f"kalshi:{KA}:no"]
        with self.assertRaises(StrategyFileError):
            parse_arb(bad)

    def test_every_example_strategy_loads(self):
        home = Path(tempfile.mkdtemp())
        save_pairs(home / "pairs.toml", [match_game("nba", Pairs.EVENT, [{"slug": PM}])])
        for f in sorted((ROOT / "strategies").glob("*.arblab.json")):
            doc = read_doc(f)
            if doc["kind"] == "arb" and "arb" in doc:     # lab exports are covered in test_arblab_bridge
                with self.subTest(f.name):
                    self.assertTrue(parse_arb(doc, base_dir=f.parent, home=home).strategy.sets)


class Pairs(unittest.TestCase):
    EVENT = {"event_ticker": "KXNBAGAME-26DEC25SASNYK", "title": "San Antonio at New York",
             "markets": [{"ticker": KA, "yes_sub_title": "New York"}, {"ticker": KB, "yes_sub_title": "San Antonio"}]}

    def test_dates_from_event_tickers(self):
        self.assertEqual(str(kalshi_event_date("KXNBAGAME-26DEC25SASNYK")), "2026-12-25")

    def test_match_uses_date_league_and_both_teams_and_finds_the_yes_side(self):
        poly = [{"slug": "aec-nba-sas-nyk-2026-12-26"}, {"slug": "aec-nhl-sas-nyk-2026-12-25"},
                {"slug": PM, "title": "Spurs vs Knicks"}]
        p = match_game("nba", self.EVENT, poly)
        self.assertEqual(p.polymarket_us, PM)
        self.assertEqual(p.kalshi_a, KA)                       # sorted: NYK before SAS
        self.assertEqual(p.polymarket_yes, "b")                # first team in the slug (SAS) is YES = team B
        self.assertFalse(p.verified)

    def test_match_reads_team_sides_when_codes_and_slug_differ(self):
        # Polymarket US now lists games as aec-nba-den-gs-2026-12-25-v2 with its own team codes.
        ev = {"event_ticker": "KXNBAGAME-26DEC25DENGSW", "title": "Denver at Golden State",
              "markets": [{"ticker": "KXNBAGAME-26DEC25DENGSW-DEN", "yes_sub_title": "Denver"},
                          {"ticker": "KXNBAGAME-26DEC25DENGSW-GSW", "yes_sub_title": "Golden State"}]}
        sides = [{"long": True, "team": {"abbreviation": "den", "displayAbbreviation": "DEN", "name": "Denver Nuggets"}},
                 {"long": False, "team": {"abbreviation": "gs", "displayAbbreviation": "GS", "name": "Golden State Warriors"}}]
        poly = [{"slug": "aec-nba-den-gs-2026-12-26-v2", "marketSides": sides},
                {"slug": "aec-nba-den-gs-2026-12-25-v2", "marketSides": sides}]
        p = match_game("nba", ev, poly)
        self.assertEqual(p.polymarket_us, "aec-nba-den-gs-2026-12-25-v2")
        self.assertEqual(p.polymarket_yes, "a")                # Denver (team A) is the long side
        flipped = [dict(sides[1], long=True), dict(sides[0], long=False)]
        p = match_game("nba", ev, [{"slug": "aec-nba-gs-den-2026-12-25-v2", "marketSides": flipped}])
        self.assertEqual(p.polymarket_yes, "b")

    def test_no_match_without_both_teams(self):
        self.assertIsNone(match_game("nba", self.EVENT, [{"slug": "aec-nba-sas-bos-2026-12-25"}]))

    def test_sets_pay_one_dollar_in_every_outcome(self):
        p = match_game("nba", self.EVENT, [{"slug": PM}])
        for s in p.sets():
            for winner in ("a", "b"):
                paid = 0
                for leg in s.legs:
                    if leg.venue is Venue.KALSHI:
                        team = "a" if leg.market == p.kalshi_a else "b"
                        paid += (team == winner) == (leg.outcome is Outcome.YES)
                    else:
                        paid += (winner == p.polymarket_yes) == (leg.outcome is Outcome.YES)
                self.assertEqual(paid, 1, f"{s.name} pays {paid} if {winner} wins")

    def test_file_round_trip_and_verify(self):
        path = Path(tempfile.mkdtemp()) / "pairs.toml"
        p = match_game("nba", self.EVENT, [{"slug": PM}])
        save_pairs(path, [p], "# header")
        loaded = load_pairs(path)
        self.assertEqual(loaded, [p])
        save_pairs(path, mark_verified(loaded, p.id))
        self.assertTrue(load_pairs(path)[0].verified)

    def test_pairs_feed_an_arb_strategy(self):
        home = Path(tempfile.mkdtemp())
        p = match_game("nba", self.EVENT, [{"slug": PM}])
        save_pairs(home / "pairs.toml", [p])
        doc = {"format": "arblab.strategy/1", "name": "x", "kind": "arb",
               "arb": {"pairs": {"file": "pairs.toml", "families": ["cross"]}}}
        l = parse_arb(doc, home=home)
        self.assertEqual(len(l.strategy.sets), 4)
        self.assertEqual(len(l.live_blockers), 4)
        save_pairs(home / "pairs.toml", mark_verified([p], p.id))
        self.assertEqual(parse_arb(doc, home=home).live_blockers, [])


class EngineTest(unittest.TestCase):
    def make(self, doc=None, **kw):
        clock = SimClock()
        md = MarketData(clock)
        cfg = Config(mode="paper")
        e = Engine(cfg, [parse_arb(doc or arb_doc())], home=Path(tempfile.mkdtemp()), clock=clock, md=md,
                   feeds=False, **kw)
        return e, md

    def test_taker_finds_and_completes_a_set_on_paper(self):
        async def go():
            e, md = self.make()
            for s in e.strategies:
                await e.dispatch(s, await s.on_start(e.ctx))
            books(md, 45, 50)                     # 95c + 4c fees: 1c edge per set
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            return e
        e = asyncio.run(go())
        s = e.strategies[0]
        self.assertEqual(s.stats.complete, 1)
        # max_contracts 3: 3 x 45c + fee fits Kalshi's $2.00 cap, 3 x 50c + fee fits Polymarket's
        self.assertEqual(e.accounts[K].exposure(), D("1.35"))
        self.assertEqual(e.accounts[P].exposure(), D("1.50"))
        self.assertTrue((e.home / "paper.json").exists())
        kinds = [r["kind"] for r in e.journal]
        self.assertIn("set_done", kinds)

    def test_no_trade_when_the_edge_is_below_the_bar(self):
        async def go():
            e, md = self.make()
            for s in e.strategies:
                await e.dispatch(s, await s.on_start(e.ctx))
            books(md, 46, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            return e
        e = asyncio.run(go())
        self.assertEqual(e.oms.orders, {})
        snap = e.strategies[0].monitor()[0]
        self.assertEqual(snap.edge_1, D("0.00"))

    def test_scan_mode_never_sends(self):
        async def go():
            e, md = self.make(observe=True)
            await e.start_strategies()
            books(md, 40, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            return e
        e = asyncio.run(go())
        self.assertEqual(e.oms.orders, {})
        self.assertGreater(e.stats.dropped, 0)

    def test_kill_switch_stops_new_sets(self):
        async def go():
            e, md = self.make()
            await e.start_strategies()
            e.kill.trip("test")
            books(md, 40, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            return e
        e = asyncio.run(go())
        self.assertEqual(e.oms.orders, {})

    def test_maker_rests_on_polymarket_and_hedges_on_kalshi_when_filled(self):
        async def go():
            e, md = self.make(arb_doc(mode="maker", maker={"rest_on": "polymarket_us"}))
            for s in e.strategies:
                await e.dispatch(s, await s.on_start(e.ctx))
            books(md, 45, 56)                     # no taker edge; maker bid = 1 - .45 - .02 - .01 = 52
            for b in list(md.books.values()):
                await md.publish(b)
            await settle(e)
            working = e.oms.live_orders()
            self.assertEqual(len(working), 1)
            self.assertEqual(working[0].request.instrument, inst(f"polymarket_us:{PM}:yes"))
            self.assertEqual(working[0].request.price, D("0.52"))
            # The Polymarket offer drops through our bid: we are filled, and must buy Kalshi at once.
            set_book(md, P, PM, [(48, 100)], [(49, 100)])     # YES ask 51 < 52
            set_book(md, K, KA, [(43, 100)], [(55, 100)])     # refresh Kalshi so it isn't stale
            await md.publish(md.book(inst(f"polymarket_us:{PM}:yes").key))
            await settle(e, 200)
            return e
        e = asyncio.run(go())
        s = e.strategies[0]
        self.assertEqual(s.stats.complete, 1, s.stats.last)
        k_pos = e.accounts[K].open_positions()
        p_pos = e.accounts[P].open_positions()
        self.assertEqual(k_pos[0].contracts, p_pos[0].contracts)      # balanced: a locked set, no naked leg

    def test_tape_record_and_replay(self):
        async def go():
            tape = Path(tempfile.mkdtemp()) / "t.jsonl.gz"
            clock = SimClock()
            md = MarketData(clock)
            rec = TapeRecorder(tape)
            md.subscribe(rec)
            books(md, 47, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            clock.advance(1.0)
            books(md, 45, 50)
            for b in list(md.books.values()):
                await md.publish(b)
            rec.close()
            # replay into a fresh engine
            clock2 = SimClock(0)
            md2 = MarketData(clock2)
            e = Engine(Config(), [parse_arb(arb_doc())], home=Path(tempfile.mkdtemp()), clock=clock2, md=md2,
                       feeds=False)
            await e.start_strategies()
            n = await replay(tape, md2, clock2)
            await settle(e)
            return n, e
        n, e = asyncio.run(go())
        self.assertEqual(n, 3)                     # 4 updates; the book that did not change is not written twice
        self.assertEqual(e.strategies[0].stats.complete, 1)

    def test_tape_writes_only_changed_books_at_its_depth(self):
        async def go():
            tape = Path(tempfile.mkdtemp()) / "t.jsonl.gz"
            md = MarketData(SimClock())
            rec = TapeRecorder(tape, depth=1)
            md.subscribe(rec)
            books(md, 47, 50)
            for _ in range(3):                          # the same books three times: written once
                for b in list(md.books.values()):
                    await md.publish(b)
            rec.close()
            return tape, rec
        tape, rec = asyncio.run(go())
        lines = list(read_tape(tape))
        self.assertEqual(rec.seen, 3 * rec.lines)
        self.assertEqual(len(lines), rec.lines)
        self.assertTrue(all(len(l["y"]) <= 1 and len(l["n"]) <= 1 for l in lines))

    def test_a_tape_cut_off_mid_write_still_reads(self):
        tape = Path(tempfile.mkdtemp()) / "cut.jsonl.gz"
        rows = [{"t": i, "k": "kalshi:X", "s": "open", "y": [["0.4", "10"]], "n": [["0.5", "10"]]} for i in range(500)]
        whole = gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode())
        tape.write_bytes(whole[: len(whole) * 2 // 3])  # no trailer, last line half written
        got = list(read_tape(tape))
        self.assertGreater(len(got), 0)
        self.assertEqual([r["t"] for r in got], list(range(len(got))))


class LiveGate(unittest.TestCase):
    def test_live_refuses_until_every_gate_is_open(self):
        cfg = Config(mode="live")
        with self.assertRaises(LiveNotAllowed) as cm:
            Engine(cfg, [parse_arb(arb_doc())], home=Path(tempfile.mkdtemp()), feeds=False)
        text = "\n".join(cm.exception.reasons)
        for expected in ("--live", "daily_loss_limit_usd", "allowed_markets", "keys", "not verified"):
            self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
