"""The domain model every layer shares.

Both venues list *binary* markets: each contract pays $1 if its outcome happens and $0
otherwise. We model that uniformly:

* an :class:`Instrument` is one outcome of one market on one venue (``kalshi:KXNBAGAME-...-SAS:yes``);
* an order buys or sells an instrument at a limit price quoted *in that outcome's terms*;
* a position is a signed count of YES contracts (``net_yes``): +3 means three YES, -2 means two NO.

Venue adapters translate to and from their native shapes (Kalshi's YES-book ``bid``/``ask``,
Polymarket US's ``BUY_LONG``/``BUY_SHORT`` intents) so nothing above them has to care.
"""
from __future__ import annotations

import itertools
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from .money import ONE, ZERO


class Venue(StrEnum):
    KALSHI = "kalshi"
    POLYMARKET_US = "polymarket_us"

    @property
    def label(self) -> str:
        return {"kalshi": "Kalshi", "polymarket_us": "Polymarket US"}[self.value]

    @property
    def short(self) -> str:
        return {"kalshi": "KAL", "polymarket_us": "PMUS"}[self.value]


class Outcome(StrEnum):
    YES = "yes"
    NO = "no"

    @property
    def opposite(self) -> Outcome:
        return Outcome.NO if self is Outcome.YES else Outcome.YES


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class TimeInForce(StrEnum):
    GTC = "gtc"   # rests until filled or canceled (maker)
    IOC = "ioc"   # fills what it can now, cancels the rest (taker)
    FOK = "fok"   # fills completely now or not at all


class Purpose(StrEnum):
    """Why an order exists. Risk treats risk-reducing purposes differently."""
    OPEN = "open"       # adds exposure: the strategy's entry legs
    HEDGE = "hedge"     # completes a set after another leg filled
    UNWIND = "unwind"   # sells back an unhedged leg to get flat
    EXIT = "exit"       # closes a directional position (take-profit / stop-loss)

    @property
    def reduces_risk(self) -> bool:
        return self in (Purpose.UNWIND, Purpose.EXIT)


class OrderStatus(StrEnum):
    PENDING_NEW = "pending_new"    # sent, not yet acknowledged
    OPEN = "open"                  # acknowledged and resting
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"          # includes the unfilled remainder of an IOC
    REJECTED = "rejected"          # refused by pre-trade risk or by the venue
    UNKNOWN = "unknown"            # send timed out; reconciliation will decide

    @property
    def is_terminal(self) -> bool:
        return self in (OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED)

    @property
    def is_live(self) -> bool:
        return self in (OrderStatus.PENDING_NEW, OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED,
                        OrderStatus.UNKNOWN)


class Liquidity(StrEnum):
    MAKER = "maker"
    TAKER = "taker"


@dataclass(frozen=True, slots=True, order=True)
class MarketKey:
    venue: Venue
    market: str

    def __str__(self) -> str:
        return f"{self.venue.value}:{self.market}"


@dataclass(frozen=True, slots=True, order=True)
class Instrument:
    venue: Venue
    market: str
    outcome: Outcome

    @property
    def key(self) -> MarketKey:
        return MarketKey(self.venue, self.market)

    @property
    def complement(self) -> Instrument:
        """The other side of the same market. Owning both pays exactly $1."""
        return Instrument(self.venue, self.market, self.outcome.opposite)

    def __str__(self) -> str:
        return f"{self.venue.value}:{self.market}:{self.outcome.value}"

    @classmethod
    def parse(cls, text: str) -> Instrument:
        venue, rest = text.split(":", 1)
        market, outcome = rest.rsplit(":", 1)
        return cls(Venue(venue), market, Outcome(outcome))


_ids = itertools.count(1)


def new_client_id(prefix: str = "arb") -> str:
    """Unique, sortable-ish client order id. Kalshi echoes it back on fills."""
    return f"{prefix}-{int(time.time())}-{next(_ids)}-{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """What a strategy or executor asks for. Immutable once created."""
    instrument: Instrument
    side: Side
    price: Decimal          # limit, in this outcome's terms, dollars
    quantity: Decimal       # contracts
    tif: TimeInForce = TimeInForce.IOC
    strategy: str = ""
    purpose: Purpose = Purpose.OPEN
    post_only: bool = False
    group_id: str = ""      # ties the legs of one arb together in the journal
    reason: str = ""
    client_id: str = field(default_factory=new_client_id)

    @property
    def notional(self) -> Decimal:
        return self.price * self.quantity

    def describe(self) -> str:
        return (f"{self.side.value.upper()} {self.quantity} {self.instrument.outcome.value.upper()} "
                f"{self.instrument.venue.short}:{self.instrument.market} @ {self.price} {self.tif.value.upper()}")

    def to_dict(self) -> dict:
        return {
            "client_id": self.client_id, "instrument": str(self.instrument), "side": self.side.value,
            "price": str(self.price), "quantity": str(self.quantity), "tif": self.tif.value,
            "strategy": self.strategy, "purpose": self.purpose.value, "post_only": self.post_only,
            "group_id": self.group_id, "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class Fill:
    client_id: str
    instrument: Instrument
    side: Side
    price: Decimal
    quantity: Decimal
    fee: Decimal
    liquidity: Liquidity = Liquidity.TAKER
    venue_order_id: str = ""
    trade_id: str = ""
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "client_id": self.client_id, "instrument": str(self.instrument), "side": self.side.value,
            "price": str(self.price), "quantity": str(self.quantity), "fee": str(self.fee),
            "liquidity": self.liquidity.value, "venue_order_id": self.venue_order_id,
            "trade_id": self.trade_id, "ts": self.ts,
        }


@dataclass(slots=True)
class OrderState:
    """The OMS's live view of one order. Only the OMS mutates it."""
    request: OrderRequest
    status: OrderStatus = OrderStatus.PENDING_NEW
    venue_order_id: str = ""
    filled: Decimal = ZERO            # cumulative quantity the venue says filled (authoritative)
    booked: Decimal = ZERO            # quantity whose fill details (price, fee) we have booked
    notional_filled: Decimal = ZERO   # sum of price x quantity over booked fills
    fees: Decimal = ZERO
    reject_reason: str = ""
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    acked_latency_ms: float | None = None
    fills: list[Fill] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal:
        return self.request.quantity - self.filled

    @property
    def avg_price(self) -> Decimal | None:
        return (self.notional_filled / self.booked) if self.booked else None

    def to_dict(self) -> dict:
        return {
            **self.request.to_dict(), "status": self.status.value, "venue_order_id": self.venue_order_id,
            "filled": str(self.filled), "avg_price": str(self.avg_price) if self.avg_price is not None else None,
            "fees": str(self.fees), "reject_reason": self.reject_reason,
            "acked_latency_ms": self.acked_latency_ms,
        }


def payout(outcome: Outcome, yes_wins: bool) -> Decimal:
    """What one contract of ``outcome`` pays at settlement."""
    return ONE if (outcome is Outcome.YES) == yes_wins else ZERO
