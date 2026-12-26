"""Public, key-free reads that decide *what* to trade: today's games, fee schedules, rules text.

Everything here is read-only and uses only public endpoints, so ``arb pairs discover`` and
``arb scan`` work before any key is set up.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from .config import Endpoints
from .core.money import D
from .venues.http import JsonClient


class PublicData:
    def __init__(self, endpoints: Endpoints | None = None):
        ep = endpoints or Endpoints()
        # Kalshi's public limit is a token bucket worth ~6 reads/s; stay well under it.
        self.kalshi = JsonClient(ep.kalshi_rest, name="Kalshi", read_rate=4.0)
        self.poly = JsonClient(ep.polymarket_us_public, name="Polymarket US", read_rate=8.0)

    async def close(self) -> None:
        await asyncio.gather(self.kalshi.close(), self.poly.close())

    async def __aenter__(self) -> PublicData:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # ------------------------------------------------------------------ Kalshi
    async def kalshi_events(self, series: str, *, status: str = "open", max_pages: int = 10) -> list[dict]:
        """Open events of one series, with their markets nested."""
        out, cursor = [], None
        for _ in range(max_pages):
            params = {"series_ticker": series, "status": status, "with_nested_markets": "true", "limit": 200}
            if cursor:
                params["cursor"] = cursor
            res = await self.kalshi.request("GET", "/events", params=params)
            out += res.get("events", [])
            cursor = res.get("cursor")
            if not cursor:
                break
        return out

    async def kalshi_milestones(self, *, since_hours: float = 12, max_pages: int = 10) -> list[dict]:
        """Sports milestones (Kalshi's schedule: start time, home team) from ``since_hours`` ago on.

        Page through all of them: one page alone has missed games that start the same day."""
        start = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        out, cursor = [], None
        for _ in range(max_pages):
            params = {"limit": 500, "category": "Sports", "minimum_start_date": start}
            if cursor:
                params["cursor"] = cursor
            res = await self.kalshi.request("GET", "/milestones", params=params)
            out += res.get("milestones", [])
            cursor = res.get("cursor")
            if not cursor:
                break
        return out

    @staticmethod
    def milestone_for(event_ticker: str, milestones: list[dict]) -> dict | None:
        for m in milestones:
            d = m.get("details") or {}
            tickers = (m.get("primary_event_tickers") or []) + (m.get("related_event_tickers") or [])
            if event_ticker in tickers or d.get("main_game_event_ticker") == event_ticker:
                return m
        return None

    async def kalshi_market(self, ticker: str) -> dict:
        return (await self.kalshi.request("GET", f"/markets/{ticker}")).get("market", {})

    async def kalshi_series_fee(self, series: str):
        s = (await self.kalshi.request("GET", f"/series/{series}")).get("series", {})
        return s.get("fee_type", "quadratic"), D(s.get("fee_multiplier"), "1")

    # ------------------------------------------------------------------ Polymarket US
    async def poly_markets(self, *, page: int = 200, max_pages: int = 25,
                           market_types: str | None = None) -> list[dict]:
        """Every active, open Polymarket US market (``market_types="moneyline"`` for game winners).

        The unfiltered list holds tens of thousands of futures and props, so game markets
        fall past any sensible page limit unless the type filter is used.
        """
        out = []
        for n in range(max_pages):
            params = {"active": "true", "closed": "false", "limit": page, "offset": n * page}
            if market_types:
                params["marketTypes"] = market_types
            res = await self.poly.request("GET", "/v1/markets", params=params)
            batch = res.get("markets", [])
            out += batch
            if len(batch) < page:
                break
        return out

    async def poly_market(self, slug: str) -> dict:
        return (await self.poly.request("GET", f"/v1/market/slug/{slug}")).get("market", {})

    async def poly_settlement(self, slug: str) -> str | None:
        """'yes' or 'no' once a market has settled at $1 or $0; None before (or for a split result)."""
        try:
            res = await self.poly.request("GET", f"/v1/markets/{slug}/settlement")
        except Exception:  # noqa: BLE001 - not settled yet (or not reachable): try later
            return None
        v = res.get("settlement")
        return {1: "yes", 0: "no"}.get(int(v)) if v is not None and float(v) in (0.0, 1.0) else None

