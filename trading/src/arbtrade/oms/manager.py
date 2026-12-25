"""Order management system (OMS).

The OMS is the single doorway to the exchanges. Strategies and the executor never call a
venue directly; they hand an :class:`OrderRequest` to :meth:`OrderManager.submit`, which:

1. captures a :class:`RiskContext` (bankroll, exposure, today's P&L, the live book),
2. runs every pre-trade check and journals the verdict,
3. sends the order to the venue gateway (paper or live) with a timeout,
4. books fills into the per-venue :class:`Account` and journals them,
5. tracks the order's state until it is terminal.

Fills can also arrive later (a resting maker order gets hit); gateways push those to
:meth:`on_fill`, and anyone can ``await oms.wait_terminal(order)`` or ``wait_filled``.

Send timeouts are handled the way exchanges recommend: the order is marked ``UNKNOWN``
and *never re-sent*, because a retry could double the position. Reconciliation asks the
venue what really happened.
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable, Protocol

from ..config import Config
from ..core.clock import Clock
from ..core.money import ZERO
from ..core.types import (Fill, Instrument, MarketKey, OrderRequest, OrderState, OrderStatus, Side, Venue)
from ..journal import Journal
from ..marketdata.book import OrderBook
from ..risk.killswitch import KillSwitch
from ..risk.pretrade import RiskContext, Verdict, check
from ..venues.base import ExecutionVenue, OrderAck, SendTimeout, VenueError
from .portfolio import Account

SEND_TIMEOUT_S = 5.0


class BookSource(Protocol):
    def book(self, key: MarketKey) -> OrderBook | None: ...


@dataclass
class DayStart:
    day: str
    equity: Decimal


class OrderManager:
    def __init__(self, cfg: Config, venues: dict[Venue, ExecutionVenue], accounts: dict[Venue, Account],
                 books: BookSource, journal: Journal, kill: KillSwitch, clock: Clock | None = None,
                 state_path: Path | None = None, on_accounts_changed: Callable[[], None] | None = None):
        self.cfg = cfg
        self.venues = venues
        self.accounts = accounts
        self.books = books
        self.journal = journal
        self.kill = kill
        self.clock = clock or Clock()
        self.state_path = state_path
        self._on_accounts_changed = on_accounts_changed
        self.orders: dict[str, OrderState] = {}
        self._by_venue_id: dict[str, str] = {}
        self._seen_trades: set[str] = set()
        self._recent_sends: dict[Venue, deque[float]] = defaultdict(deque)
        self._changed: dict[str, asyncio.Event] = {}
        self._listeners: list[Callable[[OrderState], None]] = []
        self._day_start: dict[Venue, DayStart] = self._load_day_start()
        for v in venues.values():
            v.on_fill(self.on_fill)

    # ================================================================== queries
    def subscribe(self, fn: Callable[[OrderState], None]) -> None:
        self._listeners.append(fn)

    def live_orders(self, venue: Venue | None = None) -> list[OrderState]:
        return [o for o in self.orders.values() if o.status.is_live and
                (venue is None or o.request.instrument.venue is venue)]

    def bankroll(self, venue: Venue) -> Decimal:
        """Venue equity at cost (cash + money in open positions): the base of the 2% rule."""
        acct = self.accounts[venue]
        reserved = self.resting_buy_risk(venue, None) if self.venues[venue].cash_net_of_resting else ZERO
        return acct.cash + acct.exposure() + reserved

    def available_cash(self, venue: Venue) -> Decimal:
        """Cash not already promised to resting buy orders."""
        acct = self.accounts[venue]
        if self.venues[venue].cash_net_of_resting:
            return acct.cash
        return acct.cash - self.resting_buy_risk(venue, None)

    def day_pnl(self, venue: Venue) -> Decimal:
        eq = self.bankroll(venue)
        ds = self._day_start_for(venue, eq)
        return eq - ds.equity

    def resting_buy_risk(self, venue: Venue, key: MarketKey | None) -> Decimal:
        total = ZERO
        for o in self.live_orders(venue):
            r = o.request
            if r.side is Side.BUY and o.status is not OrderStatus.PENDING_NEW and (key is None or r.instrument.key == key):
                total += r.price * o.remaining
        return total

    def _pending_sells(self, inst: Instrument, exclude: str = "") -> Decimal:
        """Contracts of ``inst`` already offered in other working sell orders."""
        return sum((o.remaining for o in self.live_orders(inst.venue)
                    if o.request.side is Side.SELL and o.request.instrument == inst
                    and o.request.client_id != exclude), ZERO)

    def held(self, inst: Instrument) -> Decimal:
        pos = self.accounts[inst.venue].positions.get(inst.key)
        if not pos or pos.held is not inst.outcome:
            return ZERO
        return pos.contracts

    def risk_context(self, req: OrderRequest) -> RiskContext:
        inst = req.instrument
        acct = self.accounts[inst.venue]
        now = self.clock.now()
        sends = self._recent_sends[inst.venue]
        while sends and now - sends[0] > 60:
            sends.popleft()
        return RiskContext(
            bankroll=self.bankroll(inst.venue),
            cash=self.available_cash(inst.venue),
            market_exposure=acct.exposure(inst.key),
            resting_buy_risk=self.resting_buy_risk(inst.venue, inst.key),
            venue_open_risk=acct.exposure() + self.resting_buy_risk(inst.venue, None),
            held=self.held(inst),
            pending_sells=self._pending_sells(inst, exclude=req.client_id),
            day_pnl=self.day_pnl(inst.venue),
            orders_last_minute=len(sends),
            book=self.books.book(inst.key),
            now=now,
            kill_switch_on=self.kill.is_on(),
            live=self.cfg.live,
        )

    def preview(self, req: OrderRequest) -> Verdict:
        return check(req, self.risk_context(req), self.cfg.risk, self.cfg.fees, enabled_venues=list(self.venues))

    # ================================================================== submit
    async def submit(self, req: OrderRequest, *, verdict: Verdict | None = None) -> OrderState:
        """Risk-check and send one order. Never raises for a refusal; read ``state.status``."""
        state = OrderState(request=req, created=self.clock.now())
        self.orders[req.client_id] = state
        verdict = verdict or self.preview(req)
        if not verdict.approved:
            state.status, state.reject_reason = OrderStatus.REJECTED, "; ".join(verdict.reasons)
            self.journal.record("order_rejected", order=req.to_dict(), risk=verdict.to_dict())
            self._notify(state)
            return state

        self.journal.record("order_sent", order=req.to_dict(), risk=verdict.to_dict(), mode=self.cfg.mode)
        self._recent_sends[req.instrument.venue].append(self.clock.now())
        venue = self.venues[req.instrument.venue]
        t0 = self.clock.monotonic()
        try:
            ack = await asyncio.wait_for(venue.place(req), timeout=SEND_TIMEOUT_S)
        except (asyncio.TimeoutError, SendTimeout) as exc:
            state.status = OrderStatus.UNKNOWN
            state.reject_reason = f"send timed out: {exc!s}"[:300]
            self.journal.record("order_unknown", client_id=req.client_id, error=state.reject_reason)
            self._notify(state)
            asyncio.get_running_loop().create_task(self.reconcile_order(state))
            return state
        except VenueError as exc:
            state.status, state.reject_reason = OrderStatus.REJECTED, str(exc)[:500]
            self.journal.record("order_venue_rejected", client_id=req.client_id, error=state.reject_reason)
            self._notify(state)
            return state
        state.acked_latency_ms = round((self.clock.monotonic() - t0) * 1000, 1)
        await self._apply_ack(state, ack)
        return state

    async def _apply_ack(self, state: OrderState, ack: OrderAck) -> None:
        if ack.venue_order_id:
            state.venue_order_id = ack.venue_order_id
            self._by_venue_id[ack.venue_order_id] = state.request.client_id
        for f in ack.fills:
            self._book_fill(state, f)
        # The venue's cumulative count is authoritative even if fill details lag behind.
        state.filled = max(state.filled, ack.filled)
        if ack.status is OrderStatus.REJECTED:
            state.reject_reason = ack.reject_reason
        # Only move forward: a late ack must not resurrect a filled or canceled order.
        if not state.status.is_terminal:
            state.status = ack.status
            if state.filled >= state.request.quantity:
                state.status = OrderStatus.FILLED
            elif state.filled > 0 and ack.status is OrderStatus.OPEN:
                state.status = OrderStatus.PARTIALLY_FILLED
        state.updated = self.clock.now()
        self.journal.record("order_ack", client_id=state.request.client_id, status=state.status.value,
                            venue_order_id=state.venue_order_id, filled=str(state.filled),
                            avg_price=str(state.avg_price) if state.avg_price is not None else None,
                            latency_ms=state.acked_latency_ms, reason=state.reject_reason)
        self._notify(state)

    # ================================================================== fills
    def _book_fill(self, state: OrderState, fill: Fill) -> bool:
        key = fill.trade_id or f"{fill.client_id}:{fill.price}:{fill.quantity}:{fill.ts}"
        if key in self._seen_trades:
            return False
        self._seen_trades.add(key)
        state.fills.append(fill)
        state.booked += fill.quantity
        state.filled = max(state.filled, state.booked)
        state.notional_filled += fill.price * fill.quantity
        state.fees += fill.fee
        if state.filled >= state.request.quantity and state.status is not OrderStatus.FILLED:
            state.status = OrderStatus.FILLED
        realized = self.accounts[fill.instrument.venue].apply(fill)
        self.journal.record("fill", **fill.to_dict(), realized=str(realized))
        self._persist_accounts()
        return True

    async def on_fill(self, fill: Fill) -> None:
        """A fill reported asynchronously by a gateway (websocket or poll)."""
        cid = fill.client_id or self._by_venue_id.get(fill.venue_order_id, "")
        state = self.orders.get(cid)
        if state is None:
            # Not ours from this session (e.g. a manual trade in the app). Book it so the
            # account stays true, and say so.
            self.journal.record("fill_external", **fill.to_dict())
            self.accounts[fill.instrument.venue].apply(fill)
            self._persist_accounts()
            return
        if self._book_fill(state, fill):
            if state.status is OrderStatus.OPEN and state.filled < state.request.quantity:
                state.status = OrderStatus.PARTIALLY_FILLED
            state.updated = self.clock.now()
            self._notify(state)

    # ================================================================== cancel
    async def cancel(self, state: OrderState) -> bool:
        if state.status.is_terminal:
            return True
        venue = self.venues[state.request.instrument.venue]
        try:
            ok = await asyncio.wait_for(venue.cancel(state), timeout=SEND_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - journal and reconcile any failure
            self.journal.record("cancel_error", client_id=state.request.client_id, error=str(exc)[:300])
            await self.reconcile_order(state)
            return state.status.is_terminal
        if ok and not state.status.is_terminal:
            state.status = OrderStatus.CANCELED if state.filled < state.request.quantity else OrderStatus.FILLED
        self.journal.record("cancel", client_id=state.request.client_id, ok=ok, status=state.status.value)
        self._notify(state)
        return ok

    async def cancel_all(self, venue: Venue | None = None, reason: str = "") -> int:
        n = 0
        for v, gw in self.venues.items():
            if (venue is not None and v is not venue) or not gw.can_trade:
                continue
            try:
                n += await gw.cancel_all()
            except Exception as exc:  # noqa: BLE001
                # Don't pretend: leave the orders live and ask the venue about each one.
                self.journal.record("cancel_all_error", venue=v.value, error=str(exc)[:300])
                for o in self.live_orders(v):
                    await self.reconcile_order(o)
                continue
            for o in self.live_orders(v):
                o.status = OrderStatus.CANCELED
                self._notify(o)
        self.journal.record("cancel_all", venue=venue.value if venue else "all", count=n, reason=reason)
        return n

    # ================================================================== reconcile
    async def reconcile_order(self, state: OrderState) -> None:
        """Ask the venue for the truth about one order and adopt it."""
        venue = self.venues[state.request.instrument.venue]
        for attempt in range(5):
            try:
                ack = await venue.order_status(state)
            except Exception as exc:  # noqa: BLE001
                self.journal.record("reconcile_error", client_id=state.request.client_id,
                                    attempt=attempt, error=str(exc)[:300])
                await self.clock.sleep(0.5 * (attempt + 1))
                continue
            await self._apply_ack(state, ack)
            return
        self.kill.trip(f"could not reconcile order {state.request.client_id}")
        self.journal.record("kill_switch_on", reason="reconcile failed", client_id=state.request.client_id)

    async def sync_accounts(self) -> None:
        """Adopt the venue's own balance and positions (live mode). Journals any drift."""
        for v, gw in self.venues.items():
            if not gw.can_trade:
                continue
            try:
                bal, positions = await gw.balance(), await gw.positions()
            except Exception as exc:  # noqa: BLE001
                self.journal.record("sync_error", venue=v.value, error=str(exc)[:300])
                continue
            acct = self.accounts[v]
            if acct.cash != bal.cash:
                self.journal.record("sync_cash", venue=v.value, ours=str(acct.cash), venue_says=str(bal.cash))
                acct.cash = bal.cash
            seen = set()
            for vp in positions:
                seen.add(vp.key)
                pos = acct.position(vp.key)
                if pos.net_yes != vp.net_yes:
                    self.journal.record("sync_position", market=str(vp.key), ours=str(pos.net_yes),
                                        venue_says=str(vp.net_yes))
                    pos.net_yes = vp.net_yes
                    n = abs(vp.net_yes)
                    per = vp.cost / n if n else ZERO
                    pos.avg_yes = per if vp.net_yes > 0 else (1 - per if n else ZERO)
            for key, pos in acct.positions.items():
                if key not in seen and pos.net_yes != 0:
                    self.journal.record("sync_position", market=str(key), ours=str(pos.net_yes), venue_says="0")
                    pos.net_yes, pos.avg_yes = ZERO, ZERO
        self._persist_accounts()

    async def wait_terminal(self, state: OrderState, timeout: float) -> OrderState:
        deadline = self.clock.monotonic() + timeout
        while not state.status.is_terminal and self.clock.monotonic() < deadline:
            ev = self._changed.setdefault(state.request.client_id, asyncio.Event())
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout=max(0.0, deadline - self.clock.monotonic()))
            except asyncio.TimeoutError:
                break
        return state

    # ================================================================== bookkeeping
    def _notify(self, state: OrderState) -> None:
        ev = self._changed.get(state.request.client_id)
        if ev:
            ev.set()
        for fn in self._listeners:
            fn(state)

    def _persist_accounts(self) -> None:
        if self._on_accounts_changed:
            self._on_accounts_changed()

    def _day_start_for(self, venue: Venue, equity_now: Decimal) -> DayStart:
        today = self.clock.local_day()
        ds = self._day_start.get(venue)
        if ds is None or ds.day != today:
            ds = DayStart(today, equity_now)
            self._day_start[venue] = ds
            self._save_day_start()
        return ds

    def _load_day_start(self) -> dict[Venue, DayStart]:
        if not self.state_path or not self.state_path.exists():
            return {}
        raw = json.loads(self.state_path.read_text() or "{}").get(f"day_start:{self.cfg.mode}", {})
        return {Venue(v): DayStart(d["day"], Decimal(d["equity"])) for v, d in raw.items()}

    def _save_day_start(self) -> None:
        if not self.state_path:
            return
        raw = json.loads(self.state_path.read_text() or "{}") if self.state_path.exists() else {}
        raw[f"day_start:{self.cfg.mode}"] = {v.value: {"day": d.day, "equity": str(d.equity)}
                                             for v, d in self._day_start.items()}
        self.state_path.write_text(json.dumps(raw, indent=2))


def unhedged(states: list[OrderState]) -> dict[Instrument, Decimal]:
    """Net filled contracts per instrument across a set of orders (helper for the executor)."""
    out: dict[Instrument, Decimal] = defaultdict(lambda: ZERO)
    for s in states:
        sign = 1 if s.request.side is Side.BUY else -1
        out[s.request.instrument] += sign * s.filled
    return dict(out)
