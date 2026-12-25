"""Shared fixtures: a simulated market, paper venues and a scripted venue for edge cases."""
from __future__ import annotations

import asyncio
import tempfile
from decimal import Decimal
from pathlib import Path

from arbtrade.config import Config, RiskConfig
from arbtrade.core.clock import SimClock
from arbtrade.core.types import (Fill, Instrument, Liquidity, MarketKey, OrderRequest, OrderState, OrderStatus,
                                 Venue)
from arbtrade.journal import Journal
from arbtrade.marketdata.feeds import MarketData
from arbtrade.oms.manager import OrderManager
from arbtrade.oms.portfolio import Account
from arbtrade.risk.killswitch import KillSwitch
from arbtrade.venues.base import ExecutionVenue, OrderAck
from arbtrade.venues.paper import PaperVenue

D = Decimal
K, P = Venue.KALSHI, Venue.POLYMARKET_US


def key(venue: Venue, market: str) -> MarketKey:
    return MarketKey(venue, market)


def inst(text: str) -> Instrument:
    return Instrument.parse(text)


def set_book(md: MarketData, venue: Venue, market: str, yes_bids, no_bids, *, ts: float | None = None):
    """Bids in cents for readability: set_book(md, K, "M", [(40, 10)], [(55, 10)]) -> YES ask 45, NO ask 60."""
    b = md.ensure(key(venue, market))
    conv = lambda rows: [(D(p) / 100, D(q)) for p, q in rows]
    b.replace(conv(yes_bids), conv(no_bids), ts=md.clock.now() if ts is None else ts)
    return b


def run(coro):
    return asyncio.run(coro)


class World:
    """A clock, books, paper venues, accounts and an OMS in a temp folder."""

    def __init__(self, bankroll=100, venues=(K, P), risk: RiskConfig | None = None, gateways=None, mode="paper"):
        self.tmp = Path(tempfile.mkdtemp(prefix="arbtrade-test-"))
        self.clock = SimClock()
        self.md = MarketData(self.clock)
        self.cfg = Config(mode=mode, venues=list(venues), risk=risk or RiskConfig())
        self.accounts = {v: Account(v, D(bankroll)) for v in venues}
        self.journal = Journal(self.tmp / "journal.jsonl", self.clock)
        self.kill = KillSwitch(self.tmp / "KILL")
        self.gateways = gateways or {
            v: PaperVenue(v, self.md.book, self.cfg.fees, (lambda v=v: self.accounts[v]), self.clock, 0.05)
            for v in venues}
        self.oms = OrderManager(self.cfg, self.gateways, self.accounts, self.md, self.journal, self.kill,
                                self.clock, state_path=self.tmp / "state.json")

    def book(self, venue, market, yes_bids, no_bids):
        return set_book(self.md, venue, market, yes_bids, no_bids)


class ScriptedVenue(ExecutionVenue):
    """A venue whose fills you script: ``script(req) -> quantity filled`` (at the limit price)."""
    can_trade = True
    cash_net_of_resting = False

    def __init__(self, venue: Venue, script, account=None, raise_on=None):
        super().__init__()
        self.venue = venue
        self.script = script
        self.account = account
        self.raise_on = raise_on
        self.sent: list[OrderRequest] = []
        self.status_answers: dict[str, OrderAck] = {}
        self._n = 0

    async def place(self, req: OrderRequest) -> OrderAck:
        self.sent.append(req)
        if self.raise_on:
            exc = self.raise_on(req)
            if exc:
                raise exc
        qty = D(self.script(req))
        self._n += 1
        fills = [Fill(req.client_id, req.instrument, req.side, req.price, qty, D("0.01") * qty if qty else D(0),
                      Liquidity.TAKER, f"v{self._n}", f"t{self._n}")] if qty > 0 else []
        status = OrderStatus.FILLED if qty >= req.quantity else OrderStatus.CANCELED
        return OrderAck(req.client_id, f"v{self._n}", status, qty, fills)

    async def cancel(self, order: OrderState) -> bool:
        return True

    async def cancel_all(self) -> int:
        return 0

    async def balance(self):
        from arbtrade.venues.base import Balance
        return Balance(self.account.cash if self.account else D(0))

    async def positions(self):
        return []

    async def order_status(self, order: OrderState) -> OrderAck:
        return self.status_answers.get(order.request.client_id,
                                       OrderAck(order.request.client_id, "", OrderStatus.CANCELED, D(0)))
