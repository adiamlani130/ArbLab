"""The pre-trade checks every order passes, in every mode."""
import unittest
from decimal import Decimal as D

from arbtrade.config import RiskConfig
from arbtrade.core.types import MarketKey, OrderRequest, Purpose, Side, TimeInForce, Venue
from arbtrade.fees import FeeModel
from arbtrade.marketdata.book import OrderBook
from arbtrade.risk.pretrade import RiskContext, check, largest_size, risk_cap

from .helpers import inst

FEES = FeeModel()


def book(now=1000.0):
    b = OrderBook(MarketKey(Venue.KALSHI, "KXNBAGAME-X-NYK"))
    b.replace([(D("0.40"), D(100))], [(D("0.55"), D(100))], ts=now)   # YES 40 / 45
    return b


def req(side=Side.BUY, price="0.45", qty=1, purpose=Purpose.OPEN, outcome="yes", **kw):
    return OrderRequest(inst(f"kalshi:KXNBAGAME-X-NYK:{outcome}"), side, D(price), D(qty), strategy="t",
                        purpose=purpose, **kw)


def ctx(**kw):
    base = dict(bankroll=D(70), cash=D(70), book=book(), now=1000.5)
    base.update(kw)
    return RiskContext(**base)


def failed(v):
    return {name for name, ok, _ in v.checks if not ok}


class TwoPercentRule(unittest.TestCase):
    def test_cap_is_two_percent_of_bankroll(self):
        self.assertEqual(risk_cap(D(70), RiskConfig()), D("1.40"))

    def test_config_cannot_loosen_the_ceiling(self):
        self.assertEqual(risk_cap(D(100), RiskConfig(max_risk_pct=D(10))), D("2.00"))

    def test_three_contracts_at_45_fit_four_do_not(self):
        # 3 x 0.45 = 1.35 + fee 0.06 = 1.41 > 1.40 -> no; 2 x 0.45 + 0.04 = 0.94 -> yes
        self.assertTrue(check(req(qty=2), ctx(), RiskConfig(), FEES).approved)
        v = check(req(qty=3), ctx(), RiskConfig(), FEES)
        self.assertIn("max_risk", failed(v))
        self.assertIn("largest size now: 2", " ".join(v.reasons))

    def test_existing_exposure_and_resting_bids_count(self):
        v = check(req(qty=1), ctx(market_exposure=D("0.90"), resting_buy_risk=D("0.20")), RiskConfig(), FEES)
        self.assertIn("max_risk", failed(v))

    def test_largest_size_includes_fees(self):
        self.assertEqual(largest_size(D("1.40"), D("0.45"), req(), FEES), D(2))

    def test_cash(self):
        self.assertIn("cash", failed(check(req(qty=1), ctx(cash=D("0.30")), RiskConfig(), FEES)))


class OtherChecks(unittest.TestCase):
    def test_kill_switch_blocks_buys_but_allows_closing(self):
        on = ctx(kill_switch_on=True, held=D(2))
        self.assertIn("kill_switch", failed(check(req(), on, RiskConfig(), FEES)))
        sell = req(side=Side.SELL, price="0.40", qty=2, purpose=Purpose.EXIT)
        self.assertTrue(check(sell, on, RiskConfig(), FEES).approved)
        self.assertIn("kill_switch", failed(check(sell, on, RiskConfig(kill_allows_flatten=False), FEES)))

    def test_stale_or_crossed_book(self):
        self.assertIn("fresh_book", failed(check(req(), ctx(now=1003.0), RiskConfig(), FEES)))
        crossed = book()
        crossed.replace([(D("0.50"), D(1))], [(D("0.55"), D(1))], ts=1000.0)
        self.assertIn("fresh_book", failed(check(req(), ctx(book=crossed), RiskConfig(), FEES)))
        self.assertIn("fresh_book", failed(check(req(), ctx(book=None), RiskConfig(), FEES)))

    def test_price_band_stops_fat_fingers(self):
        self.assertIn("price_band", failed(check(req(price="0.49"), ctx(), RiskConfig(), FEES)))
        self.assertTrue(check(req(price="0.48"), ctx(), RiskConfig(), FEES).approved)

    def test_naked_sells_are_refused(self):
        v = check(req(side=Side.SELL, price="0.40", qty=1, purpose=Purpose.EXIT), ctx(held=D(0)), RiskConfig(), FEES)
        self.assertIn("covered_sell", failed(v))

    def test_daily_loss_limit_blocks_new_entries_only(self):
        cfg = RiskConfig(daily_loss_limit_usd={Venue.KALSHI: D(5)})
        self.assertIn("daily_loss", failed(check(req(), ctx(day_pnl=D(-5)), cfg, FEES)))
        self.assertIn("daily_loss", failed(check(req(qty=2), ctx(day_pnl=D("-4.50")), cfg, FEES)))
        hedge = req(purpose=Purpose.HEDGE)
        self.assertTrue(check(hedge, ctx(day_pnl=D(-5)), cfg, FEES).approved)   # finishing a set is allowed

    def test_live_requires_an_allow_list(self):
        self.assertIn("allowed_markets", failed(check(req(), ctx(live=True), RiskConfig(), FEES)))
        cfg = RiskConfig(allowed_markets={Venue.KALSHI: ["kxnbagame-*"]})
        self.assertTrue(check(req(), ctx(live=True), cfg, FEES).approved)
        cfg = RiskConfig(allowed_markets={Venue.KALSHI: ["KXNFL*"]})
        self.assertIn("allowed_markets", failed(check(req(), ctx(live=True), cfg, FEES)))

    def test_order_rate_limit(self):
        self.assertIn("rate_limit", failed(check(req(), ctx(orders_last_minute=30), RiskConfig(), FEES)))

    def test_every_order_names_its_strategy(self):
        r = OrderRequest(inst("kalshi:KXNBAGAME-X-NYK:yes"), Side.BUY, D("0.45"), D(1))
        self.assertIn("shape", failed(check(r, ctx(), RiskConfig(), FEES)))

    def test_post_only_must_rest(self):
        r = req(post_only=True, tif=TimeInForce.IOC)
        self.assertIn("shape", failed(check(r, ctx(), RiskConfig(), FEES)))


if __name__ == "__main__":
    unittest.main()
