"""Polymarket US execution gateway (the CFTC-regulated exchange at polymarket.us).

Auth: Ed25519. The API secret is a base64 Ed25519 key (32-byte seed, or 64 bytes whose
first half is the seed). Each private request carries

    X-PM-Access-Key   key id
    X-PM-Timestamp    unix ms
    X-PM-Signature    base64(Ed25519(f"{timestamp}{METHOD}{path}"))   path without query

Market structure: every market is one YES/NO book, and *the first team in the slug is
YES*: in ``aec-cbb-usc-iowa-2026-01-28``, YES = USC and NO = Iowa. ``price.value`` is
always the YES price, so buying Iowa (NO) at 83¢ is ``ORDER_INTENT_BUY_SHORT`` at 0.17.
Both venues net YES against NO, so buying NO while holding YES sells the YES first.

Order placement sends an ``Idempotency-Key`` (our client order id). If a send times out,
re-sending the same request with the same key is safe: the exchange returns the original
result instead of placing a second order. That is how reconciliation finds an order whose
acknowledgement was lost.

The API has no withdraw or transfer endpoint, and this module calls none.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from decimal import Decimal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..config import PolymarketUSCredentials
from ..core.money import ONE, D
from ..core.types import (Fill, Instrument, Liquidity, MarketKey, OrderRequest, OrderState, OrderStatus,
                          Outcome, Side, TimeInForce, Venue)
from .base import Balance, ExecutionVenue, OrderAck, VenueError, VenuePosition
from .http import JsonClient

TIF = {TimeInForce.GTC: "TIME_IN_FORCE_GOOD_TILL_CANCEL", TimeInForce.IOC: "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
       TimeInForce.FOK: "TIME_IN_FORCE_FILL_OR_KILL"}
INTENT = {(Outcome.YES, Side.BUY): "ORDER_INTENT_BUY_LONG", (Outcome.YES, Side.SELL): "ORDER_INTENT_SELL_LONG",
          (Outcome.NO, Side.BUY): "ORDER_INTENT_BUY_SHORT", (Outcome.NO, Side.SELL): "ORDER_INTENT_SELL_SHORT"}
STATE = {
    "ORDER_STATE_NEW": OrderStatus.OPEN, "ORDER_STATE_PENDING_NEW": OrderStatus.PENDING_NEW,
    "ORDER_STATE_PARTIALLY_FILLED": OrderStatus.PARTIALLY_FILLED, "ORDER_STATE_FILLED": OrderStatus.FILLED,
    "ORDER_STATE_CANCELED": OrderStatus.CANCELED, "ORDER_STATE_REJECTED": OrderStatus.REJECTED,
    "ORDER_STATE_EXPIRED": OrderStatus.CANCELED, "ORDER_STATE_REPLACED": OrderStatus.CANCELED,
    "ORDER_STATE_PENDING_CANCEL": OrderStatus.OPEN, "ORDER_STATE_PENDING_REPLACE": OrderStatus.OPEN,
    "ORDER_STATE_PENDING_RISK": OrderStatus.PENDING_NEW,
}
FILL_TYPES = ("EXECUTION_TYPE_PARTIAL_FILL", "EXECUTION_TYPE_FILL")


class PolymarketUSSigner:
    def __init__(self, creds: PolymarketUSCredentials):
        raw = base64.b64decode(creds.secret_key)
        if len(raw) not in (32, 64):
            raise ValueError("Polymarket US secret must be a base64 Ed25519 key (32 or 64 bytes)")
        self.key_id = creds.key_id
        self._key = Ed25519PrivateKey.from_private_bytes(raw[:32])

    def sign(self, method: str, path: str, ts_ms: int | None = None) -> dict[str, str]:
        ts = str(ts_ms if ts_ms is not None else int(time.time() * 1000))
        sig = self._key.sign(f"{ts}{method.upper()}{path.split('?', 1)[0]}".encode())
        return {"X-PM-Access-Key": self.key_id, "X-PM-Timestamp": ts,
                "X-PM-Signature": base64.b64encode(sig).decode()}


def yes_price(inst: Instrument, price: Decimal) -> Decimal:
    return price if inst.outcome is Outcome.YES else ONE - price


def fmt_price(p: Decimal) -> str:
    return format(p.quantize(Decimal("0.0001")).normalize(), "f")


def fmt_qty(q: Decimal) -> int | float:
    return int(q) if q == q.to_integral_value() else float(q)


def execution_to_fill(ex: dict, order: OrderState | None, slug: str = "") -> Fill | None:
    if ex.get("type") not in FILL_TYPES:
        return None
    qty = D(ex.get("lastShares"), "0")
    if qty <= 0:
        return None
    px_yes = D(ex.get("lastPx"), "0")
    o = ex.get("order") or {}
    if order is not None:
        inst, side = order.request.instrument, order.request.side
    else:
        intent = o.get("intent", "ORDER_INTENT_BUY_LONG")
        outcome = Outcome.NO if intent.endswith("SHORT") else Outcome.YES
        side = Side.BUY if "_BUY_" in intent else Side.SELL
        inst = Instrument(Venue.POLYMARKET_US, o.get("marketSlug") or slug, outcome)
    price = px_yes if inst.outcome is Outcome.YES else ONE - px_yes
    return Fill(client_id=order.request.client_id if order else "", instrument=inst, side=side, price=price,
                quantity=qty, fee=D(ex.get("commissionNotionalCollected"), "0"),
                liquidity=Liquidity.TAKER if ex.get("aggressor", True) else Liquidity.MAKER,
                venue_order_id=o.get("id", ""), trade_id=ex.get("tradeId") or ex.get("id", ""), ts=time.time())


class PolymarketUSVenue(ExecutionVenue):
    venue = Venue.POLYMARKET_US

    def __init__(self, api_url: str, ws_url: str, creds: PolymarketUSCredentials | None, *, rate: float = 15.0):
        super().__init__()
        self.signer = PolymarketUSSigner(creds) if creds else None
        self.can_trade = self.signer is not None
        self.ws_url = ws_url.rstrip("/")
        self.api = JsonClient(api_url, name="Polymarket US", read_rate=rate, write_rate=rate,
                              sign=self.signer.sign if self.signer else None)
        self._orders: dict[str, OrderState] = {}
        self._bodies: dict[str, dict] = {}          # client id -> body, for idempotent re-send
        self._stream: asyncio.Task | None = None
        self.connected = False

    async def start(self) -> None:
        if self.can_trade and self._stream is None:
            self._stream = asyncio.create_task(self._order_stream(), name="polymarket-us-orders")

    async def close(self) -> None:
        if self._stream:
            self._stream.cancel()
        await self.api.close()

    def _need_keys(self) -> None:
        if not self.can_trade:
            raise VenueError("Polymarket US keys are not set up (see `arb doctor`)")

    # ------------------------------------------------------------------ orders
    def _body(self, req: OrderRequest) -> dict:
        inst = req.instrument
        body = {
            "marketSlug": inst.market,
            "intent": INTENT[(inst.outcome, req.side)],
            "type": "ORDER_TYPE_LIMIT",
            "price": {"value": fmt_price(yes_price(inst, req.price)), "currency": "USD"},
            "quantity": fmt_qty(req.quantity),
            "tif": TIF[req.tif],
            "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
            "participateDontInitiate": req.post_only,
        }
        if req.tif is not TimeInForce.GTC:
            body["synchronousExecution"] = True   # wait for the fills of a marketable order
        return body

    async def _send(self, req: OrderRequest, body: dict) -> dict:
        return await self.api.request("POST", "/v1/orders", json=body, auth=True,
                                      headers={"Idempotency-Key": req.client_id})

    async def place(self, req: OrderRequest) -> OrderAck:
        self._need_keys()
        body = self._body(req)
        self._bodies[req.client_id] = body
        res = await self._send(req, body)
        return self._ack_from_create(req, res)

    def _ack_from_create(self, req: OrderRequest, res: dict) -> OrderAck:
        oid = res.get("id", "")
        state = OrderState(request=req, venue_order_id=oid)
        self._orders[oid] = state
        fills, status, reason = [], OrderStatus.OPEN, ""
        filled = Decimal(0)
        for ex in res.get("executions") or []:
            f = execution_to_fill(ex, state)
            if f:
                fills.append(f)
                filled += f.quantity
            o = ex.get("order") or {}
            if o.get("state") in STATE:
                status = STATE[o["state"]]
            if ex.get("type") == "EXECUTION_TYPE_REJECTED":
                status, reason = OrderStatus.REJECTED, ex.get("orderRejectReason") or ex.get("text", "")
        if filled >= req.quantity:
            status = OrderStatus.FILLED
        elif req.tif is not TimeInForce.GTC and status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED) \
                and res.get("executions"):
            status = OrderStatus.CANCELED       # IOC remainder
        return OrderAck(req.client_id, oid, status, filled, fills, reason, raw=res)

    async def cancel(self, order: OrderState) -> bool:
        self._need_keys()
        if not order.venue_order_id:
            return False
        await self.api.request("POST", f"/v1/order/{order.venue_order_id}/cancel",
                               json={"marketSlug": order.request.instrument.market}, auth=True)
        return True   # accepted for async cancel; the order stream confirms

    async def cancel_all(self) -> int:
        self._need_keys()
        res = await self.api.request("POST", "/v1/orders/open/cancel", json={}, auth=True)
        return len(res.get("canceledOrderIds") or [])

    async def order_status(self, order: OrderState) -> OrderAck:
        self._need_keys()
        req = order.request
        if not order.venue_order_id and req.client_id in self._bodies:
            # Same Idempotency-Key: returns the original placement's response, never a second order.
            res = await self._send(req, self._bodies[req.client_id])
            return self._ack_from_create(req, res)
        res = await self.api.request("GET", f"/v1/order/{order.venue_order_id}", auth=True)
        o = res.get("order", {})
        status = STATE.get(o.get("state", ""), OrderStatus.UNKNOWN)
        return OrderAck(req.client_id, order.venue_order_id, status, D(o.get("cumQuantity"), "0"), raw=o)

    # ------------------------------------------------------------------ account
    async def balance(self) -> Balance:
        self._need_keys()
        rows = (await self.api.request("GET", "/v1/account/balances", auth=True)).get("balances", [])
        usd = next((r for r in rows if r.get("currency", "USD") == "USD"), {})
        return Balance(D(usd.get("buyingPower", usd.get("currentBalance")), "0"))

    async def positions(self) -> list[VenuePosition]:
        self._need_keys()
        out, cursor = [], None
        while True:
            params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
            res = await self.api.request("GET", "/v1/portfolio/positions", params=params, auth=True)
            for slug, p in (res.get("positions") or {}).items():
                if p.get("expired"):
                    continue
                n = D(p.get("netPositionDecimal") or p.get("netPosition"), "0")
                if n != 0:
                    out.append(VenuePosition(MarketKey(Venue.POLYMARKET_US, slug), n, abs(D(p.get("cost"), "0"))))
            cursor = res.get("nextCursor")
            if not cursor or res.get("eof"):
                return out

    # ------------------------------------------------------------------ order stream
    async def _order_stream(self) -> None:
        """Private websocket: executions for our orders, pushed to the OMS as fills."""
        import websockets

        path = "/v1/ws/private"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self.ws_url + path, additional_headers=self.signer.sign("GET", path),
                                              ping_interval=10, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"subscribe": {"requestId": "orders",
                                                            "subscriptionType": "SUBSCRIPTION_TYPE_ORDER"}}))
                    self.connected, backoff = True, 1.0
                    async for msg in ws:
                        data = json.loads(msg)
                        upd = data.get("orderSubscriptionUpdate") or data.get("orderUpdate") or {}
                        ex = upd.get("execution")
                        if ex:
                            oid = (ex.get("order") or {}).get("id", "")
                            fill = execution_to_fill(ex, self._orders.get(oid))
                            if fill:
                                await self._emit_fill(fill)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - reconnect on anything
                self.connected = False
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2)
