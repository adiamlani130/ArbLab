"""Run an ArbLab *Arbitrage lab* strategy (``"kind": "arb"`` with a ``rule``) live.

As with game rules, nothing about the decision is re-implemented: ArbLab's own
:class:`arblab.arb_live.ArbDecider` runs ``arblab.arb``'s strategy function (lock, gap or
lag) on a :class:`arblab.arb_live.PairTape`, which lays live quotes on the backtest's grid.
ArbLab's tests replay stored games quote by quote and get the backtest's trades back.

This adapter adds what a backtest can't:

* **lock** (both legs bought together) goes through the multi-leg executor as one complete
  set, so a leg that misses live is hedged within budget or unwound, never left naked.
  The backtest's "legged" outcome (a leg it knew would miss, bought and sold straight back)
  is not replayed on purpose: live, the executor discovers and handles real misses itself.
* **gap / lag** (one leg, later an exit) are single IOC orders sized under the 2% rule;
  the exit sells what is actually held.
* Every action's price is the backtest's limit; the order walks the real book up to it
  (plus ``slippage``), and the OMS risk checks still apply.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..core.money import CENT, ONE, ZERO, D, clamp_price
from ..core.types import Instrument, MarketKey, OrderRequest, Outcome, Purpose, Side, TimeInForce, Venue
from ..execution.edge import EdgeSnapshot
from ..execution.multileg import ExecPolicy, ExecutionReport, SetPlan
from ..marketdata.book import OrderBook
from ..pairs import Pair
from .base import Execute, Intent, Place, Strategy, StrategyStats


@dataclass
class PairParams:
    max_contracts: Decimal = ONE
    slippage: Decimal = CENT
    policy: ExecPolicy = field(default_factory=ExecPolicy)


@dataclass
class _Game:
    pair: Pair
    tape: object                    # arblab.arb_live.PairTape
    decider: object                 # arblab.arb_live.ArbDecider
    last: dict = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    note: str = ""


class PairRuleStrategy(Strategy):
    kind = "arb:rule"

    def __init__(self, name: str, rule, games: list[_Game], params: PairParams | None = None):
        super().__init__()
        self.name, self.rule, self.games = name, rule, games
        self.p = params or PairParams()
        self.stats = StrategyStats()
        self._by_market: dict[MarketKey, list[_Game]] = {}
        for g in games:
            for k in self._keys(g.pair):
                self._by_market.setdefault(k, []).append(g)

    @staticmethod
    def _keys(p: Pair) -> list[MarketKey]:
        return [MarketKey(Venue.KALSHI, p.kalshi_a), MarketKey(Venue.KALSHI, p.kalshi_b),
                MarketKey(Venue.POLYMARKET_US, p.polymarket_us)]

    def markets(self) -> set[MarketKey]:
        return set(self._by_market)

    def describe(self) -> str:
        return f"arb lab {self.rule.rule['strategy']}: {self.name} ({len(self.games)} games)"

    # ------------------------------------------------------------------ quotes in
    def on_book(self, book: OrderBook) -> list[Intent]:
        out: list[Intent] = []
        for g in self._by_market.get(book.key, ()):
            p, tape = g.pair, g.tape
            # The tape orders teams as the backtest does (team A = home when Kalshi says so),
            # which may differ from the pair file's order; always map through the tickers.
            if book.key.venue is Venue.KALSHI:
                venue, side = "kalshi", tape.kalshi.index(book.key.market)
            else:
                # Polymarket US quotes YES, and YES backs one team, named in the pair file.
                yes_ticker = p.kalshi_a if p.polymarket_yes == "a" else p.kalshi_b
                venue, side = "poly", tape.kalshi.index(yes_ticker)
            outcome = Outcome.YES
            bid, ask = book.best_bid(outcome), book.best_ask(outcome)
            q = (bid.price if bid else None, ask.price if ask else None)
            if g.last.get(book.key) == q:
                continue
            g.last[book.key] = q
            g.tape.push_quote(book.received_ts or self.ctx.clock.now(), venue, side,
                              None if q[0] is None else float(q[0] * 100), None if q[1] is None else float(q[1] * 100))
            out += self._decide(g)
        return out

    def on_timer(self, now: float) -> list[Intent]:
        return [i for g in self.games for i in self._decide(g)]

    # ------------------------------------------------------------------ decisions -> orders
    def _instrument(self, g: _Game, a) -> Instrument:
        if a.venue == "kalshi":
            return Instrument(Venue.KALSHI, a.market, Outcome(a.outcome))
        ticker = g.tape.kalshi[list(g.tape.codes).index(a.outcome)]
        return g.pair.poly("a" if ticker == g.pair.kalshi_a else "b")

    def _decide(self, g: _Game) -> list[Intent]:
        actions = g.decider.update(self.ctx.clock.now())
        if not actions:
            return []
        now = self.ctx.clock.now()
        for a in actions:
            g.actions.append({"t": now, "kind": a.kind, "venue": a.venue, "market": a.market, "outcome": a.outcome,
                              "price": a.price, "reason": a.reason})
        buys = [a for a in actions if a.kind == "buy"]
        sells = [a for a in actions if a.kind == "sell"]
        kind = (buys or sells)[0].trade.get("kind") if (buys or sells) else None

        if kind == "legged":
            g.note = "backtest would leg this one (a leg had no price); not traded live"
            self.stats.missed += 1
            return []
        if len(buys) >= 2:                                    # lock: one complete set
            legs = tuple(self._instrument(g, a) for a in buys)
            limits = tuple(clamp_price(D(a.price) + self.p.slippage) for a in buys)
            qty = self.p.max_contracts
            for leg, lim in zip(legs, limits, strict=True):
                qty = min(qty, self.ctx.affordable(leg, lim))
            if qty < ONE:
                g.note = "lock seen but the 2% rule allows 0 sets"
                return []
            self.stats.signals += 1
            plan = SetPlan(legs, qty, limits, strategy=self.name, reason=f"{g.pair.id}: {buys[0].reason}",
                           expected_edge=ZERO, group_id=f"{self.name}|{g.pair.id}|{int(now * 1000)}")
            g.note = buys[0].reason
            return [Execute(plan, self.p.policy, key=f"{self.name}|{g.pair.id}")]

        out: list[Intent] = []
        for a in buys:                                        # gap / lag entry
            inst = self._instrument(g, a)
            limit = clamp_price(D(a.price) + self.p.slippage)
            qty = min(self.p.max_contracts, self.ctx.affordable(inst, limit))
            if qty < ONE:
                g.note = "signal, but the 2% rule allows 0 contracts"
                continue
            self.stats.signals += 1
            g.note = a.reason
            out.append(Place(OrderRequest(inst, Side.BUY, limit, qty, TimeInForce.IOC, self.name, Purpose.OPEN,
                                          reason=f"{g.pair.id}: {a.reason}"), key=f"{self.name}|{g.pair.id}"))
        for a in sells:                                       # gap / lag exit
            inst = self._instrument(g, a)
            qty = self.ctx.held(inst)
            if qty <= 0:
                g.note = f"exit signal ({a.reason}) but nothing held"
                continue
            limit = clamp_price(D(a.price) - self.p.slippage)
            g.note = f"exit: {a.reason}"
            out.append(Place(OrderRequest(inst, Side.SELL, limit, qty, TimeInForce.IOC, self.name, Purpose.EXIT,
                                          reason=f"{g.pair.id}: exit ({a.reason})"), key=f"{self.name}|{g.pair.id}"))
        return out

    def on_report(self, report: ExecutionReport) -> list[Intent]:
        self.stats.add(report)
        return []

    # ------------------------------------------------------------------ monitoring
    def monitor(self) -> list[EdgeSnapshot]:
        out = []
        for g in self.games:
            out.append(EdgeSnapshot(f"{g.pair.id}", (), note=g.note or ("done" if g.decider.done else "watching")))
        return out
