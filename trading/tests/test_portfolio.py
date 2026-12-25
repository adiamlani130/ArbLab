"""Accounting: positions net on both venues, cash follows the netted position."""
import unittest
from decimal import Decimal as D

from arbtrade.core.types import Fill, Outcome, Side
from arbtrade.oms.portfolio import Account

from .helpers import K, inst

M = "kalshi:KXNBAGAME-X-NYK"


def fill(outcome, side, price, qty, fee="0"):
    return Fill("c", inst(f"{M}:{outcome}"), side, D(price), D(qty), D(fee), trade_id=f"{outcome}{side}{price}{qty}")


class AccountTest(unittest.TestCase):
    def test_buy_then_sell_realizes_pnl(self):
        a = Account(K, D(10))
        a.apply(fill("yes", Side.BUY, "0.40", 2, "0.04"))
        self.assertEqual(a.cash, D("9.16"))            # 10 - 0.80 - 0.04
        self.assertEqual(a.exposure(), D("0.80"))
        a.apply(fill("yes", Side.SELL, "0.50", 2, "0.04"))
        self.assertEqual(a.cash, D("10.12"))
        self.assertEqual(a.realized, D("0.12"))        # +0.20 gross, -0.08 fees
        self.assertEqual(a.open_positions(), [])

    def test_buying_no_against_a_yes_position_nets(self):
        # Holding 2 YES at 40, buying 1 NO at 55 closes one YES (pays out $1 together): realized 1 - .40 - .55
        a = Account(K, D(10))
        a.apply(fill("yes", Side.BUY, "0.40", 2))
        a.apply(fill("no", Side.BUY, "0.55", 1))
        pos = a.position(inst(f"{M}:yes").key)
        self.assertEqual(pos.net_yes, D(1))
        self.assertEqual(a.realized, D("0.05"))
        self.assertEqual(a.cash, D("10.05") - D("0.40"))   # one YES still held at cost 0.40

    def test_position_flips_from_yes_to_no(self):
        a = Account(K, D(10))
        a.apply(fill("yes", Side.BUY, "0.40", 1))
        a.apply(fill("no", Side.BUY, "0.55", 3))
        pos = a.position(inst(f"{M}:yes").key)
        self.assertEqual(pos.net_yes, D(-2))
        self.assertEqual(pos.held, Outcome.NO)
        self.assertEqual(pos.cost, D("1.10"))

    def test_settlement_pays_one_dollar_per_winning_contract(self):
        a = Account(K, D(10))
        a.apply(fill("no", Side.BUY, "0.30", 2))
        pnl = a.settle(inst(f"{M}:yes").key, yes_wins=False)
        self.assertEqual(pnl, D("1.40"))
        self.assertEqual(a.cash, D("11.40"))

    def test_round_trip_through_json(self):
        a = Account(K, D(10))
        a.apply(fill("yes", Side.BUY, "0.40", 2, "0.04"))
        b = Account.from_dict(a.to_dict())
        self.assertEqual((b.cash, b.exposure(), b.fees), (a.cash, a.exposure(), a.fees))


if __name__ == "__main__":
    unittest.main()
