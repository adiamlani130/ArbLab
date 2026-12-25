"""Exchange fee models.

Both venues charge a quadratic fee that peaks at 50¢ and vanishes near 0¢ and $1:

    fee = rate × contracts × price × (1 − price), rounded UP to the cent

* **Kalshi**: taker rate 0.07. Makers pay 0.0175 on series whose ``fee_type`` is
  ``quadratic_with_maker_fees`` (most big sports series) and nothing elsewhere. The
  engine reads each series' fee type at startup (``GET /series/{ticker}``) and calls
  :meth:`FeeModel.learn_kalshi_series`, so this is exact, not guessed. A series it could
  not look up is charged the maker fee, the conservative assumption.
* **Polymarket US**: makers pay nothing; the taker rate depends on category and your
  volume tier, so it is a config value (``[fees.polymarket_us] taker_rate``). The default
  is deliberately on the high side: an arb that only works with an optimistic fee is not
  an arb. Live fills report the real fee, and the dashboard shows both, so you can tune it.

Fees are charged per fill level and each is rounded up. That can only overstate the
true fee, never understate it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable

from .core.money import ONE, ZERO, ceil_cent
from .core.types import Liquidity, Venue

KALSHI_TAKER = Decimal("0.07")
KALSHI_MAKER = Decimal("0.0175")
POLYMARKET_US_TAKER_DEFAULT = Decimal("0.07")


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    taker_rate: Decimal
    maker_rate: Decimal = ZERO

    def rate(self, liquidity: Liquidity) -> Decimal:
        return self.taker_rate if liquidity is Liquidity.TAKER else self.maker_rate


@dataclass
class FeeModel:
    venues: dict[Venue, FeeSchedule] = field(default_factory=lambda: {
        Venue.KALSHI: FeeSchedule(KALSHI_TAKER, KALSHI_MAKER),
        Venue.POLYMARKET_US: FeeSchedule(POLYMARKET_US_TAKER_DEFAULT, ZERO),
    })
    # Kalshi series ticker -> schedule, learned from the exchange (fee_type, fee_multiplier).
    kalshi_series: dict[str, FeeSchedule] = field(default_factory=dict)

    # ------------------------------------------------------------------ setup
    def learn_kalshi_series(self, series: str, fee_type: str, multiplier: Decimal = ONE) -> FeeSchedule:
        """Record the exchange's published fee type for a series."""
        maker = KALSHI_MAKER * multiplier if fee_type == "quadratic_with_maker_fees" else ZERO
        taker = ZERO if fee_type == "free" else KALSHI_TAKER * multiplier
        sched = FeeSchedule(taker, maker)
        self.kalshi_series[series.upper()] = sched
        return sched

    def schedule(self, venue: Venue, market: str | None = None) -> FeeSchedule:
        if venue is Venue.KALSHI and market:
            series = market.split("-", 1)[0].upper()
            if series in self.kalshi_series:
                return self.kalshi_series[series]
        return self.venues[venue]

    # ------------------------------------------------------------------ math
    def fee(self, venue: Venue, price: Decimal, quantity: Decimal, liquidity: Liquidity = Liquidity.TAKER,
            market: str | None = None) -> Decimal:
        """Fee for one fill of ``quantity`` contracts at ``price``."""
        if quantity <= 0:
            return ZERO
        rate = self.schedule(venue, market).rate(liquidity)
        if rate == 0:
            return ZERO
        return ceil_cent(rate * quantity * price * (ONE - price))

    def fee_for_levels(self, venue: Venue, levels: Iterable, liquidity: Liquidity = Liquidity.TAKER,
                       market: str | None = None) -> Decimal:
        """Fee for a sweep across several price levels (each level is one fill)."""
        return sum((self.fee(venue, lv.price, lv.size, liquidity, market) for lv in levels), ZERO)

    def worst_case(self, venue: Venue, price: Decimal, quantity: Decimal, market: str | None = None) -> Decimal:
        """Fee assuming we pay the taker rate. Used by risk, which must not underestimate."""
        return self.fee(venue, price, quantity, Liquidity.TAKER, market)
