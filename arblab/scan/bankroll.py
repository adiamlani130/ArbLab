"""Order sizing for the scanners: the 2% rule.

Every leg of a trade must fit `RISK` (2%) of that venue's bankroll, counting the
worst-case fee. The bankroll is yours to set, from the command line
(`arblab scan --kalshi-bankroll 250`) or the environment (ARBLAB_KALSHI_BANKROLL,
ARBLAB_POLY_BANKROLL). The defaults are round example numbers, not anyone's account.
"""
from __future__ import annotations

import os

RISK = 0.02

# One shared dict: every scanner module reads it at call time, so set_bankroll() reaches all of them.
BANKROLL: dict[str, float] = {
    "kalshi": float(os.environ.get("ARBLAB_KALSHI_BANKROLL", 100.0)),
    "poly": float(os.environ.get("ARBLAB_POLY_BANKROLL", 100.0)),
}


def set_bankroll(kalshi: float | None = None, poly: float | None = None) -> dict[str, float]:
    """Change the bankroll used for sizing (dollars per venue). Returns the new values."""
    if kalshi is not None:
        BANKROLL["kalshi"] = float(kalshi)
    if poly is not None:
        BANKROLL["poly"] = float(poly)
    return dict(BANKROLL)


def per_trade(venue: str) -> float:
    """Most a single leg may risk on `venue`, in dollars."""
    return BANKROLL[venue] * RISK
