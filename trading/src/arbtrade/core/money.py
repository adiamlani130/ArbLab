"""Exact money arithmetic.

Every price, size, fee and balance in the system is a ``Decimal``. Floats never touch
money: a binary contract pays exactly $1, fees round up to the cent, and an arb's edge
is often a single cent, so float drift would be a real bug, not a cosmetic one.
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

ZERO = Decimal(0)
ONE = Decimal(1)
CENT = Decimal("0.01")
TICK = CENT  # default price increment on both venues


def D(value: object, default: str | None = None) -> Decimal:
    """Coerce API values ("0.5600", 56, None, {"value": "0.56"}) to Decimal."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, dict):  # Polymarket US Amount {"value": "0.55", "currency": "USD"}
        value = value.get("value")
    if value is None or value == "":
        if default is None:
            raise ValueError("missing numeric value")
        return Decimal(default)
    if isinstance(value, float):
        value = repr(value)  # shortest round-trip text, never the binary expansion
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {value!r}") from exc


def ceil_cent(x: Decimal) -> Decimal:
    """Round up to the next cent (how Kalshi rounds fees)."""
    return x.quantize(CENT, rounding=ROUND_CEILING)


def floor_cent(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_FLOOR)


def to_tick(price: Decimal, tick: Decimal = TICK, *, up: bool) -> Decimal:
    """Snap a price onto the venue's grid, rounding in the direction the caller chooses.

    Buys round down and sells round up, so snapping never makes a limit worse for us.
    """
    steps = price / tick
    steps = steps.to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return (steps * tick).quantize(tick)


def clamp_price(price: Decimal, lo: Decimal = CENT, hi: Decimal = ONE - CENT) -> Decimal:
    return max(lo, min(hi, price))


def usd(x: Decimal | None, places: int = 2) -> str:
    """Format dollars for humans: ``$1.40``, ``-$0.03``."""
    if x is None:
        return "-"
    q = Decimal(1).scaleb(-places)
    v = x.quantize(q, rounding=ROUND_HALF_UP)
    return f"-${-v}" if v < 0 else f"${v}"


def cents(x: Decimal | None, places: int = 1) -> str:
    """Format a per-contract dollar amount as cents: ``Decimal('0.013')`` -> ``1.3¢``."""
    if x is None:
        return "-"
    q = Decimal(1).scaleb(-places)
    return f"{(x * 100).quantize(q, rounding=ROUND_HALF_UP)}¢"
