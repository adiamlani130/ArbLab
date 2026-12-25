"""Strategy interface.

A strategy is *pure decision logic*. It never talks to an exchange. It reacts to book
updates and order events, and answers with intents (:class:`Execute` a set, :class:`Quote`
a resting order, :class:`Cancel` one). The engine turns intents into orders through the
executor and OMS, where every risk check runs.

That separation is what makes the same strategy code run unchanged in a tape replay, in
paper trading and live: only the gateways underneath change.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Union

from ..core.types import MarketKey, OrderRequest, OrderState
from ..execution.edge import EdgeSnapshot
from ..execution.multileg import ExecPolicy, ExecutionReport, SetPlan
from ..marketdata.book import OrderBook

if TYPE_CHECKING:
    from ..engine import Context


@dataclass(frozen=True)
class Execute:
    """Buy complete sets now (taker), or complete one whose resting leg just filled."""
    plan: SetPlan
    policy: ExecPolicy | None = None
    prefilled: dict[int, Decimal] | None = None
    key: str = ""             # one execution per key at a time (usually the set's name)


@dataclass(frozen=True)
class Place:
    """Send one order (a resting quote, or a directional rule's entry/exit)."""
    request: OrderRequest
    key: str = ""
    on_sent: Callable[[OrderState], None] | None = None   # told the resulting order state


@dataclass(frozen=True)
class Cancel:
    order: OrderState
    key: str = ""


Intent = Union[Execute, Place, Cancel]


class Strategy(abc.ABC):
    name: str = "strategy"
    kind: str = "base"

    def __init__(self) -> None:
        self.ctx: Context | None = None
        self.notes: list[str] = []

    # ---- wiring --------------------------------------------------------------
    @abc.abstractmethod
    def markets(self) -> set[MarketKey]:
        """Every market whose book this strategy needs."""

    async def on_start(self, ctx: Context) -> list[Intent]:
        self.ctx = ctx
        return []

    async def on_stop(self) -> list[Intent]:
        return []

    # ---- events --------------------------------------------------------------
    @abc.abstractmethod
    def on_book(self, book: OrderBook) -> list[Intent]:
        """A book this strategy watches changed. Must be fast and must not block."""

    def on_order(self, order: OrderState) -> list[Intent]:
        """One of this strategy's orders changed state (ack, fill, cancel)."""
        return []

    def on_report(self, report: ExecutionReport) -> list[Intent]:
        """An execution this strategy asked for finished."""
        return []

    def on_timer(self, now: float) -> list[Intent]:
        return []

    # ---- monitoring ----------------------------------------------------------
    def monitor(self) -> list[EdgeSnapshot]:
        """Rows for the dashboard's opportunity table."""
        return []

    def describe(self) -> str:
        return f"{self.kind}: {self.name}"


@dataclass
class StrategyStats:
    signals: int = 0
    executions: int = 0
    complete: int = 0
    partial: int = 0
    missed: int = 0
    unwound: int = 0
    rejected: int = 0
    naked: int = 0
    pnl: Decimal = Decimal(0)
    last: list[dict] = field(default_factory=list)

    def add(self, rep: ExecutionReport) -> None:
        self.executions += 1
        name = rep.outcome.value
        if hasattr(self, name):
            setattr(self, name, getattr(self, name) + 1)
        self.pnl += rep.pnl
        self.last = (self.last + [rep.to_dict()])[-20:]
