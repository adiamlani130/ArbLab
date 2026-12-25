"""Fee and sizing math for Kalshi and Polymarket US.

Kalshi:  fee = ceil_to_cent(rate * C * P * (1-P)) per order.
         taker rate 0.07; makers pay 0.0175 on series with fee_type
         'quadratic_with_maker_fees' (most big sports series), 0 otherwise.
Polymarket US: fee = coef * C * P * (1-P); API taker coef 0.0695, app 0.11
         under $10k/month; makers pay 0. (Rounding not published; we round up
         to the cent to stay conservative.)
Check these against the live fee schedule before trading.
"""
import math

KALSHI_TAKER = 0.07
KALSHI_MAKER_SPORTS = 0.0175
POLY_US_TAKER_API = 0.0695
POLY_US_TAKER_APP = 0.11


def _ceil_cent(x: float) -> float:
    return math.ceil(round(x * 100, 9)) / 100.0


def kalshi_fee(price: float, contracts: int, maker: bool = False, maker_fees: bool = True) -> float:
    """Total dollars of fee for one order of `contracts` at `price` (0-1)."""
    rate = (KALSHI_MAKER_SPORTS if maker_fees else 0.0) if maker else KALSHI_TAKER
    if rate == 0 or contracts <= 0:
        return 0.0
    return _ceil_cent(rate * contracts * price * (1 - price))


def poly_us_fee(price: float, contracts: int, maker: bool = False, app: bool = False) -> float:
    if maker or contracts <= 0:
        return 0.0
    coef = POLY_US_TAKER_APP if app else POLY_US_TAKER_API
    return _ceil_cent(coef * contracts * price * (1 - price))


def fee_per_contract(price: float, venue: str = "kalshi", maker: bool = False, contracts: int = 1,
                     maker_fees: bool = True) -> float:
    """Fee per contract for an order of the given size (rounding included)."""
    if venue == "kalshi":
        return kalshi_fee(price, contracts, maker, maker_fees) / contracts
    return poly_us_fee(price, contracts, maker) / contracts


def max_contracts(bankroll: float, price: float, risk_frac: float = 0.02, venue: str = "kalshi",
                  maker: bool = False, maker_fees: bool = True) -> int:
    """Largest order whose worst-case loss (cost + fee) fits risk_frac * bankroll."""
    budget = bankroll * risk_frac
    n = int(budget // max(price, 0.01))
    while n > 0:
        fee = kalshi_fee(price, n, maker, maker_fees) if venue == "kalshi" else poly_us_fee(price, n, maker)
        if n * price + fee <= budget + 1e-9:
            return n
        n -= 1
    return 0


# ---- per-series / per-market fees used by the arb scanner -----------------
def kalshi_series_fee(price: float, contracts: int, fee_type: str = "quadratic", multiplier: float = 1.0,
                      maker: bool = False) -> float:
    """Kalshi fee for one order using the series' own fee_type and fee_multiplier
    (GET /series). Makers pay only on 'quadratic_with_maker_fees' series."""
    if maker and fee_type != "quadratic_with_maker_fees":
        return 0.0
    rate = (KALSHI_MAKER_SPORTS if maker else KALSHI_TAKER) * (multiplier if multiplier is not None else 1.0)
    if rate <= 0 or contracts <= 0:
        return 0.0
    return _ceil_cent(rate * contracts * price * (1 - price))


def poly_intl_fee(price: float, contracts: float, rate: float | None, exponent: float = 1.0) -> float:
    """Polymarket international taker fee from the market's feeSchedule
    (fee = C * rate * (p(1-p))^exponent; makers pay 0). Rounded up to 0.0001 USDC."""
    if not rate or contracts <= 0:
        return 0.0
    return math.ceil(contracts * rate * (price * (1 - price)) ** exponent * 1e4 - 1e-9) / 1e4
