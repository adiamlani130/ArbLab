"""Level-2 order book for one binary market.

Storage follows Kalshi's native form: resting **bids** for each outcome. A bid for YES at
p is the same contract as an offer of NO at 1 - p, so asks are derived, never stored:

    asks(YES) = [(1 - p, size) for each NO bid]       best (lowest) first
    asks(NO)  = [(1 - p, size) for each YES bid]

Polymarket US publishes YES bids and YES offers; its adapter converts offers at p into
NO bids at 1 - p, so one book type serves both venues and the arb math never branches
on venue.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable

from ..core.money import ONE, ZERO
from ..core.types import MarketKey, Outcome, Side


@dataclass(frozen=True, slots=True)
class Level:
    price: Decimal
    size: Decimal


@dataclass(slots=True)
class Sweep:
    """Result of walking the book for a hypothetical marketable order."""
    filled: Decimal = ZERO
    notional: Decimal = ZERO
    levels: list[Level] = field(default_factory=list)  # (price, qty taken at that price)

    @property
    def vwap(self) -> Decimal | None:
        return self.notional / self.filled if self.filled else None

    @property
    def worst_price(self) -> Decimal | None:
        return self.levels[-1].price if self.levels else None


class OrderBook:
    __slots__ = ("key", "_bids", "seq", "exchange_ts", "received_ts", "status", "updates")

    def __init__(self, key: MarketKey):
        self.key = key
        self._bids: dict[Outcome, dict[Decimal, Decimal]] = {Outcome.YES: {}, Outcome.NO: {}}
        self.seq: int | None = None
        self.exchange_ts: float | None = None
        self.received_ts: float = 0.0
        self.status: str = "open"
        self.updates: int = 0

    # ------------------------------------------------------------------ writes
    def replace(self, yes_bids: Iterable[tuple[Decimal, Decimal]], no_bids: Iterable[tuple[Decimal, Decimal]],
                *, ts: float, seq: int | None = None, exchange_ts: float | None = None) -> None:
        """Install a full snapshot."""
        self._bids[Outcome.YES] = {p: q for p, q in yes_bids if q > 0}
        self._bids[Outcome.NO] = {p: q for p, q in no_bids if q > 0}
        self._touch(ts, seq, exchange_ts)

    def apply_delta(self, outcome: Outcome, price: Decimal, delta: Decimal, *, ts: float,
                    seq: int | None = None, exchange_ts: float | None = None) -> None:
        """Add ``delta`` contracts at one bid level (negative removes). Kalshi's wire format."""
        side = self._bids[outcome]
        new = side.get(price, ZERO) + delta
        if new > 0:
            side[price] = new
        else:
            side.pop(price, None)
        self._touch(ts, seq, exchange_ts)

    def clear(self, *, ts: float, status: str = "closed") -> None:
        self._bids = {Outcome.YES: {}, Outcome.NO: {}}
        self.status = status
        self._touch(ts, None, None)

    def _touch(self, ts: float, seq: int | None, exchange_ts: float | None) -> None:
        self.received_ts = ts
        if seq is not None:
            self.seq = seq
        if exchange_ts is not None:
            self.exchange_ts = exchange_ts
        self.updates += 1

    # ------------------------------------------------------------------ reads
    def bids(self, outcome: Outcome) -> list[Level]:
        return [Level(p, q) for p, q in sorted(self._bids[outcome].items(), key=lambda kv: -kv[0])]

    def asks(self, outcome: Outcome) -> list[Level]:
        return [Level(ONE - p, q) for p, q in
                sorted(self._bids[outcome.opposite].items(), key=lambda kv: -kv[0])]

    def best_bid(self, outcome: Outcome) -> Level | None:
        side = self._bids[outcome]
        if not side:
            return None
        p = max(side)
        return Level(p, side[p])

    def best_ask(self, outcome: Outcome) -> Level | None:
        bid = self.best_bid(outcome.opposite)
        return Level(ONE - bid.price, bid.size) if bid else None

    def mid(self, outcome: Outcome = Outcome.YES) -> Decimal | None:
        b, a = self.best_bid(outcome), self.best_ask(outcome)
        if b and a:
            return (b.price + a.price) / 2
        return None

    def spread(self, outcome: Outcome = Outcome.YES) -> Decimal | None:
        b, a = self.best_bid(outcome), self.best_ask(outcome)
        return a.price - b.price if b and a else None

    @property
    def is_crossed(self) -> bool:
        """YES bid at or above the YES ask: impossible on a healthy book, so data is suspect."""
        y, n = self.best_bid(Outcome.YES), self.best_bid(Outcome.NO)
        return bool(y and n and y.price + n.price >= ONE)

    @property
    def is_empty(self) -> bool:
        return not self._bids[Outcome.YES] and not self._bids[Outcome.NO]

    def age(self, now: float) -> float:
        return now - self.received_ts if self.received_ts else float("inf")

    def sweep(self, outcome: Outcome, side: Side, quantity: Decimal, limit: Decimal | None = None) -> Sweep:
        """Walk the book as a marketable order would. Nothing is mutated.

        BUY ``outcome`` consumes that outcome's asks up to ``limit``; SELL consumes its bids
        down to ``limit``. Returns how much would fill, at what cost, level by level.
        """
        levels = self.asks(outcome) if side is Side.BUY else self.bids(outcome)
        out, want = Sweep(), quantity
        for lv in levels:
            if limit is not None and ((side is Side.BUY and lv.price > limit) or
                                      (side is Side.SELL and lv.price < limit)):
                break
            take = min(want, lv.size)
            if take <= 0:
                break
            out.levels.append(Level(lv.price, take))
            out.filled += take
            out.notional += take * lv.price
            want -= take
            if want <= 0:
                break
        return out

    def depth_at_or_better(self, outcome: Outcome, side: Side, limit: Decimal) -> Decimal:
        return self.sweep(outcome, side, Decimal("1e12"), limit).filled

    def consume(self, outcome: Outcome, side: Side, fills: Iterable[Level]) -> None:
        """Remove liquidity we (paper-)took, so the next paper order can't take it twice."""
        book_outcome = outcome.opposite if side is Side.BUY else outcome
        for lv in fills:
            price = ONE - lv.price if side is Side.BUY else lv.price
            self.apply_delta(book_outcome, price, -lv.size, ts=self.received_ts)

    def to_dict(self, depth: int = 10) -> dict:
        return {
            "key": str(self.key), "status": self.status, "seq": self.seq, "ts": self.received_ts,
            "yes_bids": [[str(l.price), str(l.size)] for l in self.bids(Outcome.YES)[:depth]],
            "no_bids": [[str(l.price), str(l.size)] for l in self.bids(Outcome.NO)[:depth]],
        }
