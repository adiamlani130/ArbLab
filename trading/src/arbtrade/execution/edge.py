"""Complete-set arithmetic: the math of every arbitrage this system trades.

A *complete set* is a group of contracts that together pay exactly $1 whatever happens:

* **Cross-venue:** Kalshi "Spurs win" YES + Polymarket US "Spurs win" NO (= Knicks win).
* **Dutch book:** every outcome of one mutually exclusive, exhaustive event on one venue.
* **Same market, both sides:** YES + NO of one market (only if the venue lets them coexist).

Buying one of each for less than $1, after fees, locks in the difference no matter who
wins. That is the only thing this module computes, carefully:

    edge(q) = q × $1 − Σ_legs cost_i(q) − Σ_legs fee_i(q)

where ``cost_i(q)`` walks leg i's real offers level by level (not just the top) and each
fee is the venue's rounded-up fee on each level filled.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from typing import Callable, Sequence

from ..core.money import ONE, ZERO
from ..core.types import Instrument, Liquidity, MarketKey, Side
from ..fees import FeeModel
from ..marketdata.book import OrderBook, Sweep


@dataclass(frozen=True)
class LegQuote:
    instrument: Instrument
    sweep: Sweep
    fee: Decimal

    @property
    def best(self) -> Decimal | None:
        return self.sweep.levels[0].price if self.sweep.levels else None

    @property
    def worst(self) -> Decimal | None:
        return self.sweep.worst_price

    @property
    def cost(self) -> Decimal:
        return self.sweep.notional + self.fee


@dataclass(frozen=True)
class SetQuote:
    """What it would cost, right now, to buy ``quantity`` complete sets."""
    legs: tuple[LegQuote, ...]
    quantity: Decimal
    book_age_s: float = 0.0

    @property
    def cost(self) -> Decimal:
        return sum((l.cost for l in self.legs), ZERO)

    @property
    def fees(self) -> Decimal:
        return sum((l.fee for l in self.legs), ZERO)

    @property
    def gross_edge(self) -> Decimal:
        return self.quantity - sum((l.sweep.notional for l in self.legs), ZERO)

    @property
    def edge(self) -> Decimal:
        """Locked profit in dollars after fees, if every leg fills at these prices."""
        return self.quantity - self.cost

    @property
    def edge_per_set(self) -> Decimal:
        return self.edge / self.quantity if self.quantity else ZERO

    @property
    def complete(self) -> bool:
        return all(l.sweep.filled >= self.quantity for l in self.legs)


BookLookup = Callable[[MarketKey], OrderBook | None]


def quote_set(legs: Sequence[Instrument], books: BookLookup, fees: FeeModel, quantity: Decimal,
              now: float = 0.0) -> SetQuote | None:
    """Price ``quantity`` sets against the live books. None if any book is missing or too thin."""
    out, oldest = [], 0.0
    for inst in legs:
        book = books(inst.key)
        if book is None or book.status != "open":
            return None
        sw = book.sweep(inst.outcome, Side.BUY, quantity)
        if sw.filled < quantity:
            return None
        fee = fees.fee_for_levels(inst.venue, sw.levels, Liquidity.TAKER, inst.market)
        out.append(LegQuote(inst, sw, fee))
        if now:
            oldest = max(oldest, book.age(now))
    return SetQuote(tuple(out), quantity, oldest)


def best_set_size(legs: Sequence[Instrument], books: BookLookup, fees: FeeModel, *, max_quantity: Decimal,
                  min_edge_per_set: Decimal, now: float = 0.0, step: Decimal = ONE) -> SetQuote | None:
    """The size, up to ``max_quantity``, that locks the most dollars while every set still
    clears ``min_edge_per_set`` on average.

    Deeper levels cost more, so past some size each extra set *lowers* the total even while
    the average still looks fine. Maximising the total stops exactly there. Ties go to the
    smaller size (less to hedge if a leg misses). Sizes are whole contracts.
    """
    best = None
    q = step
    while q <= max_quantity:
        sq = quote_set(legs, books, fees, q, now)
        if sq is None:
            break                                   # not enough depth for this size on some leg
        if sq.edge_per_set >= min_edge_per_set and (best is None or sq.edge > best.edge):
            best = sq
        q += step
    return best


def maker_bid_for(rest_leg: Instrument, hedge_legs: Sequence[Instrument], books: BookLookup, fees: FeeModel,
                  quantity: Decimal, min_edge_per_set: Decimal, tick: Decimal = Decimal("0.01")) -> Decimal | None:
    """Highest resting bid on ``rest_leg`` that still locks ``min_edge_per_set`` if it fills
    and we immediately buy the other legs at today's offers (paying their taker fees).

        bid + maker_fee(bid) + Σ hedge offer costs + Σ hedge taker fees  <=  1 - min_edge
    """
    hedge = quote_set(hedge_legs, books, fees, quantity)
    if hedge is None:
        return None
    budget = (quantity * (ONE - min_edge_per_set) - hedge.cost) / quantity
    bid = (budget / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    while bid > 0:
        maker_fee = fees.fee(rest_leg.venue, bid, quantity, Liquidity.MAKER, rest_leg.market) / quantity
        if bid + maker_fee <= budget:
            return bid
        bid -= tick
    return None


@dataclass
class EdgeSnapshot:
    """One row of the opportunity monitor, whether or not it trades."""
    name: str
    legs: tuple[Instrument, ...]
    ask_sum: Decimal | None = None      # sum of best offers, 1 contract each
    edge_1: Decimal | None = None       # after-fee edge for a single set
    best: SetQuote | None = None        # best tradable size at the strategy's threshold
    age_s: float = 0.0
    note: str = ""
    extra: dict = field(default_factory=dict)


def snapshot(name: str, legs: Sequence[Instrument], books: BookLookup, fees: FeeModel, *, max_quantity: Decimal,
             min_edge_per_set: Decimal, now: float) -> EdgeSnapshot:
    snap = EdgeSnapshot(name, tuple(legs))
    one = quote_set(legs, books, fees, ONE, now)
    if one is None:
        snap.note = "no complete book"
        return snap
    snap.ask_sum = sum((l.best for l in one.legs), ZERO)
    snap.edge_1 = one.edge
    snap.age_s = one.book_age_s
    snap.best = best_set_size(legs, books, fees, max_quantity=max_quantity, min_edge_per_set=min_edge_per_set, now=now)
    return snap
