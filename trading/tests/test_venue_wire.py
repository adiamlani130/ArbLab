"""What actually goes over the wire to each exchange, checked against their documented formats."""
import asyncio
import unittest
from decimal import Decimal as D

from arbtrade.core.types import OrderRequest, OrderStatus, Purpose, Side, TimeInForce
from arbtrade.venues.kalshi import KalshiVenue
from arbtrade.venues.polymarket_us import PolymarketUSVenue

from .helpers import inst


class FakeApi:
    def __init__(self, answers):
        self.answers = answers           # (method, path prefix) -> response
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw))
        for (m, prefix), res in self.answers.items():
            if m == method and path.startswith(prefix):
                return res
        return {}

    async def close(self):
        pass


def kalshi(answers):
    v = KalshiVenue("https://api.elections.kalshi.com/trade-api/v2", "wss://x", None)
    v.can_trade, v.api = True, FakeApi(answers)
    return v


def poly(answers):
    v = PolymarketUSVenue("https://api.polymarket.us", "wss://x", None)
    v.can_trade, v.api = True, FakeApi(answers)
    return v


class KalshiWire(unittest.TestCase):
    def test_buy_no_is_a_yes_ask_and_fills_come_back_in_no_terms(self):
        v = kalshi({
            ("POST", "/portfolio/events/orders"): {"order_id": "o1", "fill_count": "2.00", "remaining_count": "0.00"},
            ("GET", "/portfolio/fills"): {"fills": [{"trade_id": "t1", "order_id": "o1", "ticker": "KX-A",
                                                     "count_fp": "2.00", "yes_price_dollars": "0.6100",
                                                     "no_price_dollars": "0.3900", "is_taker": True,
                                                     "fee_cost": "0.0400"}]},
        })
        req = OrderRequest(inst("kalshi:KX-A:no"), Side.BUY, D("0.39"), D(2), TimeInForce.IOC, strategy="t")
        ack = asyncio.run(v.place(req))
        method, path, kw = v.api.calls[0]
        body = kw["json"]
        self.assertEqual((method, path), ("POST", "/portfolio/events/orders"))
        self.assertEqual(body["side"], "ask")
        self.assertEqual(body["price"], "0.6100")
        self.assertEqual(body["count"], "2.00")
        self.assertEqual(body["time_in_force"], "immediate_or_cancel")
        self.assertEqual(body["client_order_id"], req.client_id)
        self.assertNotIn("reduce_only", body)
        self.assertEqual(ack.status, OrderStatus.FILLED)
        self.assertEqual(ack.fills[0].price, D("0.39"))
        self.assertEqual(ack.fills[0].fee, D("0.04"))

    def test_unwind_orders_are_reduce_only(self):
        v = kalshi({("POST", "/portfolio/events/orders"): {"order_id": "o2", "fill_count": "0", "remaining_count": "0"}})
        req = OrderRequest(inst("kalshi:KX-A:yes"), Side.SELL, D("0.40"), D(1), TimeInForce.IOC, strategy="t",
                           purpose=Purpose.UNWIND)
        ack = asyncio.run(v.place(req))
        self.assertTrue(v.api.calls[0][2]["json"]["reduce_only"])
        self.assertEqual(ack.status, OrderStatus.CANCELED)

    def test_resting_order_is_open(self):
        v = kalshi({("POST", "/portfolio/events/orders"): {"order_id": "o3", "fill_count": "0", "remaining_count": "3"}})
        req = OrderRequest(inst("kalshi:KX-A:yes"), Side.BUY, D("0.40"), D(3), TimeInForce.GTC, strategy="t",
                           post_only=True)
        ack = asyncio.run(v.place(req))
        self.assertTrue(v.api.calls[0][2]["json"]["post_only"])
        self.assertEqual(ack.status, OrderStatus.OPEN)


class PolymarketUSWire(unittest.TestCase):
    def test_buy_no_is_buy_short_priced_in_yes_terms_with_an_idempotency_key(self):
        v = poly({("POST", "/v1/orders"): {"id": "p1", "executions": [{
            "type": "EXECUTION_TYPE_FILL", "lastShares": "3", "lastPx": {"value": "0.58", "currency": "USD"},
            "tradeId": "x1", "aggressor": True, "commissionNotionalCollected": {"value": "0.05", "currency": "USD"},
            "order": {"id": "p1", "state": "ORDER_STATE_FILLED"}}]}})
        req = OrderRequest(inst("polymarket_us:aec-nba-sas-nyk-2026-12-25:no"), Side.BUY, D("0.42"), D(3),
                           TimeInForce.IOC, strategy="t")
        ack = asyncio.run(v.place(req))
        method, path, kw = v.api.calls[0]
        body = kw["json"]
        self.assertEqual(body["intent"], "ORDER_INTENT_BUY_SHORT")
        self.assertEqual(body["price"], {"value": "0.58", "currency": "USD"})
        self.assertEqual(body["quantity"], 3)
        self.assertEqual(body["tif"], "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL")
        self.assertTrue(body["synchronousExecution"])
        self.assertEqual(body["manualOrderIndicator"], "MANUAL_ORDER_INDICATOR_AUTOMATIC")
        self.assertEqual(kw["headers"], {"Idempotency-Key": req.client_id})
        self.assertEqual(ack.status, OrderStatus.FILLED)
        self.assertEqual(ack.fills[0].price, D("0.42"))
        self.assertEqual(ack.fills[0].fee, D("0.05"))

    def test_post_only_bid_sets_participate_dont_initiate(self):
        v = poly({("POST", "/v1/orders"): {"id": "p2", "executions": []}})
        req = OrderRequest(inst("polymarket_us:slug:yes"), Side.BUY, D("0.40"), D(1), TimeInForce.GTC,
                           strategy="t", post_only=True)
        ack = asyncio.run(v.place(req))
        body = v.api.calls[0][2]["json"]
        self.assertTrue(body["participateDontInitiate"])
        self.assertNotIn("synchronousExecution", body)
        self.assertEqual(ack.status, OrderStatus.OPEN)

    def test_lost_send_is_resolved_by_resending_the_same_idempotency_key(self):
        from arbtrade.core.types import OrderState
        v = poly({("POST", "/v1/orders"): {"id": "p3", "executions": []}})
        req = OrderRequest(inst("polymarket_us:slug:yes"), Side.BUY, D("0.40"), D(1), TimeInForce.GTC, strategy="t")
        asyncio.run(v.place(req))
        ack = asyncio.run(v.order_status(OrderState(request=req)))       # we never learned the id
        self.assertEqual(ack.venue_order_id, "p3")
        self.assertEqual(v.api.calls[1][2]["headers"], {"Idempotency-Key": req.client_id})


if __name__ == "__main__":
    unittest.main()
