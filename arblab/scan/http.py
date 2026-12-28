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

    def get_json(self, url: str, params: dict | None = None, tries: int = 12):
        """GET with retries. A 429 that says when the bucket refills (Kalshi's x-ratelimit-reset) waits that long and
        does not use up a try: other programs on the same address share the bucket."""
        delay, attempt, waits = 1.0, 0, 0
        while attempt < tries:
            self._wait()
            try:
                r = self.s.get(url, params=params, timeout=self.timeout)
            except requests.RequestException:
                attempt += 1; time.sleep(delay); delay = min(delay * 2, 30); continue
            if r.status_code == 429 and r.headers.get("x-ratelimit-reset") and waits < 500:
                waits += 1
                time.sleep(float(r.headers["x-ratelimit-reset"]) + 0.25)
                if waits % 5 == 0:      # a kept-alive connection can stay throttled
                    self.s.close(); self.s = requests.Session(); self.s.headers.update(_UA)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                attempt += 1; time.sleep(delay); delay = min(delay * 2, 30); continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"GET failed after {tries} tries: {url} {params}")
