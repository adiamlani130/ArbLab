"""Tamper-evident journal.

Every decision the system makes is appended to ``journal.jsonl``: strategy signals, risk
verdicts, orders, acknowledgements, fills, unwinds, kill-switch changes. Each record
carries the SHA-256 of the record before it, so editing or deleting any line breaks the
chain from that point on, and ``arb journal verify`` says exactly where.

This is the same idea as an exchange's audit trail. It answers "why did the system do
that?" after the fact, from the record, not from memory.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .core.clock import Clock

GENESIS = "0" * 64

try:  # POSIX advisory locks keep two processes from interleaving lines
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None


def _digest(prev: str, body: dict) -> str:
    payload = prev + json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    records: int
    first_bad_line: int | None = None
    problem: str = ""


class Journal:
    def __init__(self, path: Path, clock: Clock | None = None, *, keep: int = 500):
        self.path = path
        self.clock = clock or Clock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._listeners: list[Callable[[dict], None]] = []
        self.recent: deque[dict] = deque(maxlen=keep)
        self._prev, self._seq = self._tail()

    def _tail(self) -> tuple[str, int]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return GENESIS, 0
        with self.path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            lines = fh.read().splitlines()
        last = json.loads(lines[-1])
        return last["hash"], int(last["seq"])

    def subscribe(self, fn: Callable[[dict], None]) -> None:
        self._listeners.append(fn)

    @contextlib.contextmanager
    def _locked(self):
        with self.path.open("a", encoding="utf-8") as fh:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                # Another process may have appended since we last looked.
                self._prev, self._seq = self._tail()
                yield fh
            finally:
                if fcntl:
                    fcntl.flock(fh, fcntl.LOCK_UN)

    def record(self, kind: str, **data) -> dict:
        with self._locked() as fh:
            body = {"seq": self._seq + 1, "ts": round(self.clock.now(), 6), "kind": kind, "data": data}
            rec = {**body, "prev": self._prev, "hash": _digest(self._prev, body)}
            fh.write(json.dumps(rec, separators=(",", ":"), default=str) + "\n")
            fh.flush()
            self._prev, self._seq = rec["hash"], rec["seq"]
        self.recent.append(rec)
        for fn in self._listeners:
            fn(rec)
        return rec

    def __iter__(self) -> Iterator[dict]:
        if not self.path.exists():
            return
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)

    def tail(self, n: int = 20) -> list[dict]:
        return list(deque(self, maxlen=n))

    @staticmethod
    def verify(path: Path) -> VerifyResult:
        prev, n = GENESIS, 0
        if not path.exists():
            return VerifyResult(True, 0)
        with path.open(encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    body = {k: rec[k] for k in ("seq", "ts", "kind", "data")}
                except (ValueError, KeyError) as exc:
                    return VerifyResult(False, n, lineno, f"unreadable record: {exc}")
                if rec.get("prev") != prev:
                    return VerifyResult(False, n, lineno, "chain broken: a record before this one was changed or removed")
                if _digest(prev, body) != rec.get("hash"):
                    return VerifyResult(False, n, lineno, "this record was edited after it was written")
                prev, n = rec["hash"], n + 1
        return VerifyResult(True, n)
