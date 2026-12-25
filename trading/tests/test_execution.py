"""Multi-leg execution: the part of an arb that loses money when it goes wrong."""
import asyncio
import unittest
from collections import Counter
from decimal import Decimal as D

from arbtrade.core.types import Side
from arbtrade.execution.edge import best_set_size, maker_bid_for, quote_set
from arbtrade.execution.multileg import ExecPolicy, SetExecutor, SetOutcome, SetPlan
from arbtrade.fees import FeeModel

from .helpers import K, P, ScriptedVenue, World, inst

A = "kalshi:KXNBAGAME-X-NYK:yes"       # team A on Kalshi
B = "polymarket_us:aec-nba-sas-nyk:yes"  # team B on Polymarket US (YES = B)


def market_books(w, k_ask=45, p_ask=50, depth=100):
    w.book(K, "KXNBAGAME-X-NYK", [(k_ask - 2, depth)], [(100 - k_ask, depth)])
    w.book(P, "aec-nba-sas-nyk", [(p_ask - 2, depth)], [(100 - p_ask, depth)])


def plan(qty=1, limits=("0.45", "0.50")):
    return SetPlan((inst(A), inst(B)), D(qty), tuple(D(x) for x in limits), strategy="t", reason="test")


class EdgeMath(unittest.TestCase):
    def test_quote_walks_both_books_and_charges_fees(self):
        w = World()
        market_books(w, 45, 50)
        q = quote_set([inst(A), inst(B)], w.md.book, w.cfg.fees, D(1))
        self.assertEqual(q.gross_edge, D("0.05"))     # $1 - 0.45 - 0.50
        self.assertEqual(q.fees, D("0.02") + D("0.02"))
        self.assertEqual(q.edge, D("0.01"))

    def test_best_size_stops_where_the_edge_runs_out(self):
        w = World()
        w.book(K, "KXNBAGAME-X-NYK", [(40, 1)], [(58, 2), (52, 10)])     # A asks 42x2 then 48x10
        w.book(P, "aec-nba-sas-nyk", [(40, 1)], [(50, 100)])              # B asks 50
        q = best_set_size([inst(A), inst(B)], w.md.book, w.cfg.fees, max_quantity=D(10), min_edge_per_set=D("0.01"))
        # 2 sets lock $0.08; 4 sets still average 1.25c each but lock only $0.05 in total
        self.assertEqual(q.quantity, D(2))
        self.assertEqual(q.edge, D("0.08"))

    def test_maker_bid_is_the_highest_price_that_still_locks_the_edge(self):
        w = World()
        market_books(w, 45, 50)
        fees = FeeModel()
        bid = maker_bid_for(inst(B), [inst(A)], w.md.book, fees, D(1), D("0.01"))
        # 1 - 0.45 (Kalshi ask) - 0.02 (Kalshi taker fee) - 0.01 (edge) = 0.52, Poly maker fee 0
        self.assertEqual(bid, D("0.52"))


class Executor(unittest.TestCase):
    def run_plan(self, w, p, policy=None, **kw):
        return asyncio.run(SetExecutor(w.oms, policy or ExecPolicy()).execute(p, **kw))

    def test_complete_set_on_paper(self):
        w = World()
        market_books(w)
        rep = self.run_plan(w, plan())
        self.assertEqual(rep.outcome, SetOutcome.COMPLETE)
        self.assertEqual(rep.matched, D(1))
        self.assertEqual(rep.pnl, D("0.01"))           # $1 locked - 0.95 - 0.04 fees
        self.assertEqual(w.accounts[K].exposure(), D("0.45"))
        self.assertEqual(w.accounts[P].exposure(), D("0.50"))

    def scripted(self, k_script, p_script, **kw):
        k = ScriptedVenue(K, k_script)
        p = ScriptedVenue(P, p_script)
        w2 = World(gateways={K: k, P: p}, **kw)
        market_books(w2)
        return w2, k, p

    def test_first_leg_miss_costs_nothing(self):
        w, k, p = self.scripted(lambda r: r.quantity, lambda r: 0)
        rep = self.run_plan(w, plan(), ExecPolicy(first_leg="polymarket_us"))
        self.assertEqual(rep.outcome, SetOutcome.MISSED)
        self.assertEqual(len(p.sent), 1)
        self.assertEqual(k.sent, [])                    # never touched the second venue

    def test_second_leg_miss_is_repaired_within_the_hedge_budget(self):
        calls = Counter()

        def poly(r):
            calls["p"] += 1
            return 0 if calls["p"] == 1 else r.quantity   # misses once, then fills
        w, k, p = self.scripted(lambda r: r.quantity, poly)
        rep = self.run_plan(w, plan(), ExecPolicy(first_leg="kalshi"))
        self.assertEqual(rep.outcome, SetOutcome.COMPLETE)
        self.assertEqual(len(p.sent), 2)

    def test_second_leg_never_fills_so_the_first_is_sold_back(self):
        w, k, p = self.scripted(lambda r: r.quantity, lambda r: 0)
        rep = self.run_plan(w, plan(), ExecPolicy(first_leg="kalshi", hedge_timeout_s=0.3))
        self.assertEqual(rep.outcome, SetOutcome.UNWOUND)
        self.assertEqual([r.side for r in k.sent], [Side.BUY, Side.SELL])
        self.assertEqual(w.accounts[K].open_positions(), [])
        self.assertFalse(w.kill.is_on())
        self.assertLess(rep.pnl, 0)                     # unwinding costs the spread and fees

    def test_when_nothing_works_it_stops_everything(self):
        w, k, p = self.scripted(lambda r: r.quantity if r.side is Side.BUY else 0, lambda r: 0)
        rep = self.run_plan(w, plan(), ExecPolicy(first_leg="kalshi", hedge_timeout_s=0.2, unwind_attempts=2,
                                                  unwind_backoff_s=0.01))
        self.assertEqual(rep.outcome, SetOutcome.NAKED)
        self.assertTrue(w.kill.is_on())

    def test_partial_first_leg_sizes_the_second(self):
        w, k, p = self.scripted(lambda r: 2 if r.side is Side.BUY else 0, lambda r: r.quantity,
                                bankroll=1000)
        rep = self.run_plan(w, plan(qty=5), ExecPolicy(first_leg="kalshi"))
        self.assertEqual(rep.outcome, SetOutcome.PARTIAL)
        self.assertEqual(p.sent[0].quantity, D(2))

    def test_legs_on_one_venue_are_checked_together(self):
        w = World(bankroll=45)                         # cap $0.90
        w.book(K, "KXNBAGAME-X-NYK", [(40, 100)], [(55, 100)])     # YES ask 45
        w.book(K, "KXNBAGAME-X-SAS", [(40, 100)], [(50, 100)])     # YES ask 50
        p2 = SetPlan((inst("kalshi:KXNBAGAME-X-NYK:yes"), inst("kalshi:KXNBAGAME-X-SAS:yes")), D(1),
                     (D("0.45"), D("0.50")), strategy="t")
        rep = self.run_plan(w, p2)
        self.assertEqual(rep.outcome, SetOutcome.REJECTED)  # each leg fits alone; 0.47 and 0.52 alone, 0.99 together > 0.90
        self.assertEqual(w.oms.orders, {})

    def test_prefilled_resting_leg_is_completed_not_rebought(self):
        w, k, p = self.scripted(lambda r: r.quantity, lambda r: r.quantity)
        rep = self.run_plan(w, plan(), prefilled={1: D(1)})
        self.assertEqual(rep.outcome, SetOutcome.COMPLETE)
        self.assertEqual(p.sent, [])
        self.assertEqual(len(k.sent), 1)


if __name__ == "__main__":
    unittest.main()
