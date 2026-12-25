"""Kalshi execution gateway (Trade API v2, V2 order endpoints).

Auth: every private request is signed. The signed text is

    f"{timestamp_ms}{METHOD}{path}"      path from /trade-api/v2/..., without the query string

with RSA-PSS/SHA-256 (salt = digest length) for RSA keys, or Ed25519 for Ed25519 keys.
The websocket handshake signs ``GET /trade-api/ws/v2`` the same way.

Orders use ``POST /portfolio/events/orders``, which quotes everything on the YES book:
``bid`` buys YES, ``ask`` sells YES. Buying NO at 40¢ is therefore ``ask`` at 60¢. A
``201`` means accepted, not filled: the response's ``fill_count`` says what filled, and
``GET /portfolio/fills?order_id=`` gives the prices and fees.

Kalshi API keys can trade but cannot withdraw, and this module has no money-movement
calls at all.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from decimal import Decimal
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from ..config import KalshiCredentials
from ..core.money import ONE, D
from ..core.types import (Fill, Instrument, Liquidity, MarketKey, OrderRequest, OrderState, OrderStatus,
                          Outcome, Side, TimeInForce, Venue)
from .base import Balance, ExecutionVenue, OrderAck, VenueError, VenuePosition
from .http import JsonClient

TIF = {TimeInForce.GTC: "good_till_canceled", TimeInForce.IOC: "immediate_or_cancel",
       TimeInForce.FOK: "fill_or_kill"}
STATUS = {"resting": OrderStatus.OPEN, "executed": OrderStatus.FILLED, "canceled": OrderStatus.CANCELED,
          "pending": OrderStatus.PENDING_NEW}


class KalshiSigner:
    def __init__(self, creds: KalshiCredentials):
        self.key_id = creds.key_id
        self._key = serialization.load_pem_private_key(creds.private_key_pem, password=None)
        if not isinstance(self._key, (rsa.RSAPrivateKey, ed25519.Ed25519PrivateKey)):
            raise ValueError("Kalshi private key must be RSA or Ed25519")

    def sign(self, method: str, path: str, ts_ms: int | None = None) -> dict[str, str]:
        ts = str(ts_ms if ts_ms is not None else int(time.time() * 1000))
        msg = f"{ts}{method.upper()}{path.split('?', 1)[0]}".encode()
        if isinstance(self._key, rsa.RSAPrivateKey):
            sig = self._key.sign(msg, padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                                  salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
        else:
            sig = self._key.sign(msg)
        return {"KALSHI-ACCESS-KEY": self.key_id, "KALSHI-ACCESS-TIMESTAMP": ts,
                "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode()}


def to_kalshi_side(inst: Instrument, side: Side, price: Decimal) -> tuple[str, Decimal]:
    """Map (outcome, side, outcome price) onto Kalshi's YES book (side, YES price)."""
    buys_yes = (inst.outcome is Outcome.YES) == (side is Side.BUY)
    yes_price = price if inst.outcome is Outcome.YES else ONE - price
    return ("bid" if buys_yes else "ask"), yes_price


def parse_fill(raw: dict, order: OrderState | None) -> Fill:
    """A Kalshi fill (REST or websocket) in our terms.

    If we know the order, the fill is expressed in the order's outcome and side; otherwise
    in YES terms from ``book_side``. Accounting is identical either way (see portfolio).
    """
    market = raw.get("market_ticker") or raw.get("ticker") or ""
    yes_price = D(raw.get("yes_price_dollars"), "0")
    qty = D(raw.get("count_fp") or raw.get("count"), "0")
    fee = D(raw.get("fee_cost"), "0")
    liq = Liquidity.TAKER if raw.get("is_taker", True) else Liquidity.MAKER
    if order is not None:
        inst, side = order.request.instrument, order.request.side
        price = yes_price if inst.outcome is Outcome.YES else D(raw.get("no_price_dollars"), str(ONE - yes_price))
    else:
        book_side = raw.get("book_side") or ("bid" if (raw.get("side"), raw.get("action")) in
                                             (("yes", "buy"), ("no", "sell")) else "ask")
        inst = Instrument(Venue.KALSHI, market, Outcome.YES)
        side, price = (Side.BUY if book_side == "bid" else Side.SELL), yes_price
    ts = raw.get("ts_ms")
    try:
        when = ts / 1000 if ts else float(raw.get("ts"))
    except (TypeError, ValueError):
        when = time.time()
    return Fill(client_id=(order.request.client_id if order else raw.get("client_order_id", "")),
                instrument=inst, side=side, price=price, quantity=qty, fee=fee, liquidity=liq,
                venue_order_id=raw.get("order_id", ""), trade_id=raw.get("trade_id") or raw.get("fill_id", ""),
                ts=when)


class KalshiVenue(ExecutionVenue):
    venue = Venue.KALSHI

    def __init__(self, rest_url: str, ws_url: str, creds: KalshiCredentials | None, *,
                 read_rate: float = 8.0, write_rate: float = 8.0):
        super().__init__()
        self.signer = KalshiSigner(creds) if creds else None
        self.can_trade = self.signer is not None
        self.root = urlparse(rest_url).path.rstrip("/")          # "/trade-api/v2"
        self.ws_url = ws_url
        self.api = JsonClient(rest_url, name="Kalshi", read_rate=read_rate, write_rate=write_rate,
                              sign=(lambda m, p: self.signer.sign(m, self.root + p)) if self.signer else None)
        self._orders: dict[str, OrderState] = {}                   # venue order id -> state
        self._fill_task: asyncio.Task | None = None
        self.connected = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self.can_trade and self._fill_task is None:
            self._fill_task = asyncio.create_task(self._fill_stream(), name="kalshi-fills")

    async def close(self) -> None:
        if self._fill_task:
            self._fill_task.cancel()
        await self.api.close()

    def _need_keys(self) -> None:
        if not self.can_trade:
            raise VenueError("Kalshi keys are not set up (see `arb doctor`)")

    # ------------------------------------------------------------------ orders
    async def place(self, req: OrderRequest) -> OrderAck:
        self._need_keys()
        book_side, yes_price = to_kalshi_side(req.instrument, req.side, req.price)
        body = {
            "ticker": req.instrument.market,
            "client_order_id": req.client_id,
            "side": book_side,
            "count": f"{req.quantity:.2f}",
            "price": f"{yes_price:.4f}",
            "time_in_force": TIF[req.tif],
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": req.post_only,
        }
        if req.purpose.reduces_risk and req.tif is TimeInForce.IOC:
            body["reduce_only"] = True     # Kalshi accepts reduce_only only with IOC
        res = await self.api.request("POST", "/portfolio/events/orders", json=body, auth=True)
        oid = res.get("order_id", "")
        filled = D(res.get("fill_count"), "0")
        remaining = D(res.get("remaining_count"), str(req.quantity - filled))
        state = OrderState(request=req, venue_order_id=oid)
        self._orders[oid] = state
        fills = await self._fills_for(oid, state) if filled > 0 else []
        if filled >= req.quantity:
            status = OrderStatus.FILLED
        elif req.tif is TimeInForce.GTC and remaining > 0:
            status = OrderStatus.PARTIALLY_FILLED if filled else OrderStatus.OPEN
        else:
            status = OrderStatus.CANCELED
        return OrderAck(req.client_id, oid, status, filled, fills, raw=res)

    async def _fills_for(self, order_id: str, state: OrderState) -> list[Fill]:
        """Fetch fill prices/fees for an order. Reads lag writes slightly, so retry briefly."""
        for delay in (0.0, 0.15, 0.4):
            if delay:
                await asyncio.sleep(delay)
            try:
                res = await self.api.request("GET", "/portfolio/fills", params={"order_id": order_id, "limit": 200},
                                             auth=True)
            except VenueError:
                continue
            fills = [parse_fill(f, state) for f in res.get("fills", [])]
            if fills:
                return fills
        return []  # the websocket (or reconciliation) will deliver them

    async def cancel(self, order: OrderState) -> bool:
        self._need_keys()
        if not order.venue_order_id:
            return False
        try:
            await self.api.request("DELETE", f"/portfolio/events/orders/{order.venue_order_id}", auth=True)
        except VenueError as exc:
            if "404" in str(exc) or "not_found" in str(exc):
                return True   # already gone (filled or canceled)
            raise
        return True

    async def cancel_all(self) -> int:
        self._need_keys()
        n = 0
        for o in await self._resting():
            try:
                await self.api.request("DELETE", f"/portfolio/events/orders/{o['order_id']}", auth=True)
                n += 1
            except VenueError:
                continue
        return n

    async def _resting(self) -> list[dict]:
        res = await self.api.request("GET", "/portfolio/orders", params={"status": "resting", "limit": 1000}, auth=True)
        return res.get("orders", [])

    async def order_status(self, order: OrderState) -> OrderAck:
        self._need_keys()
        cid = order.request.client_id
        oid = order.venue_order_id
        raw = None
        if oid:
            raw = (await self.api.request("GET", f"/portfolio/orders/{oid}", auth=True)).get("order")
        else:  # send timed out before we learned the id: find it by client id
            res = await self.api.request("GET", "/portfolio/orders",
                                         params={"ticker": order.request.instrument.market, "limit": 200}, auth=True)
            raw = next((o for o in res.get("orders", []) if o.get("client_order_id") == cid), None)
        if raw is None:
            return OrderAck(cid, oid, OrderStatus.REJECTED, reject_reason="venue has no record of this order")
        oid = raw.get("order_id", oid)
        filled = D(raw.get("fill_count_fp") or raw.get("fill_count"), "0")
        status = STATUS.get(raw.get("status", ""), OrderStatus.UNKNOWN)
        if status is OrderStatus.OPEN and filled > 0:
            status = OrderStatus.PARTIALLY_FILLED
        fills = await self._fills_for(oid, order) if filled > 0 else []
        return OrderAck(cid, oid, status, filled, fills, raw=raw)

    # ------------------------------------------------------------------ account
    async def balance(self) -> Balance:
        self._need_keys()
        b = await self.api.request("GET", "/portfolio/balance", auth=True)
        cash = D(b["balance_dollars"]) if "balance_dollars" in b else D(b.get("balance", 0)) / 100
        pv = b.get("portfolio_value_dollars")
        if pv is None and "portfolio_value" in b:
            pv = D(b["portfolio_value"]) / 100
        return Balance(cash, cash + D(pv) if pv is not None else None)

    async def positions(self) -> list[VenuePosition]:
        self._need_keys()
        out, cursor = [], None
        while True:
            params = {"limit": 1000, "count_filter": "position"}
            if cursor:
                params["cursor"] = cursor
            res = await self.api.request("GET", "/portfolio/positions", params=params, auth=True)
            for p in res.get("market_positions", []):
                n = D(p.get("position_fp") or p.get("position"), "0")
                if n != 0:
                    out.append(VenuePosition(MarketKey(Venue.KALSHI, p["ticker"]), n,
                                             D(p.get("market_exposure_dollars"), "0")))
            cursor = res.get("cursor")
            if not cursor:
                return out

    # ------------------------------------------------------------------ public reads
    async def series_fee(self, series: str) -> tuple[str, Decimal]:
        res = await self.api.request("GET", f"/series/{series}")
        s = res.get("series", {})
        return s.get("fee_type", "quadratic"), D(s.get("fee_multiplier"), "1")

    # ------------------------------------------------------------------ fill stream
    async def _fill_stream(self) -> None:
        """Private websocket: push every fill to the OMS as it happens. Reconnects forever."""
        import websockets

        path = urlparse(self.ws_url).path
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self.ws_url, additional_headers=self.signer.sign("GET", path),
                                              ping_interval=10, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"id": 1, "cmd": "subscribe", "params": {"channels": ["fill"]}}))
                    self.connected, backoff = True, 1.0
                    async for msg in ws:
                        data = json.loads(msg)
                        if data.get("type") == "fill":
                            raw = data.get("msg", {})
                            state = self._orders.get(raw.get("order_id", ""))
                            await self._emit_fill(parse_fill(raw, state))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - reconnect on anything
                self.connected = False
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2)
