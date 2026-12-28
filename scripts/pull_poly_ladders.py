"""Download settled Polymarket (international) "by <date>" ladders for the calendar-spread test (arblab/calendar_tests.py).

A ladder is one event whose markets ask the same question with different deadlines ("Will X happen by March 31?",
"... by June 30?"). Only events where every market's label is a bare date are kept, so the rungs differ only by their
deadline. For each rung it stores the result and the hourly price history of its YES token.

Polymarket international only: Polymarket US (Adi's account) lists sports, not these questions, and its price history
is not reachable from the cloud container.

    python scripts/pull_poly_ladders.py --start 2026-06-01 --end 2026-12-27
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from arblab.scan.http import RateLimitedSession  # noqa: E402

GAMMA = "https://gamma-api.polymarket.com"
DATA = "https://data-api.polymarket.com/v2"
CACHE = ROOT / "data" / "linked_cache"
DATE_RE = re.compile(r"[A-Za-z]{3,9}\.? \d{1,2},? \d{4}|[A-Za-z]{3,9}\.? \d{1,2}|\d{4}-\d{2}-\d{2}")


def pure_date(label: str | None, year_hint: int) -> float | None:
    """'January 31, 2027' or 'March 31' -> unix time of the end of that day (ET, 05:00 UTC next day)."""
    from dateutil import parser
    if not label or not DATE_RE.fullmatch(label.strip()):
        return None
    try:
        d = parser.parse(label.strip(), default=datetime(year_hint, 1, 1))
    except (ValueError, OverflowError):
        return None
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() + 29 * 3600


def _list(x):
    return json.loads(x) if isinstance(x, str) else (x or [])


def ladders(http, start: str | None, closed: bool, end: str | None = None) -> list[dict]:
    """Closed events that ended after ``start``, or every open event. Open ones matter: a ladder whose last deadline
    is still ahead stays open even when its early rungs are settled, and keeping only closed events would favour
    questions that came true early."""
    out, cur, pages = [], None, 0
    while True:
        p = {"closed": "true", "limit": 500, "end_date_min": start + "T00:00:00Z"} if closed else \
            {"closed": "false", "limit": 500}
        if closed and end:
            p["end_date_max"] = end + "T00:00:00Z"
        if cur:
            p["after_cursor"] = cur
        d = http.get_json(GAMMA + "/events/keyset", p)
        pages += 1
        for e in d.get("events") or []:
            ms = e.get("markets") or []
            if len(ms) < 2 or e.get("negRisk"):
                continue
            if not all(re.search(r"\b(by|before)\b", m.get("question") or "", re.I) for m in ms):
                continue
            yh = int((e.get("endDate") or "2026")[:4])
            rungs = []
            for m in ms:
                t = pure_date(m.get("groupItemTitle"), yh)
                toks, px = _list(m.get("clobTokenIds")), _list(m.get("outcomePrices"))
                if t is None or len(toks) != 2 or len(px) != 2:
                    rungs = []
                    break
                res = "yes" if float(px[0]) > 0.99 else "no" if float(px[1]) > 0.99 else None
                fs = m.get("feeSchedule") or {}
                rungs.append({"label": m.get("groupItemTitle"), "deadline": t, "token": toks[0], "result": res,
                              "question": m.get("question"), "volume": float(m.get("volumeNum") or 0),
                              "fee_rate": float(fs.get("rate") or 0) if m.get("feesEnabled") else 0.0})
            if len(rungs) >= 2 and len({r["deadline"] for r in rungs}) == len(rungs):
                out.append({"slug": e.get("slug"), "title": e.get("title"), "rungs": sorted(rungs, key=lambda r: r["deadline"])})
        cur = d.get("next_cursor")
        if pages % 20 == 0:
            print(f"  {pages} pages, {len(out)} ladders", flush=True)
        if not cur or not d.get("events"):
            return out


def history(http, token: str, a: int, b: int) -> list[list]:
    """Hourly prices between a and b (the API serves at most 15 days per call)."""
    out, cur = [], None
    a = max(a, b - 15 * 86400 + 60)
    while True:
        p = {"token_id": token, "start": a, "end": b, "bucket_seconds": 3600, "limit": 1000}
        if cur:
            p["cursor"] = cur
        d = http.get_json(DATA + "/prices-history", p)
        out += [[r["timestamp"], r["price"]] for r in d.get("data", [])]
        cur = (d.get("pagination") or {}).get("next_cursor")
        if not cur or not d.get("data"):
            return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2026-06-01")
    ap.add_argument("--end", default="2026-12-27")
    ap.add_argument("--rescan", action="store_true", help="list the ladders again instead of using the saved list")
    ap.add_argument("--min-volume", type=float, default=1000, help="skip rungs that traded less (USDC)")
    ap.add_argument("--history-days", type=int, default=95,
                    help="Polymarket keeps hourly history about 90 days: skip rungs whose deadline is older")
    a = ap.parse_args(argv)
    http = RateLimitedSession(rate_per_s=6.0, timeout=60)
    CACHE.mkdir(parents=True, exist_ok=True)
    listing = CACHE / "poly_ladders_list.json.gz"
    if listing.exists() and not a.rescan:
        with gzip.open(listing, "rt") as fh:
            lad = json.load(fh)
    else:
        # closed events are listed month by month in parallel (the keyset list returns 100 a page)
        from concurrent.futures import ThreadPoolExecutor
        cuts = [f"2026-{m:02d}-01" for m in range(int(a.start[5:7]), 13)] + ["2027-01-01", "2031-01-01"]
        cuts[0] = a.start
        with ThreadPoolExecutor(8) as ex:
            parts = list(ex.map(lambda w: ladders(RateLimitedSession(rate_per_s=4.0, timeout=60), w[0], True, w[1]),
                                zip(cuts, cuts[1:])))
        seen, lad = set(), []
        for L in [x for part in parts for x in part] + ladders(http, None, False):
            if L["slug"] not in seen:
                seen.add(L["slug"]); lad.append(L)
        with gzip.open(listing, "wt") as fh:
            json.dump(lad, fh)
    end_ts = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc).timestamp()
    for L in lad:   # only rungs whose deadline has passed can be graded
        L["rungs"] = [r for r in L["rungs"] if r["deadline"] <= end_ts]
    lad = [L for L in lad if len(L["rungs"]) >= 2]
    print(f"{len(lad)} ladders", flush=True)
    n = 0
    for L in lad:
        prev = None
        for r in L["rungs"]:
            r["history"] = []
            if r["volume"] >= a.min_volume and r["deadline"] >= end_ts - a.history_days * 86400:
                # its own last 15 days (as the front rung) and the 15 days before the previous deadline (as the back)
                spans = [r["deadline"]] + ([prev] if prev else [])
                for d in spans:
                    try:
                        r["history"] += history(http, r["token"], int(d - 15 * 86400), int(d))
                    except Exception as exc:          # a market the history service does not know
                        print("  no history:", r["label"], L["slug"], str(exc)[:80])
                r["history"] = sorted({h[0]: h for h in r["history"]}.values())
                n += 1
            prev = r["deadline"]
            if n % 200 == 0:
                print(f"  {n} histories", flush=True)
    with gzip.open(CACHE / "poly_ladders.json.gz", "wt") as fh:
        json.dump({"start": a.start, "end": a.end, "ladders": lad}, fh)
    print("saved", len(lad), "ladders,", n, "histories")


if __name__ == "__main__":
    main()
