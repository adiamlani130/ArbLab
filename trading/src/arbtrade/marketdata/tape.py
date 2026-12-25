"""Record live order books to a tape, and replay a tape through the real engine.

A tape is gzip'd JSON lines, one full book per line (top 25 levels per side):

    {"t": 1798183337.12, "k": "kalshi:KXNBAGAME-26DEC25SASNYK-SAS", "y": [["0.65","30586"]...], "n": [...]}

Replaying feeds the same :class:`MarketData` the live engine uses, on a :class:`SimClock`,
so strategies, risk, the executor and the paper venue run unchanged. That makes a replay
an *execution* backtest: it shows whether an opportunity seen on the screen would really
have been filled at both legs after latency, not just whether a gap existed.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Iterator

from ..core.clock import SimClock
from ..core.money import D
from ..core.types import MarketKey, Outcome, Venue
from .book import OrderBook
from .feeds import MarketData

DEPTH = 25


class TapeRecorder:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = gzip.open(path, "at", encoding="utf-8")
        self.lines = 0

    def __call__(self, book: OrderBook) -> None:
        self._fh.write(json.dumps({
            "t": round(book.received_ts, 4), "k": str(book.key), "s": book.status,
            "y": [[str(l.price), str(l.size)] for l in book.bids(Outcome.YES)[:DEPTH]],
            "n": [[str(l.price), str(l.size)] for l in book.bids(Outcome.NO)[:DEPTH]],
        }, separators=(",", ":")) + "\n")
        self.lines += 1
        if self.lines % 200 == 0:
            self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def read_tape(path: Path) -> Iterator[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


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
