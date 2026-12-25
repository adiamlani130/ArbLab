"""Complete-set arbitrage strategies: the two ways a professional trades a locked spread.

**Taker** (``mode: "taker"``). Watch every leg's offers. When buying one of each, walked
through the real book and after every fee, costs at least ``min_edge`` less than $1 per
set, buy them all now with IOC orders. Simple and fast, but it pays the taker fee on every
leg and competes with everyone else for the same mispricing.

**Maker** (``mode: "maker"``, also called cross-exchange market making). Rest a post-only
bid on one leg at the highest price that would still lock ``min_edge`` if it filled and
the other legs were bought at today's offers. Re-price it as the other legs move. When it
fills, buy the other legs immediately. You pay no fee (or the small maker fee) on the
resting leg and you are paid for providing liquidity, at the cost of hedge risk in the
moment after your fill. The executor's hedge/unwind logic bounds that risk.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..core.money import ONE, ZERO, cents
from ..core.types import Instrument, Liquidity, MarketKey, OrderRequest, OrderState, Purpose, Side, TimeInForce, Venue
from ..execution.edge import EdgeSnapshot, maker_bid_for, quote_set, snapshot
from ..execution.multileg import ExecPolicy, ExecutionReport, SetPlan
from ..marketdata.book import OrderBook
from .base import Cancel, Execute, Intent, Place, Strategy, StrategyStats


@dataclass(frozen=True)
class SetSpec:
    name: str
    legs: tuple[Instrument, ...]
    verified: bool = False      # a person confirmed these legs pay exactly $1 together
    note: str = ""


@dataclass(frozen=True)
class ArbParams:
    mode: str = "taker"
    min_edge: Decimal = Decimal("0.01")         # per set, after fees
    max_contracts: Decimal = ONE
    max_slippage: Decimal = ZERO
    cooldown_s: float = 5.0
    max_book_age_s: float = 1.5
    policy: ExecPolicy = field(default_factory=ExecPolicy)
    rest_on: str = "auto"                       # maker: "auto", a venue name, or a leg index
    requote_threshold: Decimal = Decimal("0.01")
    min_requote_s: float = 2.0


class _SetStrategy(Strategy):
    def __init__(self, name: str, sets: list[SetSpec], params: ArbParams):
        super().__init__()
        self.name, self.sets, self.p = name, sets, params
        self.stats = StrategyStats()
        self._by_market: dict[MarketKey, list[int]] = {}
        for i, s in enumerate(sets):
            for leg in s.legs:
                self._by_market.setdefault(leg.key, []).append(i)
        self._snaps: dict[int, EdgeSnapshot] = {}
        self._busy: set[int] = set()
        self._last_fire: dict[int, float] = {}

    def markets(self) -> set[MarketKey]:
        return set(self._by_market)

    def monitor(self) -> list[EdgeSnapshot]:
        return [self._snaps.get(i) or EdgeSnapshot(s.name, s.legs, note="waiting for books")
                for i, s in enumerate(self.sets)]

    def _fresh(self, legs: tuple[Instrument, ...], now: float) -> bool:
        for leg in legs:
            b = self.ctx.book(leg.key)
            if b is None or b.age(now) > self.p.max_book_age_s or b.status != "open" or b.is_crossed:
                return False
        return True

    def _size_cap(self, legs: tuple[Instrument, ...]) -> Decimal:
        """Largest size the 2% rule allows on every leg, capped by the strategy's max."""
        cap = self.p.max_contracts
        for leg in legs:
            b = self.ctx.book(leg.key)
            ask = b.best_ask(leg.outcome) if b else None
            if ask is None:
                return ZERO
            cap = min(cap, self.ctx.affordable(leg, ask.price))
        return cap

    def _set_index(self, group_id: str) -> int | None:
        for i in range(len(self.sets)):
            if group_id.startswith(f"{self.name}|{i}|"):
                return i
        return None

    def on_report(self, report: ExecutionReport) -> list[Intent]:
        i = self._set_index(report.plan.group_id)
        if i is not None:
            self._busy.discard(i)
        self.stats.add(report)
        return []


class CompleteSetTaker(_SetStrategy):
    kind = "arb:taker"

    def on_book(self, book: OrderBook) -> list[Intent]:
        out = []
        for i in self._by_market.get(book.key, ()):
            intent = self._evaluate(i)
            if intent:
                out.append(intent)
        return out

    def _evaluate(self, i: int) -> Intent | None:
        s, now = self.sets[i], self.ctx.clock.now()
        cap = self._size_cap(s.legs)
        snap = snapshot(s.name, s.legs, self.ctx.book, self.ctx.fees, max_quantity=max(cap, ONE),
                        min_edge_per_set=self.p.min_edge, now=now)
        self._snaps[i] = snap
        if cap < ONE:
            snap.note = "2% rule allows 0 contracts at these prices"
            return None
        if snap.best is None or i in self._busy or not self._fresh(s.legs, now):
            return None
        if now - self._last_fire.get(i, 0.0) < self.p.cooldown_s:
            snap.note = "cooling down"
            return None
        best = snap.best
        self._busy.add(i)
        self._last_fire[i] = now
        self.stats.signals += 1
        plan = SetPlan(
            legs=s.legs, quantity=best.quantity,
            limits=tuple(l.worst + self.p.max_slippage for l in best.legs),
            strategy=self.name, expected_edge=best.edge_per_set,
            reason=f"{s.name}: offers sum {sum((l.best for l in best.legs), ZERO)}, "
                   f"edge {cents(best.edge_per_set)} per set after {cents(best.fees / best.quantity)} fees",
            group_id=f"{self.name}|{i}|{int(now * 1000)}",
        )
        return Execute(plan, self.p.policy, key=f"{self.name}|{i}")


@dataclass
class _Quote:
    order: OrderState | None = None
    placed_at: float = 0.0
    handled_fill: Decimal = ZERO
    hedging: bool = False
    sending: bool = False          # a placement is in flight; don't stack a second quote on it


class CompleteSetMaker(_SetStrategy):
    kind = "arb:maker"

    def __init__(self, name: str, sets: list[SetSpec], params: ArbParams):
        super().__init__(name, sets, params)
        self._quotes: dict[int, _Quote] = {i: _Quote() for i in range(len(sets))}
        self._rest_leg = {i: self._pick_rest_leg(s) for i, s in enumerate(sets)}

    def _pick_rest_leg(self, s: SetSpec) -> int:
        r = self.p.rest_on
        if r.isdigit():
            return int(r)
        if r != "auto":
            return next((k for k, leg in enumerate(s.legs) if leg.venue.value == r), 0)
        # auto: rest where makers pay nothing (Polymarket US), else on the first leg
        return next((k for k, leg in enumerate(s.legs) if leg.venue is Venue.POLYMARKET_US), 0)

    def on_book(self, book: OrderBook) -> list[Intent]:
        out: list[Intent] = []
        for i in self._by_market.get(book.key, ()):
            out += self._requote(i)
        return out

    def _requote(self, i: int) -> list[Intent]:
        s, q, now = self.sets[i], self._quotes[i], self.ctx.clock.now()
        if q.hedging or q.sending:
            return []
        r = self._rest_leg[i]
        rest, hedge = s.legs[r], tuple(l for k, l in enumerate(s.legs) if k != r)
        size = self._size_cap(s.legs)
        live = q.order is not None and q.order.status.is_live
        if size < ONE or not self._fresh(s.legs, now):
            self._snaps[i] = EdgeSnapshot(s.name, s.legs, note="stale books or 2% rule: quote pulled")
            return [Cancel(q.order, key=f"{self.name}|{i}")] if live else []
        bid = maker_bid_for(rest, hedge, self.ctx.book, self.ctx.fees, size, self.p.min_edge)
        book = self.ctx.book(rest.key)
        ask = book.best_ask(rest.outcome) if book else None
        if bid is not None and ask is not None and bid >= ask.price:
            bid = ask.price - Decimal("0.01")      # never cross: a post-only order would be rejected
        hq = quote_set(hedge, self.ctx.book, self.ctx.fees, size)
        snap = EdgeSnapshot(s.name, s.legs, note=f"bid {bid} on {rest.venue.short}" if bid else "no positive-edge bid")
        if bid is not None and hq is not None:
            maker_fee = self.ctx.fees.fee(rest.venue, bid, size, Liquidity.MAKER, rest.market)
            snap.edge_1 = (size - bid * size - maker_fee - hq.cost) / size
            snap.extra = {"bid": bid, "rest": str(rest)}
        self._snaps[i] = snap
        if bid is None or bid <= 0:
            return [Cancel(q.order, key=f"{self.name}|{i}")] if live else []
        if live:
            if abs(q.order.request.price - bid) < self.p.requote_threshold or now - q.placed_at < self.p.min_requote_s:
                return []
            intents: list[Intent] = [Cancel(q.order, key=f"{self.name}|{i}")]
        else:
            intents = []
        req = OrderRequest(rest, Side.BUY, bid, size, TimeInForce.GTC, self.name, Purpose.OPEN, post_only=True,
                           group_id=f"{self.name}|{i}|q{int(now * 1000)}",
                           reason=f"{s.name}: resting bid {bid}; locks >= {cents(self.p.min_edge)} per set if hedged now")
        q.placed_at, q.sending = now, True
        intents.append(Place(req, key=f"{self.name}|{i}", on_sent=lambda st, i=i: self.on_placed(i, st)))
        return intents

    def on_placed(self, i: int, state: OrderState) -> None:
        q = self._quotes[i]
        q.order, q.handled_fill, q.sending = state, ZERO, False

    def on_order(self, order: OrderState) -> list[Intent]:
        for i, q in self._quotes.items():
            if q.order is None or q.order.request.client_id != order.request.client_id:
                continue
            new = order.filled - q.handled_fill
            if new <= 0:
                return []
            q.handled_fill = order.filled
            q.hedging = True
            self._busy.add(i)
            s, r = self.sets[i], self._rest_leg[i]
            limits = []
            for k, leg in enumerate(s.legs):
                if k == r:
                    limits.append(order.request.price)
                    continue
                b = self.ctx.book(leg.key)
                sw = b.sweep(leg.outcome, Side.BUY, new) if b else None
                limits.append((sw.worst_price if sw and sw.worst_price else order.request.price) + self.p.max_slippage)
            plan = SetPlan(legs=s.legs, quantity=new, limits=tuple(limits), strategy=self.name,
                           reason=f"{s.name}: resting leg filled {new} @ {order.request.price}; completing the set",
                           group_id=f"{self.name}|{i}|h{order.request.client_id[-8:]}")
            out: list[Intent] = []
            if order.status.is_live:
                out.append(Cancel(order, key=f"{self.name}|{i}"))   # hedge what filled; don't let more fill meanwhile
            out.append(Execute(plan, self.p.policy, prefilled={r: new}, key=f"{self.name}|{i}"))
            return out
        return []

    def on_report(self, report: ExecutionReport) -> list[Intent]:
        i = self._set_index(report.plan.group_id)
        if i is not None:
            self._quotes[i].hedging = False
            if self._quotes[i].order is not None and not self._quotes[i].order.status.is_live:
                self._quotes[i].order = None
        return super().on_report(report)

    async def on_stop(self) -> list[Intent]:
        return [Cancel(q.order) for q in self._quotes.values() if q.order is not None and q.order.status.is_live]
