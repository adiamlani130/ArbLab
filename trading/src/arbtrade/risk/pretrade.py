"""Pre-trade risk checks.

Every order passes through :func:`check` immediately before it is sent, in paper and live
alike. The function is pure (no network, no clock, no globals), so each rule is
unit-tested in isolation and there is no code path that skips it.

The rules, in the order they run:

==================  ==========================================================================
kill_switch         Nothing that adds risk goes out while the kill switch is on.
shape               Price inside [min, max], positive size, a named strategy, a known venue.
allowed_markets     Live mode: the market must match your allow-list.
covered_sell        Sells only close contracts you hold. To bet against, buy the other side.
fresh_book          No trading on a book that is missing, older than ``max_book_age``, or crossed.
price_band          Fat-finger guard: the limit must be within ``max_price_deviation`` of the touch.
max_risk            THE 2% RULE. Worst-case loss of this order, plus what is already at risk in
                    the same market, must fit in 2% of the venue's bankroll.
cash                You must have the cash for the worst case.
daily_loss          New entries stop once the day's loss on that venue reaches its limit.
open_risk           Optional cap on everything at risk on a venue at once.
rate_limit          At most N new orders per minute per venue (runaway-loop guard).
==================  ==========================================================================

Hedges and unwinds are judged differently, on purpose. A hedge completes a position the
system already approved as a whole (see ``execution``), so daily-loss, open-risk and rate
limits don't apply to it: refusing a hedge would leave a naked leg, which is riskier than
completing it. Unwinds only sell contracts we hold, so they reduce risk and pass the kill
switch when ``kill_allows_flatten`` is on.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from ..config import HARD_MAX_RISK_PCT, RiskConfig
from ..core.money import CENT, ZERO
from ..core.types import OrderRequest, Purpose, Side, TimeInForce
from ..fees import FeeModel
from ..marketdata.book import OrderBook


@dataclass(frozen=True)
class RiskContext:
    """Everything the checks need to know about the account, captured at one instant."""
    bankroll: Decimal                    # venue equity (cash + positions at cost)
    cash: Decimal                        # available to spend
    market_exposure: Decimal = ZERO      # cost of the current position in this market
    resting_buy_risk: Decimal = ZERO     # worst-case loss of our resting buys in this market
    venue_open_risk: Decimal = ZERO      # all positions + resting buys on this venue
    held: Decimal = ZERO                 # contracts held of this order's instrument
    pending_sells: Decimal = ZERO        # of those, already offered in resting sells
    day_pnl: Decimal = ZERO              # equity now minus equity at the start of the local day
    orders_last_minute: int = 0
    book: OrderBook | None = None
    now: float = 0.0
    kill_switch_on: bool = False
    live: bool = False


@dataclass
class Verdict:
    approved: bool = True
    max_loss: Decimal = ZERO
    fee: Decimal = ZERO
    cap: Decimal = ZERO
    checks: list[tuple[str, bool, str]] = field(default_factory=list)

    def ok(self, name: str, detail: str = "") -> None:
        self.checks.append((name, True, detail))

    def fail(self, name: str, detail: str) -> None:
        self.checks.append((name, False, detail))
        self.approved = False

    @property
    def reasons(self) -> list[str]:
        return [f"{name}: {detail}" for name, ok, detail in self.checks if not ok]

    def to_dict(self) -> dict:
        return {"approved": self.approved, "max_loss": str(self.max_loss), "fee": str(self.fee),
                "cap": str(self.cap), "checks": [{"check": n, "ok": o, "detail": d} for n, o, d in self.checks]}


def risk_cap(bankroll: Decimal, cfg: RiskConfig) -> Decimal:
    pct = min(cfg.max_risk_pct, HARD_MAX_RISK_PCT)
    return (bankroll * pct / 100).quantize(CENT, rounding=ROUND_FLOOR)


def order_max_loss(req: OrderRequest, fees: FeeModel) -> tuple[Decimal, Decimal]:
    """(worst-case loss including fee, fee) of one order. A covered sell can only lose its fee."""
    inst = req.instrument
    fee = fees.worst_case(inst.venue, req.price, req.quantity, inst.market)
    if req.side is Side.BUY:
        return req.price * req.quantity + fee, fee
    return fee, fee


def largest_size(room: Decimal, price: Decimal, req: OrderRequest, fees: FeeModel) -> Decimal:
    """Most whole contracts whose worst case fits in ``room`` dollars."""
    if price <= 0 or room <= 0:
        return ZERO
    n = (room / price).to_integral_value(rounding=ROUND_FLOOR)
    while n > 0 and n * price + fees.worst_case(req.instrument.venue, price, n, req.instrument.market) > room:
        n -= 1
    return max(n, ZERO)


def market_allowed(patterns: list[str], market: str) -> bool:
    return any(fnmatch.fnmatchcase(market.upper(), p.upper()) for p in patterns)


def check(req: OrderRequest, ctx: RiskContext, cfg: RiskConfig, fees: FeeModel, *,
          enabled_venues: list | None = None) -> Verdict:
    v = Verdict()
    inst = req.instrument
    reducing = req.purpose.reduces_risk and req.side is Side.SELL
    opening = req.purpose is Purpose.OPEN

    # kill switch ------------------------------------------------------------
    if ctx.kill_switch_on and not (reducing and cfg.kill_allows_flatten):
        v.fail("kill_switch", "kill switch is ON; only closing sells are allowed")
    else:
        v.ok("kill_switch", "on, closing sell allowed" if ctx.kill_switch_on else "off")

    # shape ------------------------------------------------------------------
    if enabled_venues is not None and inst.venue not in enabled_venues:
        v.fail("shape", f"venue {inst.venue.value} is not enabled")
    if not (cfg.min_price <= req.price <= cfg.max_price):
        v.fail("shape", f"price {req.price} outside [{cfg.min_price}, {cfg.max_price}]")
    if req.quantity <= 0:
        v.fail("shape", "quantity must be positive")
    if not req.strategy.strip():
        v.fail("shape", "every order must name the strategy it follows")
    if req.post_only and req.tif is not TimeInForce.GTC:
        v.fail("shape", "post_only orders must rest (GTC)")
    if not v.approved:
        return v
    v.ok("shape")

    # allowed markets ----------------------------------------------------------
    patterns = cfg.allowed_markets.get(inst.venue, [])
    if ctx.live and not patterns:
        v.fail("allowed_markets", f"no allow-list set for {inst.venue.value}; live trading is blocked")
    elif patterns and not market_allowed(patterns, inst.market):
        v.fail("allowed_markets", f"{inst.market} is not on the allow-list")
    else:
        v.ok("allowed_markets", "on the list" if patterns else "no list (paper)")

    # covered sells ------------------------------------------------------------
    if req.side is Side.SELL:
        free = ctx.held - ctx.pending_sells
        if req.quantity > free:
            v.fail("covered_sell", f"selling {req.quantity} but only {free} free contracts held "
                                   "(to bet against, buy the other outcome)")
        else:
            v.ok("covered_sell", f"{req.quantity} of {free} held")

    # fresh, sane book -----------------------------------------------------------
    book = ctx.book
    if book is None or book.is_empty:
        v.fail("fresh_book", "no order book for this market")
    elif book.age(ctx.now) > cfg.max_book_age_s and not reducing:
        v.fail("fresh_book", f"book is {book.age(ctx.now):.1f}s old (max {cfg.max_book_age_s:.1f}s)")
    elif book.is_crossed:
        v.fail("fresh_book", "book is crossed; market data is suspect")
    else:
        v.ok("fresh_book", f"{book.age(ctx.now) * 1000:.0f} ms old")

    # fat-finger band ------------------------------------------------------------
    if book is not None and not book.is_empty:
        dev = cfg.max_price_deviation
        if req.side is Side.BUY:
            ask = book.best_ask(inst.outcome)
            if ask is None:
                if req.tif is not TimeInForce.GTC:
                    v.fail("price_band", "no offers to buy from")
                else:
                    v.ok("price_band", "resting bid, no offers")
            elif req.price > ask.price + dev:
                v.fail("price_band", f"buy limit {req.price} is more than {dev} above the best offer {ask.price}")
            else:
                v.ok("price_band", f"best offer {ask.price}")
        else:
            bid = book.best_bid(inst.outcome)
            if bid is None:
                if req.tif is not TimeInForce.GTC and not reducing:
                    v.fail("price_band", "no bids to sell into")
                else:
                    v.ok("price_band", "no bids")
            elif req.price < bid.price - dev and not reducing:
                v.fail("price_band", f"sell limit {req.price} is more than {dev} below the best bid {bid.price}")
            else:
                v.ok("price_band", f"best bid {bid.price}")

    # the 2% rule ------------------------------------------------------------------
    loss, fee = order_max_loss(req, fees)
    v.max_loss, v.fee = loss, fee
    cap = risk_cap(ctx.bankroll, cfg)
    v.cap = cap
    if req.side is Side.BUY:
        total = loss + ctx.market_exposure + ctx.resting_buy_risk
        if total > cap:
            room = cap - ctx.market_exposure - ctx.resting_buy_risk
            n = largest_size(room, req.price, req, fees)
            v.fail("max_risk", f"worst case {loss} + already in this market "
                               f"{ctx.market_exposure + ctx.resting_buy_risk} = {total} exceeds the "
                               f"{cfg.max_risk_pct}% cap of {cap} (bankroll {ctx.bankroll}); largest size now: {n}")
        else:
            v.ok("max_risk", f"{total} <= {cap}")
        if loss > ctx.cash:
            v.fail("cash", f"needs {loss}, have {ctx.cash}")
        else:
            v.ok("cash")

    # limits that only apply to new entries --------------------------------------------
    if opening and req.side is Side.BUY:
        limit = cfg.daily_loss_limit_usd.get(inst.venue)
        if limit is not None:
            lost = -ctx.day_pnl
            if lost >= limit:
                v.fail("daily_loss", f"down {lost} today on {inst.venue.value}; limit {limit}")
            elif lost + loss > limit:
                v.fail("daily_loss", f"down {lost} today; this order could lose {loss} more (limit {limit})")
            else:
                v.ok("daily_loss", f"down {max(lost, ZERO)} of {limit}")
        if cfg.max_open_risk_pct is not None:
            lim = (ctx.bankroll * cfg.max_open_risk_pct / 100).quantize(CENT, rounding=ROUND_FLOOR)
            if ctx.venue_open_risk + loss > lim:
                v.fail("open_risk", f"open risk would be {ctx.venue_open_risk + loss}, over {lim}")
            else:
                v.ok("open_risk", f"{ctx.venue_open_risk + loss} <= {lim}")
    if not reducing and req.purpose is not Purpose.HEDGE:
        if ctx.orders_last_minute >= cfg.max_orders_per_minute:
            v.fail("rate_limit", f"{ctx.orders_last_minute} orders in the last minute "
                                 f"(max {cfg.max_orders_per_minute})")
    return v
