"""Paper trading: real order books, pretend money.

The simulator is deliberately pessimistic, because a paper result is only useful if the
real thing would do at least as well:

* **Latency.** Each order waits the configured venue latency before it is matched, and it
  is matched against the book *as it is then*. If the price moved away in those 150 ms,
  the paper order misses, exactly like the real one would.
* **Taker fills** walk the visible book level by level, pay the taker fee on every level,
  and remove the liquidity they took, so two paper orders can't both take the same offer.
* **Resting orders** never fill just because the price touches them; you would usually be
  at the back of the queue. They fill only when the market trades *through* them (someone
  offers below your bid), and then they pay the maker fee.
* **Post-only** orders that would take liquidity are rejected, as on the exchange.

There is no settlement shortcut: contracts are worth nothing until the market resolves.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from ..core.clock import Clock
from ..core.money import ZERO
from ..core.types import Fill, Liquidity, MarketKey, OrderRequest, OrderState, OrderStatus, Side, TimeInForce, Venue
from ..fees import FeeModel
from ..marketdata.book import OrderBook
from ..oms.portfolio import Account
from .base import Balance, ExecutionVenue, OrderAck, VenuePosition


@dataclass
class _Resting:
    req: OrderRequest
    remaining: Decimal
    venue_order_id: str


class PaperVenue(ExecutionVenue):
    can_trade = True
    cash_net_of_resting = False

    def __init__(self, venue: Venue, books: Callable[[MarketKey], OrderBook | None], fees: FeeModel,
                 account: Callable[[], Account], clock: Clock | None = None, latency_s: float = 0.15):
        super().__init__()
        self.venue = venue
        self._books = books
        self._fees = fees
        self._account = account
        self.clock = clock or Clock()
        self.latency_s = latency_s
        self.resting: dict[str, _Resting] = {}
        self._done: dict[str, OrderAck] = {}
        self._seq = 0
        self._trades = 0

    def _next_trade(self) -> int:
        self._trades += 1
        return self._trades

    def _next_id(self) -> str:
        self._seq += 1
        return f"paper-{self.venue.short.lower()}-{self._seq}"

    def _fill(self, req: OrderRequest, price: Decimal, qty: Decimal, liq: Liquidity, oid: str) -> Fill:
        inst = req.instrument
        fee = self._fees.fee(inst.venue, price, qty, liq, inst.market)
        return Fill(client_id=req.client_id, instrument=inst, side=req.side, price=price, quantity=qty,
                    fee=fee, liquidity=liq, venue_order_id=oid, trade_id=f"{oid}-t{self._next_trade()}",
                    ts=self.clock.now())

    # ------------------------------------------------------------------ orders
    async def place(self, req: OrderRequest) -> OrderAck:
        await self.clock.sleep(self.latency_s)
        oid = self._next_id()
        inst = req.instrument
        book = self._books(inst.key)
        if book is None or book.is_empty:
            return self._finish(OrderAck(req.client_id, oid, OrderStatus.REJECTED, reject_reason="no book"))

        sweep = book.sweep(inst.outcome, req.side, req.quantity, req.price)
        if req.post_only and sweep.filled > 0:
            return self._finish(OrderAck(req.client_id, oid, OrderStatus.REJECTED,
                                         reject_reason="post-only order would take liquidity"))
        if req.tif is TimeInForce.FOK and sweep.filled < req.quantity:
            return self._finish(OrderAck(req.client_id, oid, OrderStatus.CANCELED))

        fills = [self._fill(req, lv.price, lv.size, Liquidity.TAKER, oid) for lv in sweep.levels]
        book.consume(inst.outcome, req.side, sweep.levels)
        filled = sweep.filled
        if filled >= req.quantity:
            status = OrderStatus.FILLED
        elif req.tif is TimeInForce.GTC:
            self.resting[req.client_id] = _Resting(req, req.quantity - filled, oid)
            status = OrderStatus.PARTIALLY_FILLED if filled else OrderStatus.OPEN
            return OrderAck(req.client_id, oid, status, filled, fills)
        else:
            status = OrderStatus.CANCELED  # IOC remainder
        return self._finish(OrderAck(req.client_id, oid, status, filled, fills))

    def _finish(self, ack: OrderAck) -> OrderAck:
        self._done[ack.client_id] = ack
        return ack

    async def on_book(self, book: OrderBook) -> None:
        """Called on every book update: fill resting orders the market traded through."""
        if not self.resting:
            return
        for cid, r in list(self.resting.items()):
            inst = r.req.instrument
            if inst.key != book.key:
                continue
            if r.req.side is Side.BUY:
                through = [lv for lv in book.asks(inst.outcome) if lv.price < r.req.price]
            else:
                through = [lv for lv in book.bids(inst.outcome) if lv.price > r.req.price]
            available = sum((lv.size for lv in through), ZERO)
            if available <= 0:
                continue
            qty = min(r.remaining, available)
            r.remaining -= qty
            await self._emit_fill(self._fill(r.req, r.req.price, qty, Liquidity.MAKER, r.venue_order_id))
            if r.remaining <= 0:
                del self.resting[cid]
                self._done[cid] = OrderAck(cid, r.venue_order_id, OrderStatus.FILLED, r.req.quantity)

    async def cancel(self, order: OrderState) -> bool:
        r = self.resting.pop(order.request.client_id, None)
        if r:
            self._done[order.request.client_id] = OrderAck(order.request.client_id, r.venue_order_id,
                                                           OrderStatus.CANCELED, r.req.quantity - r.remaining)
        return True

    async def cancel_all(self) -> int:
        n = len(self.resting)
        for cid, r in list(self.resting.items()):
            self._done[cid] = OrderAck(cid, r.venue_order_id, OrderStatus.CANCELED, r.req.quantity - r.remaining)
        self.resting.clear()
        return n

    async def order_status(self, order: OrderState) -> OrderAck:
        cid = order.request.client_id
        if cid in self.resting:
            r = self.resting[cid]
            filled = r.req.quantity - r.remaining
            return OrderAck(cid, r.venue_order_id,
                            OrderStatus.PARTIALLY_FILLED if filled else OrderStatus.OPEN, filled)
        if cid in self._done:
            ack = self._done[cid]
            return OrderAck(cid, ack.venue_order_id, ack.status, ack.filled)  # fills already booked
        return OrderAck(cid, "", OrderStatus.REJECTED, reject_reason="unknown to paper venue")

    # ------------------------------------------------------------------ account
    async def balance(self) -> Balance:
        return Balance(self._account().cash)

    async def positions(self) -> list[VenuePosition]:
        return [VenuePosition(p.key, p.net_yes, p.cost) for p in self._account().open_positions()]
