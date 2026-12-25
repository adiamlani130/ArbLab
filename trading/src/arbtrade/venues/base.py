"""The execution gateway contract.

A gateway is the only code that talks to an exchange's trading API. It can read balances,
positions and open orders, place a limit order, and cancel orders. **That is all.** There
is no deposit, withdraw, transfer, redeem or convert method on any gateway, and a test
fails if one is ever added. The API keys themselves can't withdraw on either venue, so a
bug or a leaked key can trade but can never move money out.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Awaitable, Callable

from ..core.types import Fill, MarketKey, OrderRequest, OrderState, OrderStatus, Venue

FillHandler = Callable[[Fill], Awaitable[None] | None]


@dataclass
class OrderAck:
    """The venue's answer to a send (or to a status query)."""
    client_id: str
    venue_order_id: str = ""
    status: OrderStatus = OrderStatus.OPEN
    filled: Decimal = Decimal(0)
    fills: list[Fill] = field(default_factory=list)   # fills known at ack time (IOC)
    reject_reason: str = ""
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Balance:
    cash: Decimal
    equity: Decimal | None = None   # cash + position value, when the venue reports it


@dataclass(frozen=True)
class VenuePosition:
    key: MarketKey
    net_yes: Decimal
    cost: Decimal


class VenueError(RuntimeError):
    """The venue refused or failed a request."""


class SendTimeout(VenueError):
    """An order send got no answer. It may or may not have reached the exchange."""


class ExecutionVenue(abc.ABC):
    venue: Venue
    can_trade: bool = False
    #: True when the venue's reported cash already excludes money reserved by resting buys
    #: (both live venues work this way; the paper simulator does not reserve).
    cash_net_of_resting: bool = True

    def __init__(self) -> None:
        self._fill_handlers: list[FillHandler] = []

    def on_fill(self, handler: FillHandler) -> None:
        """Register for fills that arrive later (resting orders filled by someone else)."""
        self._fill_handlers.append(handler)

    async def _emit_fill(self, fill: Fill) -> None:
        for h in self._fill_handlers:
            res = h(fill)
            if res is not None:
                await res

    async def start(self) -> None:  # open connections, subscribe to fills
        return None

    async def close(self) -> None:
        return None

    @abc.abstractmethod
    async def place(self, req: OrderRequest) -> OrderAck: ...

    @abc.abstractmethod
    async def cancel(self, order: OrderState) -> bool: ...

    @abc.abstractmethod
    async def cancel_all(self) -> int: ...

    @abc.abstractmethod
    async def balance(self) -> Balance: ...

    @abc.abstractmethod
    async def positions(self) -> list[VenuePosition]: ...

    @abc.abstractmethod
    async def order_status(self, order: OrderState) -> OrderAck:
        """Ask the venue what happened to an order (used to reconcile timeouts)."""
