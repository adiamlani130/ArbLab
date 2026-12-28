"""Download settled Kalshi events and their minute quotes for the linked-market tests (arblab/linked_tests.py).

For every series below it stores, in data/linked_cache/<SERIES>.json.gz:
  * each settled event that closed in the window, with its markets (strike, result, volume), and
  * minute candles (yes bid and yes ask at the end of each minute) for every market that traded,
    over the last ``hours`` hours before the market closed.

Kalshi's candles carry the best bid and ask at the close of each minute, so every market in an event is read at the
same instant. The cache is plain JSON so it can be reused by other tests.

    python scripts/pull_linked.py                         # every series, 2026-10-28 to 2026-12-27
    python scripts/pull_linked.py --series KXHIGHNY KXBTC # a few
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from arblab.scan.http import RateLimitedSession  # noqa: E402

API = "https://api.elections.kalshi.com/trade-api/v2"
CACHE = ROOT / "data" / "linked_cache"
MAX_CANDLES = 9500

# series -> hours of minute quotes to keep before each market's close
SERIES = {
    # exactly-one-wins buckets (partitions)
    "KXHIGHNY": 30, "KXHIGHCHI": 30, "KXHIGHMIA": 30, "KXHIGHAUS": 30, "KXHIGHLAX": 30, "KXHIGHDEN": 30,
    "KXHIGHPHIL": 30,
    "KXBTC": 24, "KXETH": 24, "KXINX": 24, "KXNASDAQ100": 24,
    "KXFEDDECISION": 72,
    # 'above X' ladders (also paired with the range series above)
    "KXBTCD": 24, "KXETHD": 24, "KXINXU": 24, "KXNASDAQ100U": 24,
    "KXFED": 72, "KXCPIYOY": 72, "KXCPI": 72, "KXAAAGASD": 24,
    # 'how high / low this hour' (touch) vs 'above at the end of the hour'
    "KXBTCMAXH": 2, "KXBTCMINH": 2,
}


def _ts(s):
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()) if s else None


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def settled_events(http, series: str, t0: int, t1: int) -> list[dict]:
    out, cur = [], None
    while True:
        p = {"series_ticker": series, "status": "settled", "with_nested_markets": "true", "limit": 200,
             "min_close_ts": t0}
        if cur:
            p["cursor"] = cur
        d = http.get_json(API + "/events", p)
        for e in d.get("events") or []:
            mk = []
            for m in e.get("markets") or []:
                c = _ts(m.get("close_time"))
                if c is None or not (t0 <= c <= t1):
                    continue
                mk.append({"ticker": m["ticker"], "strike_type": m.get("strike_type"),
                           "floor": _f(m.get("floor_strike")), "cap": _f(m.get("cap_strike")),
                           "label": m.get("yes_sub_title") or m.get("subtitle"), "result": m.get("result"),
                           "open": _ts(m.get("open_time")), "close": c,
                           "volume": _f(m.get("volume_fp")) or _f(m.get("volume")) or 0.0})
            if mk:
                out.append({"event": e["event_ticker"], "title": e.get("title"),
                            "exclusive": bool(e.get("mutually_exclusive")), "markets": mk})
        cur = d.get("cursor")
        if not cur or not d.get("events"):
            return out


def candle_jobs(windows):
    ws = sorted(windows, key=lambda w: w[1])
    jobs, cur = [], []
    for w in ws:
        trial = cur + [w]
        lo, hi = min(x[1] for x in trial), max(x[2] for x in trial)
        if cur and (len(trial) > 100 or (hi - lo) / 60 * len(trial) > MAX_CANDLES):
            jobs.append(cur)
            cur = [w]
        else:
            cur = trial
    if cur:
        jobs.append(cur)
    return jobs


def candles(http, events: list[dict], hours: float) -> dict:
    wins = []
    for e in events:
        for m in e["markets"]:
            if m["volume"] > 0 and m["open"] and m["close"]:
                wins.append((m["ticker"], max(m["open"], m["close"] - int(hours * 3600)), m["close"]))
    out = {}
    for job in candle_jobs(wins):
        d = http.get_json(API + "/markets/candlesticks", {
            "market_tickers": ",".join(w[0] for w in job), "start_ts": min(w[1] for w in job),
            "end_ts": max(w[2] for w in job), "period_interval": 1})
        for m in d.get("markets", []):
            rows = []
            for c in m.get("candlesticks", []):
                b, a = _f((c.get("yes_bid") or {}).get("close_dollars")), _f((c.get("yes_ask") or {}).get("close_dollars"))
                rows.append([c["end_period_ts"], b, a, _f(c.get("volume_fp")) or 0.0])
            out[m["market_ticker"]] = rows
    return out


def fee_info(http) -> dict:
    d = http.get_json(API + "/series", {})
    return {s["ticker"]: (s.get("fee_type") or "quadratic", _f(s.get("fee_multiplier")) or 1.0)
            for s in d.get("series", []) if s["ticker"] in SERIES}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--series", nargs="*", default=list(SERIES))
    ap.add_argument("--start", default="2026-10-28")
    ap.add_argument("--end", default="2026-12-27")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    t0 = int(datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc).timestamp())
    t1 = int(datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc).timestamp())
    CACHE.mkdir(parents=True, exist_ok=True)
    http = RateLimitedSession(rate_per_s=3.0, timeout=60)
    (CACHE / "fees.json").write_text(json.dumps(fee_info(http), indent=1))
    for s in a.series:
        path = CACHE / f"{s}.json.gz"
        if path.exists() and not a.force:
            print(s, "cached"); continue
        t = time.time()
        ev = settled_events(http, s, t0, t1)
        cs = candles(http, ev, SERIES.get(s, 24))
        with gzip.open(path, "wt") as fh:
            json.dump({"series": s, "start": a.start, "end": a.end, "events": ev, "candles": cs}, fh)
        print(f"{s}: {len(ev)} events, {sum(len(e['markets']) for e in ev)} markets, {len(cs)} with candles, "
              f"{time.time() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
