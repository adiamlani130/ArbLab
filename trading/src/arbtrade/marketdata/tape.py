"""Record live order books to a tape, and replay a tape through the real engine.

A tape is gzip'd JSON lines, one book per line (the top ``depth`` levels per side, 10 by default):

    {"t": 1798183337.12, "k": "kalshi:KXNBAGAME-26DEC25SASNYK-SAS", "y": [["0.65","30586"]...], "n": [...]}

A line is written only when those levels (or the market's status) changed since that market's last line, so an
update deeper in the book than the recorded levels costs nothing. Ten levels hold several hundred contracts on a
busy game, which is more than a 2%-of-bankroll trade needs; pass ``depth=25`` (``arb record --depth 25``) to keep
more. A tape cut off mid-write (a crash, a sleeping laptop, a killed process) still reads up to its last full line.

Replaying feeds the same :class:`MarketData` the live engine uses, on a :class:`SimClock`,
so strategies, risk, the executor and the paper venue run unchanged. That makes a replay
an *execution* backtest: it shows whether an opportunity seen on the screen would really
have been filled at both legs after latency, not just whether a gap existed.
"""
from __future__ import annotations

import gzip
import json
import time
import zlib
from pathlib import Path
from typing import Iterator

from ..core.clock import SimClock
from ..core.money import D
from ..core.types import MarketKey, Outcome, Venue
from .book import OrderBook
from .feeds import MarketData

DEPTH = 10
FLUSH_SECONDS = 2.0


class TapeRecorder:
    """Subscribe it to a :class:`MarketData`; it writes each changed book. ``seen`` counts every update it was given,
    ``lines`` the ones that changed the recorded levels and were written."""

    def __init__(self, path: Path, depth: int = DEPTH):
        self.path, self.depth = path, max(1, int(depth))
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = gzip.open(path, "at", encoding="utf-8")
        self._last: dict[str, tuple] = {}
        self._flushed = time.monotonic()
        self.lines = self.seen = 0

    def __call__(self, book: OrderBook) -> None:
        self.seen += 1
        key = str(book.key)
        y = [[str(l.price), str(l.size)] for l in book.bids(Outcome.YES)[:self.depth]]
        n = [[str(l.price), str(l.size)] for l in book.bids(Outcome.NO)[:self.depth]]
        sig = (book.status, y, n)
        if self._last.get(key) == sig:
            return
        self._last[key] = sig
        self._fh.write(json.dumps({"t": round(book.received_ts, 4), "k": key, "s": book.status, "y": y, "n": n},
                                  separators=(",", ":")) + "\n")
        self.lines += 1
        now = time.monotonic()
        if now - self._flushed >= FLUSH_SECONDS:          # at most a couple of seconds lost if the process dies
            self._fh.flush()
            self._flushed = now

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()


def read_tape(path: Path) -> Iterator[dict]:
    """Every full line of a tape. A tape whose writer never closed it (a crash, a killed recorder) ends without the
    gzip trailer, and its last line may be half written: reading stops cleanly at the last complete line."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        try:
            for line in fh:
                if line.strip():
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        if not line.endswith("\n"):
                            return                    # the half-written last line
                        raise
                    yield rec
        except (EOFError, zlib.error, gzip.BadGzipFile):
            return


def tape_markets(path: Path) -> set[MarketKey]:
    out = set()
    for rec in read_tape(path):
        venue, market = rec["k"].split(":", 1)
        out.add(MarketKey(Venue(venue), market))
    return out


async def replay(path: Path, md: MarketData, clock: SimClock, *, speed_limit: int | None = None) -> int:
    """Push every tape line into ``md`` in time order, advancing ``clock``. Returns line count."""
    n = 0
    for rec in read_tape(path):
        clock.set(rec["t"])
        venue, market = rec["k"].split(":", 1)
        book = md.ensure(MarketKey(Venue(venue), market))
        book.replace([(D(p), D(q)) for p, q in rec["y"]], [(D(p), D(q)) for p, q in rec["n"]], ts=rec["t"])
        book.status = rec.get("s", "open")
        await md.publish(book)
        n += 1
        if speed_limit and n >= speed_limit:
            break
    return n
