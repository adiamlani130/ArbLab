"""Shared HTTP plumbing: async JSON client, client-side rate limiting, safe retries.

Retry policy (the part that matters for money): only *idempotent* requests (GET, and
DELETE for cancels) are retried. An order POST is never retried automatically: if it times
out we cannot know whether it reached the matching engine, and sending it again could
double the position. The OMS marks such orders UNKNOWN and reconciles instead.
"""
from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Callable

import httpx

from .base import SendTimeout, VenueError

RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504}


class RateLimiter:
    """Token bucket: at most ``rate`` requests per second, bursts up to ``burst``."""

    def __init__(self, rate: float, burst: int | None = None):
        self.rate = rate
        self.capacity = float(burst or max(1, int(rate)))
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)

    def penalize(self, seconds: float) -> None:
        """After a 429, stop spending tokens for a while."""
        self.tokens = min(self.tokens, 0.0) - seconds * self.rate
        self.updated = time.monotonic()


class JsonClient:
    def __init__(self, base_url: str, *, name: str, read_rate: float = 8.0, write_rate: float = 8.0,
                 timeout: float = 10.0, sign: Callable[[str, str], dict] | None = None,
                 max_retries: int = 3, user_agent: str = "arbtrade/0.1"):
        self.base_url = base_url.rstrip("/")
        self.name = name
        self.sign = sign
        self.max_retries = max_retries
        self.reads = RateLimiter(read_rate)
        self.writes = RateLimiter(write_rate)
        self.http = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": user_agent},
                                      http2=False, limits=httpx.Limits(max_keepalive_connections=10))

    async def close(self) -> None:
        await self.http.aclose()

    async def request(self, method: str, path: str, *, params: Any = None, json: Any = None,
                      auth: bool = False, sign_path: str | None = None, headers: dict | None = None) -> Any:
        """Send one request. A POST carrying an ``Idempotency-Key`` header is retried like a GET,
        because the exchange guarantees a retry with the same key cannot place a second order."""
        method = method.upper()
        idempotent = method in ("GET", "DELETE") or bool(headers and "Idempotency-Key" in headers)
        limiter = self.reads if method == "GET" else self.writes
        attempt = 0
        while True:
            await limiter.acquire()
            hdrs = dict(headers or {})
            if auth and self.sign:
                hdrs.update(self.sign(method, sign_path or path))
            try:
                r = await self.http.request(method, self.base_url + path, params=params, json=json, headers=hdrs)
            except httpx.TimeoutException as exc:
                if idempotent and attempt < self.max_retries:
                    attempt += 1
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise SendTimeout(f"{self.name} {method} {path} timed out") from exc
            except httpx.TransportError as exc:
                if idempotent and attempt < self.max_retries:
                    attempt += 1
                    await asyncio.sleep(_backoff(attempt))
                    continue
                if method == "POST":
                    # A POST that failed mid-flight may still have reached the exchange.
                    raise SendTimeout(f"{self.name} {method} {path}: connection failed: {exc}") from exc
                raise VenueError(f"{self.name} {method} {path}: connection failed: {exc}") from exc

            if r.status_code < 400:
                return r.json() if r.content else {}
            if r.status_code == 429:
                limiter.penalize(_retry_after(r))
            if r.status_code in RETRYABLE and idempotent and attempt < self.max_retries:
                attempt += 1
                await asyncio.sleep(max(_retry_after(r), _backoff(attempt)))
                continue
            raise VenueError(f"{self.name} {method} {path} -> HTTP {r.status_code}: {r.text[:400]}")


def _backoff(attempt: int) -> float:
    return min(8.0, 0.25 * 2 ** attempt) * (0.5 + random.random() / 2)


def _retry_after(r: httpx.Response) -> float:
    for h in ("retry-after", "x-ratelimit-reset"):
        v = r.headers.get(h)
        if v:
            try:
                return min(10.0, float(v))
            except ValueError:
                pass
    return 1.0
