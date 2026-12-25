"""Rate-limited HTTP with retry and 429 backoff, shared by every client."""
import threading
import time

import requests

_UA = {"User-Agent": "arblab-research/1.0"}


class RateLimitedSession:
    def __init__(self, rate_per_s: float = 6.0, timeout: float = 30.0):
        self.min_gap = 1.0 / rate_per_s
        self.timeout = timeout
        self._last = 0.0
        self._lock = threading.Lock()
        self.s = requests.Session()
        self.s.headers.update(_UA)

    def _wait(self):
        with self._lock:
            now = time.monotonic()
            gap = self._last + self.min_gap - now
            if gap > 0:
                time.sleep(gap)
            self._last = time.monotonic()

    def get_json(self, url: str, params: dict | None = None, tries: int = 6):
        delay = 1.0
        for attempt in range(tries):
            self._wait()
            try:
                r = self.s.get(url, params=params, timeout=self.timeout)
            except requests.RequestException:
                time.sleep(delay); delay *= 2; continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(delay); delay = min(delay * 2, 30); continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"GET failed after {tries} tries: {url} {params}")
