"""Positions, cash and P&L, per venue.

Accounting is done in YES terms. Every fill becomes a signed change in YES contracts at a
YES price: buying NO at 40¢ is selling YES at 60¢. One average-cost rule then covers
longs, shorts, partial closes and flips, and the numbers always tie out:

    equity = cash + Σ mark value of positions = starting cash + realized + unrealized

A NO position's mark value is ``contracts × (1 − YES mark)``. Its cost, which is also
the most it can lose, is ``contracts × (1 − average YES price)``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..core.money import ONE, ZERO
from ..core.types import Fill, MarketKey, Outcome, Side, Venue


def to_yes_terms(fill: Fill) -> tuple[Decimal, Decimal]:
    """(signed YES contracts, YES price) for a fill."""
    gains_yes = (fill.instrument.outcome is Outcome.YES) == (fill.side is Side.BUY)
    qty = fill.quantity if gains_yes else -fill.quantity
    price = fill.price if fill.instrument.outcome is Outcome.YES else ONE - fill.price
    return qty, price


@dataclass
class Position:
    key: MarketKey
    net_yes: Decimal = ZERO
    avg_yes: Decimal = ZERO        # average YES price of the open position
    realized: Decimal = ZERO       # closed P&L, after fees
    fees: Decimal = ZERO

    @property
    def held(self) -> Outcome | None:
        if self.net_yes > 0:
            return Outcome.YES
        if self.net_yes < 0:
            return Outcome.NO
        return None

    @property
    def contracts(self) -> Decimal:
        return abs(self.net_yes)

    @property
    def cost(self) -> Decimal:
        """Money tied up in the open position, which is also its maximum loss."""
        if self.net_yes > 0:
            return self.net_yes * self.avg_yes
        if self.net_yes < 0:
            return -self.net_yes * (ONE - self.avg_yes)
        return ZERO

    def value(self, yes_mark: Decimal | None) -> Decimal:
        if yes_mark is None:
            return self.cost
        if self.net_yes >= 0:
            return self.net_yes * yes_mark
        return -self.net_yes * (ONE - yes_mark)

    def unrealized(self, yes_mark: Decimal | None) -> Decimal:
        return self.value(yes_mark) - self.cost

    def apply(self, fill: Fill) -> tuple[Decimal, Decimal]:
        """Book a fill. Returns (P&L realized, cash change), both after the fee.

        Cash follows the position, not the order's label: both venues net YES against NO,
        so "buy NO at 40¢" while holding YES *closes* YES and pays out 60¢ per contract,
        exactly like "sell YES at 60¢".
        """
        d, p = to_yes_terms(fill)
        realized, cash = -fill.fee, -fill.fee
        net = self.net_yes
        opening = d
        if net != 0 and (net > 0) != (d > 0):
            closing = min(abs(net), abs(d))
            if net > 0:
                realized += closing * (p - self.avg_yes)
                cash += closing * p                     # sold YES
            else:
                realized += closing * (self.avg_yes - p)
                cash += closing * (ONE - p)             # sold NO (bought YES back)
            opening = d + closing if d < 0 else d - closing
            net = net + (d - opening)
            if net == 0:
                self.avg_yes = ZERO
        if opening != 0:
            cash -= abs(opening) * (p if opening > 0 else ONE - p)
            self.avg_yes = (abs(net) * self.avg_yes + abs(opening) * p) / (abs(net) + abs(opening))
            net += opening
        self.net_yes = net
        self.fees += fill.fee
        self.realized += realized
        return realized, cash

    def settle(self, yes_wins: bool) -> tuple[Decimal, Decimal]:
        """Resolve the market. Returns (cash paid out, P&L realized)."""
        payout = self.net_yes if (yes_wins and self.net_yes > 0) else (
            -self.net_yes if (not yes_wins and self.net_yes < 0) else ZERO)
        pnl = payout - self.cost
        self.realized += pnl
        self.net_yes, self.avg_yes = ZERO, ZERO
        return payout, pnl


@dataclass
class Account:
    """One venue's cash and positions."""
    venue: Venue
    cash: Decimal = ZERO
    positions: dict[MarketKey, Position] = field(default_factory=dict)
    realized: Decimal = ZERO
    fees: Decimal = ZERO

    def position(self, key: MarketKey) -> Position:
        if key not in self.positions:
            self.positions[key] = Position(key)
        return self.positions[key]

    def apply(self, fill: Fill) -> Decimal:
        """Book a fill; returns the P&L it realized."""
        realized, cash = self.position(fill.instrument.key).apply(fill)
        self.cash += cash
        self.realized += realized
        self.fees += fill.fee
        return realized

    def settle(self, key: MarketKey, yes_wins: bool) -> Decimal:
        if key not in self.positions:
            return ZERO
        payout, pnl = self.positions[key].settle(yes_wins)
        self.cash += payout
        self.realized += pnl
        return pnl

    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.net_yes != 0]

    def exposure(self, key: MarketKey | None = None) -> Decimal:
        """Cost (= max loss) of open positions, in one market or all of them."""
        if key is not None:
            p = self.positions.get(key)
            return p.cost if p else ZERO
        return sum((p.cost for p in self.positions.values()), ZERO)

    def equity(self, marks: dict[MarketKey, Decimal] | None = None) -> Decimal:
        marks = marks or {}
        return self.cash + sum((p.value(marks.get(p.key)) for p in self.positions.values()), ZERO)

    def to_dict(self) -> dict:
        return {
            "venue": self.venue.value, "cash": str(self.cash), "realized": str(self.realized),
            "fees": str(self.fees),
            "positions": {p.key.market: {"net_yes": str(p.net_yes), "avg_yes": str(p.avg_yes),
                                         "realized": str(p.realized), "fees": str(p.fees)}
                          for p in self.positions.values() if p.net_yes != 0 or p.realized != 0},
        }

    @classmethod
    def from_dict(cls, d: dict) -> Account:
        acct = cls(Venue(d["venue"]), Decimal(d["cash"]), realized=Decimal(d.get("realized", "0")),
                   fees=Decimal(d.get("fees", "0")))
        for market, p in d.get("positions", {}).items():
            key = MarketKey(acct.venue, market)
            acct.positions[key] = Position(key, Decimal(p["net_yes"]), Decimal(p["avg_yes"]),
                                           Decimal(p.get("realized", "0")), Decimal(p.get("fees", "0")))
        return acct
