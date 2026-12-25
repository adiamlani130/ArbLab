import unittest
from decimal import Decimal as D

from arbtrade.core.types import Liquidity, MarketKey, Outcome, Side, Venue
from arbtrade.fees import FeeModel
from arbtrade.marketdata.book import Level, OrderBook

Y, N = Outcome.YES, Outcome.NO


def book():
    b = OrderBook(MarketKey(Venue.KALSHI, "M"))
    # YES bids 40 (10), 39 (20); NO bids 55 (5), 54 (30)  ->  YES asks 45 (5), 46 (30)
    b.replace([(D("0.40"), D(10)), (D("0.39"), D(20))], [(D("0.55"), D(5)), (D("0.54"), D(30))], ts=100.0)
    return b


class OrderBookTest(unittest.TestCase):
    def test_asks_are_the_other_sides_bids(self):
        b = book()
        self.assertEqual(b.best_ask(Y), Level(D("0.45"), D(5)))
        self.assertEqual(b.best_ask(N), Level(D("0.60"), D(10)))
        self.assertEqual(b.best_bid(Y).price, D("0.40"))
        self.assertEqual(b.spread(Y), D("0.05"))

    def test_sweep_walks_levels_and_respects_limit(self):
        b = book()
        s = b.sweep(Y, Side.BUY, D(12))
        self.assertEqual(s.filled, D(12))
        self.assertEqual(s.notional, D("0.45") * 5 + D("0.46") * 7)
        self.assertEqual(s.worst_price, D("0.46"))
        limited = b.sweep(Y, Side.BUY, D(12), limit=D("0.45"))
        self.assertEqual(limited.filled, D(5))

    def test_sell_sweeps_bids(self):
        s = book().sweep(Y, Side.SELL, D(15))
        self.assertEqual(s.filled, D(15))
        self.assertEqual(s.worst_price, D("0.39"))

    def test_crossed_and_empty(self):
        b = book()
        self.assertFalse(b.is_crossed)
        b.replace([(D("0.50"), D(1))], [(D("0.55"), D(1))], ts=101.0)
        self.assertTrue(b.is_crossed)          # 50 + 55 > 100: someone's data is wrong
        b.clear(ts=102.0)
        self.assertTrue(b.is_empty)
        self.assertEqual(b.status, "closed")

    def test_delta_and_consume(self):
        b = book()
        b.apply_delta(Y, D("0.40"), D(-10), ts=101.0)
        self.assertEqual(b.best_bid(Y).price, D("0.39"))
        b.consume(Y, Side.BUY, [Level(D("0.45"), D(5))])
        self.assertEqual(b.best_ask(Y).price, D("0.46"))

    def test_age(self):
        self.assertAlmostEqual(book().age(101.5), 1.5)


class FeesTest(unittest.TestCase):
    def test_kalshi_quadratic_rounds_up_to_the_cent(self):
        f = FeeModel()
        # 0.07 * 1 * 0.5 * 0.5 = 0.0175 -> 2 cents
        self.assertEqual(f.fee(Venue.KALSHI, D("0.50"), D(1)), D("0.02"))
        # 0.07 * 100 * 0.5 * 0.5 = 1.75
        self.assertEqual(f.fee(Venue.KALSHI, D("0.50"), D(100)), D("1.75"))

    def test_makers_pay_only_on_series_that_charge_them(self):
        f = FeeModel()
        # Unknown series: assume the maker fee (conservative) until the exchange says otherwise.
        self.assertEqual(f.fee(Venue.KALSHI, D("0.50"), D(100), Liquidity.MAKER, "KXFOO-1"), D("0.44"))
        f.learn_kalshi_series("KXFOO", "quadratic")
        self.assertEqual(f.fee(Venue.KALSHI, D("0.50"), D(100), Liquidity.MAKER, "KXFOO-1"), D(0))
        f.learn_kalshi_series("KXNBAGAME", "quadratic_with_maker_fees")
        self.assertEqual(f.fee(Venue.KALSHI, D("0.50"), D(100), Liquidity.MAKER, "KXNBAGAME-26DEC25SASNYK-NYK"),
                         D("0.44"))     # 0.0175 * 25 = 0.4375 -> 0.44

    def test_fee_charged_per_price_level(self):
        f = FeeModel()
        lv = [Level(D("0.45"), D(1)), Level(D("0.46"), D(1))]
        self.assertEqual(f.fee_for_levels(Venue.KALSHI, lv), D("0.04"))   # each level rounds up on its own

    def test_worst_case_is_at_least_the_taker_fee(self):
        f = FeeModel()
        self.assertGreaterEqual(f.worst_case(Venue.KALSHI, D("0.30"), D(3)), f.fee(Venue.KALSHI, D("0.30"), D(3)))


if __name__ == "__main__":
    unittest.main()
