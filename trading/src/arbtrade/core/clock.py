"""Time as a dependency.

Live runs use the wall clock. Tests and tape replays use :class:`SimClock`, which only
moves when told to, so an execution that "waits 250 ms for a hedge" runs instantly and
gives the same answer every time.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone


class Clock:
    def now(self) -> float:
        """Seconds since the epoch."""
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))

    def utc(self) -> datetime:
        return datetime.fromtimestamp(self.now(), tz=timezone.utc)

    def local_day(self) -> str:
        """Calendar day in the machine's time zone; daily loss limits reset on it."""
        return datetime.fromtimestamp(self.now()).astimezone().date().isoformat()


class SimClock(Clock):
    """A clock that advances only through :meth:`advance` or :meth:`sleep`."""

    def __init__(self, start: float = 1_800_000_000.0):
        self._t = start

    def now(self) -> float:
        return self._t

    def monotonic(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += max(0.0, seconds)

    def set(self, t: float) -> None:
        self._t = max(self._t, t)

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)  # still yield, so other tasks get a turn
