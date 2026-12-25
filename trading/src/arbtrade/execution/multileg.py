"""Multi-leg execution with legging-risk control.

An arb is only an arb if *every* leg fills. Across two exchanges there is no atomic
"all or nothing" order, so between the first fill and the last the position is exposed
("legging risk"). This executor is the part of the system that manages that window.

Lifecycle of one :class:`SetPlan`::

        ┌─────────────┐  every leg passes   ┌──────────────┐
        │ PRE-TRADE   │ ── risk, jointly ─▶ │ ENTRY        │  sequential: least-liquid leg first,
        │ joint check │                     │ IOC per leg  │  later legs sized to what filled;
        └─────────────┘                     └──────┬───────┘  concurrent: all legs at once
              │ refused                            │
              ▼                                    ▼
          REJECTED                          ┌──────────────┐  a leg came up short: re-price it,
                                            │ HEDGE        │  paying up to max_hedge_loss per set
                                            │ (repair)     │  to complete, until hedge_timeout
                                            └──────┬───────┘
                                                   ▼
                                            ┌──────────────┐  whatever still doesn't match is sold
                                            │ UNWIND       │  back (IOC, widening price) until flat
                                            └──────┬───────┘
                                                   ▼
                  COMPLETE · PARTIAL · MISSED · UNWOUND · NAKED (kill switch tripped)

Every step is journaled under one ``group_id``, so ``arb journal`` can replay exactly what
happened to each leg and why.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Sequence

from ..core.money import CENT, ONE, ZERO, clamp_price
from ..core.types import Liquidity, Instrument, OrderRequest, OrderState, OrderStatus, Purpose, Side, TimeInForce
from ..oms.manager import OrderManager
from ..risk.pretrade import Verdict, order_max_loss, risk_cap


class SetOutcome(StrEnum):
    COMPLETE = "complete"      # every leg filled the same quantity: profit locked
    PARTIAL = "partial"        # some sets locked; the excess was unwound
    MISSED = "missed"          # the first leg didn't fill: no position, no cost
    UNWOUND = "unwound"        # legs filled but couldn't be completed; sold back to flat
    REJECTED = "rejected"      # pre-trade risk said no
    NAKED = "naked"            # could not complete or unwind: kill switch tripped


@dataclass(frozen=True)
class ExecPolicy:
    sequencing: str = "sequential"          # "sequential" | "concurrent"
    first_leg: str = "auto"                 # "auto" (least liquid first) | venue name
    max_slippage: Decimal = ZERO            # entry: how far past the quoted price a leg may fill
    max_hedge_loss: Decimal = Decimal("0.02")   # per set: what we'll pay to complete instead of unwinding
    hedge_timeout_s: float = 3.0
    unwind_slippage: Decimal = Decimal("0.02")  # first unwind attempt: this far through the bid
    unwind_attempts: int = 4
    unwind_backoff_s: float = 0.25


@dataclass(frozen=True)
class SetPlan:
    legs: tuple[Instrument, ...]
    quantity: Decimal
    limits: tuple[Decimal, ...]             # per-leg entry limit (quoted worst price + slippage)
    strategy: str
    reason: str = ""
    expected_edge: Decimal = ZERO           # per set, after fees, at quote time
    group_id: str = field(default_factory=lambda: f"set-{uuid.uuid4().hex[:10]}")


@dataclass
class LegResult:
    instrument: Instrument
    orders: list[OrderState] = field(default_factory=list)
    prefilled: Decimal = ZERO          # bought before the execution started (a maker's resting fill)
    prefilled_cost: Decimal = ZERO     # what those cost, fee included

    def _sum(self, side: Side, attr: str) -> Decimal:
        return sum((getattr(o, attr) for o in self.orders if o.request.side is side), ZERO)

    @property
    def bought(self) -> Decimal:
        return self._sum(Side.BUY, "filled")

    @property
    def sold(self) -> Decimal:
        return self._sum(Side.SELL, "filled")

    @property
    def net(self) -> Decimal:
        return self.prefilled + self.bought - self.sold

    @property
    def fees(self) -> Decimal:
        return sum((o.fees for o in self.orders), ZERO)

    def cash(self) -> Decimal:
        """Cash spent (negative) or received, using fill prices, else limits as an estimate."""
        total = ZERO
        for o in self.orders:
            px = o.avg_price if o.avg_price is not None else o.request.price
            amt = px * o.filled
            total += -amt if o.request.side is Side.BUY else amt
        return total - self.fees - self.prefilled_cost


@dataclass
class ExecutionReport:
    plan: SetPlan
    outcome: SetOutcome = SetOutcome.MISSED
    legs: list[LegResult] = field(default_factory=list)
    matched: Decimal = ZERO
    started: float = field(default_factory=time.monotonic)
    finished: float = 0.0
    notes: list[str] = field(default_factory=list)
    risk: list[dict] = field(default_factory=list)

    @property
    def pnl(self) -> Decimal:
        """Locked P&L: $1 per matched set at settlement, plus all cash in and out (fees included)."""
        return self.matched * ONE + sum((l.cash() for l in self.legs), ZERO)

    @property
    def duration_ms(self) -> float:
        return round(((self.finished or time.monotonic()) - self.started) * 1000, 1)

    def to_dict(self) -> dict:
        return {
            "group_id": self.plan.group_id, "strategy": self.plan.strategy, "outcome": self.outcome.value,
            "quantity": str(self.plan.quantity), "matched": str(self.matched), "pnl": str(self.pnl),
            "expected_edge_per_set": str(self.plan.expected_edge), "duration_ms": self.duration_ms,
            "legs": [{"instrument": str(l.instrument), "bought": str(l.bought), "sold": str(l.sold),
                      "fees": str(l.fees), "orders": [o.request.client_id for o in l.orders]} for l in self.legs],
            "notes": self.notes,
        }


class SetExecutor:
    def __init__(self, oms: OrderManager, policy: ExecPolicy | None = None):
        self.oms = oms
        self.policy = policy or ExecPolicy()
        self.clock = oms.clock

    # ------------------------------------------------------------------ public
    async def execute(self, plan: SetPlan, *, prefilled: dict[int, Decimal] | None = None,
                      policy: ExecPolicy | None = None) -> ExecutionReport:
        """Buy ``plan.quantity`` complete sets, or end flat trying.

        ``prefilled`` maps leg index -> contracts already bought (the maker strategy's resting
        leg that just filled); those legs are not bought again, only completed against.
        """
        pol = policy or self.policy
        rep = ExecutionReport(plan, legs=[LegResult(i) for i in plan.legs])
        j = self.oms.journal
        j.record("set_start", group_id=plan.group_id, strategy=plan.strategy, quantity=str(plan.quantity),
                 legs=[str(i) for i in plan.legs], limits=[str(x) for x in plan.limits],
                 expected_edge=str(plan.expected_edge), reason=plan.reason,
                 prefilled={str(k): str(v) for k, v in (prefilled or {}).items()})
        prefilled = prefilled or {}
        for i, q in prefilled.items():
            leg = plan.legs[i]
            rep.legs[i].prefilled = q
            rep.legs[i].prefilled_cost = plan.limits[i] * q + self.oms.cfg.fees.fee(
                leg.venue, plan.limits[i], q, Liquidity.MAKER, leg.market)
        to_buy = [i for i in range(len(plan.legs)) if i not in prefilled]

        verdicts = self.joint_check(plan, to_buy)
        rep.risk = [v.to_dict() for v in verdicts]
        if any(not v.approved for v in verdicts):
            rep.outcome = SetOutcome.REJECTED
            rep.notes += [r for v in verdicts for r in v.reasons]
            if prefilled:   # a resting leg already filled: we can't just walk away
                await self._unwind(plan, rep, pol, {i: q for i, q in prefilled.items()})
            return self._finish(rep)

        filled = dict(prefilled)
        if pol.sequencing == "concurrent" or prefilled:
            states = await asyncio.gather(*(self._buy(plan, rep, i, plan.quantity, plan.limits[i], Purpose.OPEN
                                                      if not prefilled else Purpose.HEDGE) for i in to_buy))
            for i, s in zip(to_buy, states, strict=True):
                filled[i] = filled.get(i, ZERO) + s.filled
        else:
            order = self._leg_order(plan, to_buy, pol)
            target = plan.quantity
            for n, i in enumerate(order):
                s = await self._buy(plan, rep, i, target, plan.limits[i], Purpose.OPEN if n == 0 else Purpose.HEDGE)
                filled[i] = s.filled
                if n == 0:
                    if s.filled <= 0:
                        rep.outcome = SetOutcome.MISSED
                        rep.notes.append("first leg did not fill; no position taken")
                        return self._finish(rep)
                    target = s.filled

        # Repair: lift every short leg toward the most-filled one, within max_hedge_loss.
        target = max(filled.values())
        deadline = self.clock.monotonic() + pol.hedge_timeout_s
        while any(filled[i] < target for i in filled) and self.clock.monotonic() < deadline:
            progressed = False
            for i in filled:
                short = target - filled[i]
                if short <= 0:
                    continue
                limit = self._hedge_limit(plan, i, pol)
                if limit is None:
                    continue
                s = await self._buy(plan, rep, i, short, limit, Purpose.HEDGE)
                filled[i] += s.filled
                progressed |= s.filled > 0
            if not progressed:
                await self.clock.sleep(0.1)

        rep.matched = min(filled.values())
        excess = {i: filled[i] - rep.matched for i in filled if filled[i] > rep.matched}
        if excess:
            rep.notes.append("unbalanced after hedging: " + ", ".join(f"{plan.legs[i]} +{q}" for i, q in excess.items()))
            await self._unwind(plan, rep, pol, excess)

        if any(l.net != rep.matched for l in rep.legs):
            rep.outcome = SetOutcome.NAKED
        elif rep.matched >= plan.quantity:
            rep.outcome = SetOutcome.COMPLETE
        elif rep.matched > 0:
            rep.outcome = SetOutcome.PARTIAL
        else:
            rep.outcome = SetOutcome.UNWOUND
        return self._finish(rep)

    # ------------------------------------------------------------------ risk
    def joint_check(self, plan: SetPlan, legs: Sequence[int]) -> list[Verdict]:
        """Check each leg, then check the legs that share a venue *together* against the 2%
        cap, so a later leg can never be refused after an earlier one has filled."""
        verdicts, per_venue = [], {}
        for n, i in enumerate(legs):
            req = self._request(plan, i, plan.quantity, plan.limits[i], Purpose.OPEN if n == 0 else Purpose.HEDGE)
            v = self.oms.preview(req)
            verdicts.append(v)
            loss, _ = order_max_loss(req, self.oms.cfg.fees)
            per_venue.setdefault(req.instrument.venue, []).append((req, loss))
        for venue, items in per_venue.items():
            if len(items) < 2:
                continue
            total = sum((loss for _, loss in items), ZERO)
            existing = sum((self.oms.accounts[venue].exposure(r.instrument.key) for r, _ in items), ZERO)
            cap = risk_cap(self.oms.bankroll(venue), self.oms.cfg.risk)
            v = Verdict()
            if total + existing > cap:
                v.fail("max_risk_joint", f"{len(items)} legs on {venue.value} risk {total + existing} together, over the cap {cap}")
            if total > self.oms.available_cash(venue):
                v.fail("cash_joint", f"{len(items)} legs on {venue.value} need {total}")
            if not v.checks:
                v.ok("max_risk_joint", f"{total + existing} <= {cap}")
            verdicts.append(v)
        return verdicts

    # ------------------------------------------------------------------ helpers
    def _request(self, plan: SetPlan, i: int, qty: Decimal, limit: Decimal, purpose: Purpose,
                 side: Side = Side.BUY) -> OrderRequest:
        cfg = self.oms.cfg.risk
        return OrderRequest(plan.legs[i], side, clamp_price(limit, cfg.min_price, cfg.max_price), qty,
                            TimeInForce.IOC, plan.strategy, purpose, group_id=plan.group_id,
                            reason=f"{purpose.value} leg {i + 1}/{len(plan.legs)}: {plan.reason}"[:200])

    async def _buy(self, plan: SetPlan, rep: ExecutionReport, i: int, qty: Decimal, limit: Decimal,
                   purpose: Purpose) -> OrderState:
        s = await self.oms.submit(self._request(plan, i, qty, limit, purpose))
        if s.status is OrderStatus.UNKNOWN:
            await self.oms.wait_terminal(s, timeout=5.0)
        rep.legs[i].orders.append(s)
        return s

    def _leg_order(self, plan: SetPlan, legs: list[int], pol: ExecPolicy) -> list[int]:
        """Send the leg most likely to miss first: a miss there costs nothing."""
        if pol.first_leg != "auto":
            return sorted(legs, key=lambda i: plan.legs[i].venue.value != pol.first_leg)

        def depth(i: int) -> Decimal:
            inst = plan.legs[i]
            book = self.oms.books.book(inst.key)
            return book.depth_at_or_better(inst.outcome, Side.BUY, plan.limits[i]) if book else ZERO
        return sorted(legs, key=depth)

    def _hedge_limit(self, plan: SetPlan, i: int, pol: ExecPolicy) -> Decimal | None:
        inst = plan.legs[i]
        book = self.oms.books.book(inst.key)
        ask = book.best_ask(inst.outcome) if book else None
        if ask is None:
            return None
        ceiling = plan.limits[i] + pol.max_hedge_loss
        if ask.price > ceiling:
            return None   # completing now would cost more than we agreed to pay; unwind instead
        return min(ceiling, ask.price + pol.max_slippage)

    async def _unwind(self, plan: SetPlan, rep: ExecutionReport, pol: ExecPolicy, excess: dict[int, Decimal]) -> None:
        for i, qty in excess.items():
            inst = plan.legs[i]
            left = qty
            for attempt in range(pol.unwind_attempts):
                if left <= 0:
                    break
                book = self.oms.books.book(inst.key)
                bid = book.best_bid(inst.outcome) if book else None
                if bid is None:
                    await self.clock.sleep(pol.unwind_backoff_s * (attempt + 1))
                    continue
                price = bid.price - pol.unwind_slippage * (attempt + 1)
                req = self._request(plan, i, left, max(price, CENT), Purpose.UNWIND, side=Side.SELL)
                s = await self.oms.submit(req)
                if s.status is OrderStatus.UNKNOWN:
                    await self.oms.wait_terminal(s, timeout=5.0)
                rep.legs[i].orders.append(s)
                left -= s.filled
                if left > 0:
                    await self.clock.sleep(pol.unwind_backoff_s)
            if left > 0:
                msg = f"could not unwind {left} of {inst}; position left open"
                rep.notes.append(msg)
                self.oms.kill.trip(msg, by="executor")
                self.oms.journal.record("kill_switch_on", reason=msg, group_id=plan.group_id)

    def _finish(self, rep: ExecutionReport) -> ExecutionReport:
        rep.finished = time.monotonic()
        self.oms.journal.record("set_done", **rep.to_dict())
        return rep
