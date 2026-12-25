"""The trading engine: wires feeds, strategies, risk, the OMS and the gateways into one loop.

::

    feeds ──▶ MarketData ──▶ PaperVenue.on_book (resting paper fills)
                    │
                    └──────▶ strategies.on_book ──▶ intents ──▶ dispatcher
                                                               │
                         Execute ──▶ SetExecutor ──┐           │ Place / Cancel
                                                   ▼           ▼
                                          OrderManager (pre-trade risk, journal)
                                                   │
                                   gateways: PaperVenue | KalshiVenue | PolymarketUSVenue

Strategies only ever *ask*. Every order passes the same risk checks in every mode, and the
engine refuses to start live unless every gate is open (see :meth:`Engine.live_gate`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .config import Config, Secrets, home as default_home
from .core.clock import Clock
from .core.types import Instrument, MarketKey, OrderRequest, OrderState, Side, TimeInForce, Venue
from .execution.multileg import ExecutionReport, SetExecutor, SetOutcome
from .journal import Journal
from .marketdata.book import OrderBook
from .marketdata.feeds import (Feed, KalshiPollingFeed, KalshiWebsocketFeed, MarketData, PolymarketUSPollingFeed,
                               PolymarketUSWebsocketFeed)
from .oms.manager import OrderManager
from .oms.portfolio import Account
from .risk.killswitch import KillSwitch
from .risk.pretrade import largest_size, risk_cap
from .strategy.base import Cancel, Execute, Intent, Place, Strategy
from .strategy.loader import Loaded
from .venues.base import ExecutionVenue
from .venues.paper import PaperVenue

log = logging.getLogger("arbtrade")

TIMER_S = 1.0
SYNC_S = 30.0
SETTLE_CHECK_S = 300.0


class LiveNotAllowed(RuntimeError):
    def __init__(self, reasons: list[str]):
        super().__init__("live trading is blocked:\n  - " + "\n  - ".join(reasons))
        self.reasons = reasons


def live_gate(cfg: Config, secrets: Secrets, loaded: list[Loaded], live_confirmed: bool) -> list[str]:
    """Every reason live trading can't start. Empty means every gate is open.

    Keys, a loss limit and an allow-list are required for each venue the strategies trade."""
    used = {k.venue for l in loaded for k in l.strategy.markets()} or set(cfg.venues)
    out = []
    if not live_confirmed:
        out.append("live needs `arb run --live` and typing 'yes' at the keyboard")
    out += [f"config: set {b}" for b in cfg.live_blockers() if any(b.endswith("." + v.value) for v in used)]
    for v in sorted(used, key=lambda v: v.value):
        if v not in cfg.venues:
            out.append(f"config: {v.value} is not in general.venues")
        if not secrets.has(v):
            out.append(f"no {v.label} keys in secrets.toml (run `arb doctor`)")
    for l in loaded:
        out += [f"{l.strategy.name}: {b}" for b in l.live_blockers]
    return out


# ====================================================================== context
class Context:
    """What a strategy may see and ask about. Read-only: it cannot place orders itself."""

    def __init__(self, engine: Engine):
        self._e = engine
        self.fees = engine.cfg.fees
        self.clock = engine.clock
        self.journal = engine.journal
        self.mode = engine.cfg.mode

    def book(self, key: MarketKey) -> OrderBook | None:
        return self._e.md.book(key)

    def held(self, inst: Instrument) -> Decimal:
        return self._e.oms.held(inst)

    def affordable(self, inst: Instrument, price: Decimal) -> Decimal:
        """Most whole contracts of ``inst`` at ``price`` that the 2% rule and cash allow right now."""
        oms = self._e.oms
        bankroll = oms.bankroll(inst.venue)
        acct = oms.accounts[inst.venue]
        room = risk_cap(bankroll, self._e.cfg.risk) - acct.exposure(inst.key) - oms.resting_buy_risk(inst.venue, inst.key)
        room = min(room, oms.available_cash(inst.venue))
        probe = OrderRequest(inst, Side.BUY, price, Decimal(1), TimeInForce.IOC)
        return largest_size(room, price, probe, self.fees)


# ====================================================================== engine
@dataclass
class EngineStats:
    started: float = field(default_factory=time.time)
    book_updates: int = 0
    intents: int = 0
    dropped: int = 0
    errors: int = 0
    last_error: str = ""


class Engine:
    def __init__(self, cfg: Config, strategies: list[Loaded], *, secrets: Secrets | None = None,
                 home: Path | None = None, clock: Clock | None = None, md: MarketData | None = None,
                 feeds: bool = True, live_confirmed: bool = False, observe: bool = False):
        self.cfg = cfg
        self.loaded = strategies
        self.strategies: list[Strategy] = [l.strategy for l in strategies]
        self.secrets = secrets or Secrets()
        self.home = home or default_home()
        self.home.mkdir(parents=True, exist_ok=True)
        self.clock = clock or Clock()
        self.md = md or MarketData(self.clock)
        self.use_feeds = feeds
        self.observe = observe            # scan mode: strategies run, nothing is ever sent
        self.stats = EngineStats(started=self.clock.now())
        self.events: deque[str] = deque(maxlen=200)

        if cfg.live and not observe:
            blockers = self.live_gate(live_confirmed)
            if blockers:
                raise LiveNotAllowed(blockers)

        self.journal = Journal(self.home / f"journal-{cfg.mode}.jsonl", self.clock)
        self.kill = KillSwitch(self.home / "KILL")
        self.accounts = self._load_accounts()
        self.gateways: dict[Venue, ExecutionVenue] = self._build_gateways()
        self.oms = OrderManager(cfg, self.gateways, self.accounts, self.md, self.journal, self.kill, self.clock,
                                state_path=self.home / "state.json", on_accounts_changed=self._save_accounts)
        self.executor = SetExecutor(self.oms)
        self.ctx = Context(self)
        self.feeds: list[Feed] = []

        self._watchers: dict[MarketKey, list[Strategy]] = {}
        for s in self.strategies:
            for k in s.markets():
                self._watchers.setdefault(k, []).append(s)
        self._by_name = {s.name: s for s in self.strategies}
        self._busy: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._stop = asyncio.Event()
        self._kill_seen = self.kill.is_on()

        self.md.subscribe(self._on_book)
        self.oms.subscribe(self._on_order)
        self.journal.subscribe(self._on_journal)

    # ------------------------------------------------------------------ live gate
    def live_gate(self, live_confirmed: bool) -> list[str]:
        return live_gate(self.cfg, self.secrets, self.loaded, live_confirmed)

    # ------------------------------------------------------------------ build
    def _paper_path(self) -> Path:
        return self.home / "paper.json"

    def _load_accounts(self) -> dict[Venue, Account]:
        if self.cfg.live:
            return {v: Account(v) for v in self.cfg.venues}   # filled from the venue by sync_accounts()
        saved = {}
        if self._paper_path().exists():
            raw = json.loads(self._paper_path().read_text() or "{}")
            saved = {Venue(k): Account.from_dict(d) for k, d in raw.get("accounts", {}).items()}
        return {v: saved.get(v) or Account(v, self.cfg.paper.bankroll.get(v, Decimal(100))) for v in self.cfg.venues}

    def _save_accounts(self) -> None:
        if self.cfg.live:
            return
        tmp = self._paper_path().with_suffix(".tmp")
        tmp.write_text(json.dumps({"accounts": {v.value: a.to_dict() for v, a in self.accounts.items()}}, indent=2))
        tmp.replace(self._paper_path())

    def _build_gateways(self) -> dict[Venue, ExecutionVenue]:
        gws: dict[Venue, ExecutionVenue] = {}
        ep = self.cfg.endpoints
        for v in self.cfg.venues:
            if not self.cfg.live:
                gws[v] = PaperVenue(v, self.md.book, self.cfg.fees, (lambda v=v: self.accounts[v]), self.clock,
                                    self.cfg.paper.latency_s.get(v, 0.15))
            elif v is Venue.KALSHI:
                from .venues.kalshi import KalshiVenue
                gws[v] = KalshiVenue(ep.kalshi_rest, ep.kalshi_ws, self.secrets.kalshi)
            else:
                from .venues.polymarket_us import PolymarketUSVenue
                gws[v] = PolymarketUSVenue(ep.polymarket_us_api, ep.polymarket_us_ws, self.secrets.polymarket_us)
        return gws

    def _build_feeds(self) -> list[Feed]:
        markets: dict[Venue, list[str]] = {}
        for k in self._watchers:
            markets.setdefault(k.venue, []).append(k.market)
        ep, mode, out = self.cfg.endpoints, self.cfg.market_data, []
        for v, ms in markets.items():
            ws = mode == "ws" or (mode == "auto" and self.secrets.has(v))
            if v is Venue.KALSHI:
                if ws and self.secrets.kalshi:
                    from .venues.kalshi import KalshiSigner
                    out.append(KalshiWebsocketFeed(self.md, ms, ep.kalshi_ws, KalshiSigner(self.secrets.kalshi)))
                else:
                    out.append(KalshiPollingFeed(self.md, ms, ep.kalshi_rest, self.cfg.poll_interval_s))
            else:
                if ws and self.secrets.polymarket_us:
                    from .venues.polymarket_us import PolymarketUSSigner
                    out.append(PolymarketUSWebsocketFeed(self.md, ms, ep.polymarket_us_ws,
                                                         PolymarketUSSigner(self.secrets.polymarket_us)))
                else:
                    out.append(PolymarketUSPollingFeed(self.md, ms, ep.polymarket_us_public, self.cfg.poll_interval_s))
        return out

    async def learn_fees(self) -> None:
        """Ask Kalshi which fee schedule each series uses (some charge makers, most don't)."""
        from .universe import PublicData
        series = sorted({k.market.split("-")[0] for k in self._watchers if k.venue is Venue.KALSHI})
        if not series:
            return
        async with PublicData(self.cfg.endpoints) as pub:
            for s in series:
                try:
                    fee_type, mult = await pub.kalshi_series_fee(s)
                    self.cfg.fees.learn_kalshi_series(s, fee_type, mult)
                    self.journal.record("fee_schedule", series=s, fee_type=fee_type, multiplier=str(mult))
                except Exception as exc:  # noqa: BLE001 - keep the conservative default
                    self.event(f"fee lookup failed for {s}; using the taker-only default ({exc})")

    # ------------------------------------------------------------------ run
    async def run(self, *, duration_s: float | None = None) -> None:
        self.journal.record("engine_start", mode=self.cfg.mode, strategies=[s.describe() for s in self.strategies],
                            markets=len(self._watchers), config=str(self.cfg.path or "defaults"))
        self.event(f"engine started in {self.cfg.mode.upper()} mode, {len(self.strategies)} strategies, "
                   f"{len(self._watchers)} markets")
        for gw in self.gateways.values():
            await gw.start()
        if self.cfg.live:
            await self.oms.sync_accounts()
        if self.use_feeds:
            await self.learn_fees()
            self.feeds = self._build_feeds()
            for f in self.feeds:
                self._spawn(f.run(), f"feed-{f.venue.value}")
        await self.start_strategies()
        self._spawn(self._timer(), "timer")
        if self.cfg.live:
            self._spawn(self._sync_loop(), "sync")
        try:
            if duration_s is None:
                await self._stop.wait()
            else:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=duration_s)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self.shutdown()

    async def start_strategies(self) -> None:
        for s in self.strategies:
            await self.dispatch(s, await s.on_start(self.ctx))

    def stop(self) -> None:
        self._stop.set()

    async def shutdown(self) -> None:
        self.event("shutting down: cancelling resting orders")
        for s in self.strategies:
            try:
                await self.dispatch(s, await s.on_stop())
            except Exception as exc:  # noqa: BLE001
                self._error(exc)
        # Let in-flight executions finish their hedge/unwind; never abandon a half-built set.
        pending = [t for t in self._tasks if t.get_name().startswith("exec")]
        if pending:
            await asyncio.wait(pending, timeout=15)
        await self.oms.cancel_all(reason="shutdown")
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for gw in self.gateways.values():
            await gw.close()
        self.journal.record("engine_stop", stats=self.stats.__dict__)

    # ------------------------------------------------------------------ events in
    async def _on_book(self, book: OrderBook) -> None:
        self.stats.book_updates += 1
        gw = self.gateways.get(book.key.venue)
        if isinstance(gw, PaperVenue):
            await gw.on_book(book)                       # paper resting orders fill before strategies look
        for s in self._watchers.get(book.key, ()):
            try:
                intents = s.on_book(book)
            except Exception as exc:  # noqa: BLE001 - one strategy's bug must not stop the others
                self._error(exc, s)
                continue
            if intents:
                await self.dispatch(s, intents)

    def _on_order(self, state: OrderState) -> None:
        s = self._by_name.get(state.request.strategy)
        if s is None:
            return
        try:
            intents = s.on_order(state)
        except Exception as exc:  # noqa: BLE001
            self._error(exc, s)
            return
        if intents:
            self._spawn(self.dispatch(s, intents), "order-intents")

    def _on_journal(self, rec: dict) -> None:
        k, d = rec["kind"], rec["data"]
        if k == "fill":
            self.event(f"FILL {d.get('side')} {d.get('quantity')} {d.get('instrument')} @ {d.get('price')} "
                       f"fee {d.get('fee')}")
        elif k in ("order_rejected", "order_venue_rejected"):
            reasons = (d.get("risk") or {}).get("reasons") or [d.get("error", "")]
            self.event(f"REJECTED {(d.get('order') or {}).get('instrument', d.get('client_id', ''))}: {'; '.join(reasons)[:120]}")
        elif k == "set_done":
            self.event(f"SET {d.get('outcome', '').upper()} {d.get('group_id')} pnl {d.get('pnl')}")
        elif k in ("kill_switch_on", "order_unknown", "sync_cash", "sync_position"):
            self.event(f"{k.upper()} {json.dumps(d)[:140]}")

    # ------------------------------------------------------------------ intents out
    async def dispatch(self, s: Strategy, intents: list[Intent]) -> None:
        """Executions run concurrently (one per key). Orders and cancels from one decision run
        in the order given, so a re-quote cancels the old bid before the new one goes out."""
        orders: list[Place | Cancel] = []
        for it in intents:
            self.stats.intents += 1
            if self.observe:
                if isinstance(it, Execute):
                    self._drop(s, it, "scan mode")
                    self.event(f"SIGNAL {it.plan.reason}")
                else:
                    self.stats.dropped += 1
                continue
            if isinstance(it, Execute):
                if self.kill.is_on() or it.key in self._busy:
                    self._drop(s, it, "kill switch is on" if self.kill.is_on() else "already executing")
                    continue
                self._busy.add(it.key)
                self._spawn(self._execute(s, it), f"exec-{it.key}")
            elif isinstance(it, Place) and self.kill.is_on() and not it.request.purpose.reduces_risk:
                self.stats.dropped += 1
            else:
                orders.append(it)
        if orders:
            self._spawn(self._send_in_order(orders), "orders")

    async def _send_in_order(self, items: list[Place | Cancel]) -> None:
        for it in items:
            if isinstance(it, Cancel):
                await self.oms.cancel(it.order)
            else:
                await self._place(it)

    def _drop(self, s: Strategy, it: Execute, why: str) -> None:
        self.stats.dropped += 1
        rep = ExecutionReport(it.plan, outcome=SetOutcome.REJECTED, notes=[f"not sent: {why}"])
        rep.finished = rep.started
        try:
            s.on_report(rep)
        except Exception as exc:  # noqa: BLE001
            self._error(exc, s)

    async def _execute(self, s: Strategy, it: Execute) -> None:
        try:
            rep = await self.executor.execute(it.plan, prefilled=it.prefilled, policy=it.policy)
        except Exception as exc:  # noqa: BLE001 - a crash mid-set is exactly when we must stop
            self._error(exc, s)
            self.kill.trip(f"execution crashed: {type(exc).__name__}: {exc}"[:200])
            rep = ExecutionReport(it.plan, outcome=SetOutcome.NAKED, notes=[f"crashed: {exc}"])
        finally:
            self._busy.discard(it.key)
        await self.dispatch(s, s.on_report(rep))

    async def _place(self, it: Place) -> None:
        state = await self.oms.submit(it.request)
        if it.on_sent:
            it.on_sent(state)

    # ------------------------------------------------------------------ background loops
    async def _timer(self) -> None:
        last_settle = 0.0
        while True:
            await self.clock.sleep(TIMER_S)
            now = self.clock.now()
            on = self.kill.is_on()
            if on and not self._kill_seen:
                self.event(f"KILL SWITCH ON: {self.kill.reason()} — cancelling every resting order")
                await self.oms.cancel_all(reason="kill switch")
            self._kill_seen = on
            for s in self.strategies:
                try:
                    intents = s.on_timer(now)
                except Exception as exc:  # noqa: BLE001
                    self._error(exc, s)
                    continue
                if intents:
                    await self.dispatch(s, intents)
            if not self.cfg.live and self.use_feeds and now - last_settle > SETTLE_CHECK_S:
                last_settle = now
                self._spawn(self.settle_paper(), "settle")

    async def _sync_loop(self) -> None:
        while True:
            await self.clock.sleep(SYNC_S)
            await self.oms.sync_accounts()

    async def settle_paper(self) -> int:
        """Pay out paper positions in markets the venues have settled."""
        from .universe import PublicData
        n = 0
        async with PublicData(self.cfg.endpoints) as pub:
            for v, acct in self.accounts.items():
                for pos in list(acct.open_positions()):
                    try:
                        if v is Venue.KALSHI:
                            m = await pub.kalshi_market(pos.key.market)
                            result = m.get("result") if m.get("status") in ("settled", "finalized", "determined") else None
                        else:
                            result = await pub.poly_settlement(pos.key.market)
                    except Exception:  # noqa: BLE001 - try again next round
                        continue
                    if result in ("yes", "no"):
                        pnl = acct.settle(pos.key, result == "yes")
                        self.journal.record("paper_settle", market=str(pos.key), result=result, pnl=str(pnl))
                        self.event(f"SETTLED {pos.key} -> {result.upper()}, P&L {pnl}")
                        n += 1
        if n:
            self._save_accounts()
        return n

    # ------------------------------------------------------------------ helpers
    def _spawn(self, coro, name: str) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            self._error(t.exception())

    def _error(self, exc: BaseException, s: Strategy | None = None) -> None:
        self.stats.errors += 1
        self.stats.last_error = f"{type(exc).__name__}: {exc}"[:200]
        where = f" in {s.name}" if s else ""
        self.event(f"ERROR{where}: {self.stats.last_error}")
        log.exception("error%s", where, exc_info=exc)
        try:
            self.journal.record("error", where=where.strip(), error=self.stats.last_error)
        except Exception:  # noqa: BLE001
            pass

    def event(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S", time.localtime(self.clock.now()))
        self.events.append(f"{stamp}  {text}")

    # ------------------------------------------------------------------ status for the dashboard / CLI
    def snapshot(self) -> dict:
        now = self.clock.now()
        venues = {}
        for v, acct in self.accounts.items():
            bank = self.oms.bankroll(v)
            venues[v] = {
                "cash": acct.cash, "exposure": acct.exposure(), "bankroll": bank, "day_pnl": self.oms.day_pnl(v),
                "risk_cap": risk_cap(bank, self.cfg.risk), "realized": acct.realized, "fees": acct.fees,
                "loss_limit": self.cfg.risk.daily_loss_limit_usd.get(v),
                "positions": acct.open_positions(),
            }
        return {
            "now": now, "mode": self.cfg.mode, "kill": self.kill.is_on(), "kill_reason": self.kill.reason(),
            "uptime": now - self.stats.started, "stats": self.stats,
            "feeds": [self.md.feed_status(f.venue) for f in self.feeds],
            "venues": venues, "orders": self.oms.live_orders(),
            "recent_orders": sorted(self.oms.orders.values(), key=lambda o: o.created)[-12:],
            "strategies": self.strategies, "events": list(self.events)[-14:],
        }
