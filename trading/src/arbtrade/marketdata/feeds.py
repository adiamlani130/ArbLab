"""Market data: one cache of order books, fed by websockets or polling.

:class:`MarketData` owns every :class:`OrderBook` and tells listeners (strategies, the
paper simulator, the tape recorder, the dashboard) whenever one changes.

Feeds, per venue:

=====================  ===================================================  ===========
feed                   source                                               needs keys
=====================  ===================================================  ===========
KalshiWebsocketFeed    ``orderbook_delta`` channel: snapshot, then deltas   yes
                       with sequence-gap detection and resync
KalshiPollingFeed      ``GET /markets/orderbooks`` (100 books per request)  no
PolymarketUSWebsocket  ``/v1/ws/markets`` full-book pushes                  yes
PolymarketUSPolling    ``GET /v1/markets/{slug}/book`` on the public        no
                       gateway
=====================  ===================================================  ===========

Polling exists so paper trading works before you have keys, and as a fallback. It is
honest about what it is: every book carries the time it was received, and risk refuses to
trade on a book older than ``max_book_age_ms``. (An earlier study found Kalshi's market
*list* lagging the real book by seconds during fast moves; these feeds read the order
books themselves.)
"""
from __future__ import annotations

import abc
import asyncio
import json
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Awaitable, Callable, Iterable
from urllib.parse import urlparse

from ..core.clock import Clock
from ..core.money import ONE, D
from ..core.types import MarketKey, Outcome, Venue
from ..venues.http import JsonClient
from .book import OrderBook

Listener = Callable[[OrderBook], Awaitable[None] | None]


@dataclass
class FeedStatus:
    venue: Venue
    kind: str = "-"
    connected: bool = False
    messages: int = 0
    last_message: float = 0.0
    gaps: int = 0
    errors: int = 0
    last_error: str = ""
    markets: int = 0


class MarketData:
    def __init__(self, clock: Clock | None = None):
        self.clock = clock or Clock()
        self.books: dict[MarketKey, OrderBook] = {}
        self.status: dict[Venue, FeedStatus] = {}
        self._listeners: list[Listener] = []

    def book(self, key: MarketKey) -> OrderBook | None:
        return self.books.get(key)

    def ensure(self, key: MarketKey) -> OrderBook:
        if key not in self.books:
            self.books[key] = OrderBook(key)
        return self.books[key]

    def subscribe(self, fn: Listener) -> None:
        self._listeners.append(fn)

    async def publish(self, book: OrderBook) -> None:
        for fn in self._listeners:
            res = fn(book)
            if res is not None:
                await res

    def feed_status(self, venue: Venue) -> FeedStatus:
        if venue not in self.status:
            self.status[venue] = FeedStatus(venue)
        return self.status[venue]


def _levels(rows: Iterable) -> list[tuple[Decimal, Decimal]]:
    return [(D(p), D(q)) for p, q in rows or []]


class Feed(abc.ABC):
    venue: Venue
    kind: str = "feed"

    def __init__(self, md: MarketData, markets: Iterable[str]):
        self.md = md
        self.markets: list[str] = list(dict.fromkeys(markets))
        self.st = md.feed_status(self.venue)
        self.st.kind, self.st.markets = self.kind, len(self.markets)

    @abc.abstractmethod
    async def run(self) -> None: ...

    def _error(self, exc: BaseException) -> None:
        self.st.errors += 1
        self.st.last_error = f"{type(exc).__name__}: {exc}"[:200]
        self.st.connected = False

    def _tick(self) -> None:
        self.st.messages += 1
        self.st.last_message = self.md.clock.now()
        self.st.connected = True


# ====================================================================== Kalshi
def kalshi_apply_snapshot(book: OrderBook, msg: dict, *, ts: float, seq: int | None = None) -> None:
    yes = msg.get("yes_dollars_fp") or msg.get("yes_dollars") or []
    no = msg.get("no_dollars_fp") or msg.get("no_dollars") or []
    book.replace(_levels(yes), _levels(no), ts=ts, seq=seq)
    book.status = "open"


def kalshi_apply_delta(book: OrderBook, msg: dict, *, ts: float, seq: int | None = None) -> None:
    side = Outcome.YES if msg.get("side") == "yes" else Outcome.NO
    book.apply_delta(side, D(msg["price_dollars"]), D(msg["delta_fp"]), ts=ts, seq=seq,
                     exchange_ts=(msg["ts_ms"] / 1000) if msg.get("ts_ms") else None)


class KalshiPollingFeed(Feed):
    venue, kind = Venue.KALSHI, "poll"

    def __init__(self, md: MarketData, markets: Iterable[str], rest_url: str, interval_s: float = 1.0):
        super().__init__(md, markets)
        self.api = JsonClient(rest_url, name="Kalshi", read_rate=4.0)
        self.interval_s = interval_s

    async def poll_once(self) -> None:
        for i in range(0, len(self.markets), 100):
            chunk = self.markets[i:i + 100]
            res = await self.api.request("GET", "/markets/orderbooks", params=[("tickers", t) for t in chunk])
            now = self.md.clock.now()
            for ob in res.get("orderbooks", []):
                book = self.md.ensure(MarketKey(Venue.KALSHI, ob["ticker"]))
                kalshi_apply_snapshot(book, ob.get("orderbook_fp") or {}, ts=now)
                self._tick()
                await self.md.publish(book)

    async def run(self) -> None:
        while True:
            t0 = time.monotonic()
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error(exc)
            await asyncio.sleep(max(0.05, self.interval_s - (time.monotonic() - t0)))


class KalshiWebsocketFeed(Feed):
    """Real-time book: snapshot then deltas. A gap in ``seq`` triggers a fresh snapshot."""
    venue, kind = Venue.KALSHI, "websocket"

    def __init__(self, md: MarketData, markets: Iterable[str], ws_url: str, signer):
        super().__init__(md, markets)
        self.ws_url, self.signer = ws_url, signer
        self._seq: int | None = None

    async def run(self) -> None:
        import websockets

        path = urlparse(self.ws_url).path
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self.ws_url, additional_headers=self.signer.sign("GET", path),
                                              ping_interval=10, ping_timeout=20, max_size=2**24) as ws:
                    self._seq = None
                    await ws.send(json.dumps({"id": 1, "cmd": "subscribe", "params": {
                        "channels": ["orderbook_delta"], "market_tickers": self.markets}}))
                    backoff = 1.0
                    async for raw in ws:
                        await self._on_message(ws, json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error(exc)
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2)

    async def _on_message(self, ws, data: dict) -> None:
        kind = data.get("type")
        if kind not in ("orderbook_snapshot", "orderbook_delta"):
            return
        seq = data.get("seq")
        if seq is not None and self._seq is not None and seq != self._seq + 1:
            self.st.gaps += 1    # missed messages: every local book may be wrong, so resync all
            await ws.send(json.dumps({"id": 2, "cmd": "update_subscription", "params": {
                "sid": data.get("sid"), "market_tickers": self.markets, "action": "get_snapshot"}}))
        self._seq = seq if seq is not None else self._seq
        msg = data.get("msg", {})
        book = self.md.ensure(MarketKey(Venue.KALSHI, msg.get("market_ticker", "")))
        now = self.md.clock.now()
        if kind == "orderbook_snapshot":
            kalshi_apply_snapshot(book, msg, ts=now, seq=seq)
            if book.is_empty:
                book.status = "closed"   # Kalshi sends an empty snapshot when a market is determined
        else:
            kalshi_apply_delta(book, msg, ts=now, seq=seq)
        self._tick()
        await self.md.publish(book)


# ====================================================================== Polymarket US
def polymarket_apply_book(book: OrderBook, md: dict, *, ts: float) -> None:
    """Polymarket US book -> our form: YES bids stay, YES offers at p become NO bids at 1 - p."""
    bids = [(D(l["px"]), D(l["qty"])) for l in md.get("bids") or []]
    offers = [(ONE - D(l["px"]), D(l["qty"])) for l in md.get("offers") or []]
    book.replace(bids, offers, ts=ts)
    state = md.get("state", "MARKET_STATE_OPEN")
    book.status = "open" if state == "MARKET_STATE_OPEN" else state.removeprefix("MARKET_STATE_").lower()


class PolymarketUSPollingFeed(Feed):
    venue, kind = Venue.POLYMARKET_US, "poll"

    def __init__(self, md: MarketData, markets: Iterable[str], public_url: str, interval_s: float = 1.0):
        super().__init__(md, markets)
        self.api = JsonClient(public_url, name="Polymarket US", read_rate=10.0)
        self.interval_s = interval_s

    async def poll_once(self) -> None:
        async def one(slug: str) -> None:
            res = await self.api.request("GET", f"/v1/markets/{slug}/book")
            book = self.md.ensure(MarketKey(Venue.POLYMARKET_US, slug))
            polymarket_apply_book(book, res.get("marketData") or {}, ts=self.md.clock.now())
            self._tick()
            await self.md.publish(book)
        results = await asyncio.gather(*(one(s) for s in self.markets), return_exceptions=True)
        for r in results:          # one bad market must not blank the others
            if isinstance(r, Exception):
                self._error(r)

    async def run(self) -> None:
        while True:
            t0 = time.monotonic()
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error(exc)
            await asyncio.sleep(max(0.05, self.interval_s - (time.monotonic() - t0)))


class PolymarketUSWebsocketFeed(Feed):
    venue, kind = Venue.POLYMARKET_US, "websocket"

    def __init__(self, md: MarketData, markets: Iterable[str], ws_url: str, signer):
        super().__init__(md, markets)
        self.ws_url, self.signer = ws_url.rstrip("/"), signer

    async def run(self) -> None:
        import websockets

        path = "/v1/ws/markets"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self.ws_url + path, additional_headers=self.signer.sign("GET", path),
                                              ping_interval=10, ping_timeout=20, max_size=2**24) as ws:
                    await ws.send(json.dumps({"subscribe": {"requestId": "books",
                                                            "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                                                            "marketSlugs": self.markets}}))
                    backoff = 1.0
                    async for raw in ws:
                        data = json.loads(raw)
                        md = data.get("marketData")
                        if not md:
                            continue
                        book = self.md.ensure(MarketKey(Venue.POLYMARKET_US, md.get("marketSlug", "")))
                        polymarket_apply_book(book, md, ts=self.md.clock.now())
                        self._tick()
                        await self.md.publish(book)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error(exc)
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2)
