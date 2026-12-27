"""Pull the same games from Kalshi and Polymarket, side by side, for the Arb lab (app/arb.html).

    python scripts/pull_crossvenue.py                  # every league since --since (resumable)
    python scripts/pull_crossvenue.py nba nhl          # just some leagues
    python scripts/pull_crossvenue.py --build          # rebuild app/data/xv_*.js from the cache, no downloads

For every settled game that both venues listed, it saves on one time grid (every 5 minutes from an hour before
the start to the end, and every minute for games recent enough that Polymarket still keeps minute prices):
  * Kalshi: the best bid and ask of BOTH team markets (Kalshi lists each team as its own yes/no market),
  * Polymarket (the international book, which is public): the price of team A's outcome token.
Polymarket's price history is the last traded / midpoint price, not the bid and ask, so the Arb lab adds an
assumed half-spread to buy there. Polymarket keeps minute prices for about 10 days and 5-minute prices for
about 2.5 months, which is how far back this goes.

Matching: Kalshi's event ticker (e.g. KXNBAGAME-26DEC25SASNYK) and Polymarket's slug (nba-sas-nyk-2026-12-25)
carry the date and team codes. Games pair up on the date and the codes or team names, and a pair is kept only if
both venues settled it the same way.

Raw downloads are cached in data/xv_cache/ (git-ignored). Output: app/data/xv_index.js and app/data/xv_<league>.js.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
GAMMA = "https://gamma-api.polymarket.com"
PRICES = "https://data-api.polymarket.com/v2/prices-history"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "xv_cache")
OUT = os.path.join(ROOT, "app", "data")
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# league: (Kalshi series, Polymarket tag, label, typical game minutes)
LEAGUES = {
    "nba":   ("KXNBAGAME",    "nba",             "NBA",                    150),
    "nfl":   ("KXNFLGAME",    "nfl",             "NFL",                    190),
    "nhl":   ("KXNHLGAME",    "nhl",             "NHL",                    155),
    "ncaaf": ("KXNCAAFGAME",  "cfb",             "College football",       205),
    "ncaab": ("KXNCAAMBGAME", "ncaa-basketball", "College basketball (M)", 125),
}
BEFORE_MIN = 60          # grid starts an hour before the scheduled start
AFTER_MIN = 120          # ...and runs up to this long past a typical game, or until both venues stop


# ------------------------------------------------------------------ http
class Http:
    """One polite session per host: a minimum gap between requests, retry with backoff on 429 and 5xx."""

    def __init__(self, per_s: float):
        self.gap, self.next, self.lock, self.local = 1 / per_s, 0.0, threading.Lock(), threading.local()

    def get(self, url, **params):
        s = getattr(self.local, "s", None) or requests.Session()
        self.local.s = s
        for attempt in range(7):
            with self.lock:
                wait = self.next - time.time()
                self.next = max(time.time(), self.next) + self.gap
            if wait > 0:
                time.sleep(wait)
            try:
                r = s.get(url, params={k: v for k, v in params.items() if v is not None}, timeout=30)
            except requests.RequestException:
                time.sleep(1 + attempt); continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(1.5 * (attempt + 1)); continue
            if r.status_code == 404:
                return {}
            if r.status_code >= 400:
                log(f"HTTP {r.status_code} {url} {r.text[:200]}")
                time.sleep(2 * (attempt + 1)); continue
            return r.json()
        raise RuntimeError(f"GET failed: {url} {params}")


K, P = Http(4.0), Http(6.0)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def ts(iso):
    if not iso:
        return None
    return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00").replace(" ", "T")).timestamp())


def norm(s):
    s = (s or "").lower().replace("&", "and").replace("st.", "state").replace("saint", "st")
    return re.sub(r"[^a-z0-9 ]", "", s).strip()


# ------------------------------------------------------------------ listings
def kalshi_games(series, since):
    """Settled Kalshi games: event ticker -> {date, codes, names, tickers, winner}."""
    out, cur = {}, None
    while True:
        r = K.get(f"{KALSHI}/markets", series_ticker=series, status="settled", limit=1000, cursor=cur,
                  min_close_ts=int(since.timestamp()))
        for m in r.get("markets", []):
            ev = m["event_ticker"]
            mt = re.match(r"(\d{2})([A-Z]{3})(\d{2})(\d{4})?([A-Z0-9]+)$", ev.split("-", 1)[1])
            if not mt or m.get("result") not in ("yes", "no"):
                continue
            yy, mon, dd = mt.group(1), mt.group(2), mt.group(3)
            g = out.setdefault(ev, dict(event=ev, date=f"20{yy}-{MON.index(mon) + 1:02d}-{dd}", order=mt.group(5), teams=[]))
            g["teams"].append(dict(code=m["ticker"].rsplit("-", 1)[1], name=m.get("yes_sub_title") or "",
                                   ticker=m["ticker"], won=m["result"] == "yes"))
        cur = r.get("cursor")
        if not cur or not r.get("markets"):
            break
    return {ev: g for ev, g in out.items() if len(g["teams"]) == 2 and sum(t["won"] for t in g["teams"]) == 1}


def poly_games(tag, since):
    """Settled Polymarket moneyline games, newest first until `since`: slug -> details."""
    out, cursor = {}, None
    while True:
        # keyset paging: the plain /events list refuses offsets past about 2,000
        page = P.get(f"{GAMMA}/events/keyset", tag_slug=tag, closed="true", limit=200, order="startTime",
                     ascending="false", after_cursor=cursor)
        evs = page.get("events") or []
        if not evs:
            break
        oldest = None
        for e in evs:
            start = ts(e.get("startTime"))
            oldest = start if oldest is None or (start and start < oldest) else oldest
            ml = [m for m in e.get("markets", []) if m.get("sportsMarketType") == "moneyline"]
            if not ml or not start:
                continue
            m = ml[0]
            outs = json.loads(m["outcomes"]) if isinstance(m.get("outcomes"), str) else m.get("outcomes")
            toks = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds")
            px = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices")
            mt = re.match(r"^[a-z]+-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})$", e.get("slug", ""))
            if not mt or not outs or len(outs) != 2 or not toks or not px:
                continue
            winner = 0 if float(px[0]) > 0.99 else 1 if float(px[1]) > 0.99 else None
            if winner is None:
                continue
            fs = m.get("feeSchedule") or {}
            out[e["slug"]] = dict(slug=e["slug"], date=mt.group(3), codes=[mt.group(1), mt.group(2)], names=outs,
                                  tokens=toks, start=start, winner=winner, fee_rate=float(fs.get("rate") or 0))
        cursor = page.get("next_cursor")
        if (oldest and oldest < since.timestamp()) or not cursor:
            break
    return out


def score(kcode, kname, pcode, pname):
    a, b = norm(kname), norm(pname)
    s = difflib.SequenceMatcher(None, a, b).ratio()
    if a and (b.startswith(a) or a in b):
        s += 1
    if pcode and pcode.lower() == kcode.lower():
        s += 1
    return s


def match(kg, polys_by_date):
    """The Polymarket game for a Kalshi game, and which Polymarket outcome is each Kalshi team."""
    best = (0.0, None, None)
    day = datetime.strptime(kg["date"], "%Y-%m-%d")
    for d in (day, day - timedelta(days=1), day + timedelta(days=1)):
        for pg in polys_by_date.get(d.strftime("%Y-%m-%d"), []):
            for perm in ((0, 1), (1, 0)):            # perm[i] = Polymarket outcome of Kalshi team i
                s = sum(score(kg["teams"][i]["code"], kg["teams"][i]["name"], pg["codes"][perm[i]], pg["names"][perm[i]])
                        for i in range(2))
                if [kg["teams"][i]["code"].lower() for i in range(2)] == [pg["codes"][perm[i]] for i in range(2)]:
                    s += 1
                if d != day:
                    s -= 0.5
                if s > best[0]:
                    best = (s, pg, perm)
    s, pg, perm = best
    if pg is None or s < 2.6:
        return None, None
    if pg["winner"] != perm[[t["won"] for t in kg["teams"]].index(True)]:
        return None, None                            # the venues disagree on who won: not the same game
    return pg, perm


# ------------------------------------------------------------------ prices
def kalshi_quotes(series, ticker, a, b):
    """Minute candles' closing bid and ask (cents) by minute timestamp."""
    out = {}
    for path in (f"/series/{series}/markets/{ticker}/candlesticks", f"/historical/markets/{ticker}/candlesticks"):
        cs = K.get(KALSHI + path, start_ts=a, end_ts=b, period_interval=1).get("candlesticks") or []
        for c in cs:
            q = []
            for k in ("yes_bid", "yes_ask"):
                v = c.get(k) or {}
                v = v.get("close_dollars", v.get("close"))
                q.append(None if v is None else round(float(v) * 100))
            out[c["end_period_ts"]] = q
        if out:
            break
    return out


def poly_prices(token, a, b, bucket):
    d = P.get(PRICES, token_id=token, start=a, end=b, bucket_seconds=bucket, limit=1000)
    return {r["timestamp"]: float(r["price"]) * 100 for r in d.get("data", [])}


def sample(series_by_ts, t0, step, n, carry=True):
    """Value of the last observation at or before each grid time."""
    keys = sorted(series_by_ts)
    out, j, last = [], 0, None
    for k in range(n):
        t = t0 + k * step
        while j < len(keys) and keys[j] <= t:
            last = series_by_ts[keys[j]]; j += 1
        out.append(last if carry else None)
    return out


def game(lg, kg, pg, perm):
    series, _, _, minutes = LEAGUES[lg]
    start = pg["start"]
    a, b = start - BEFORE_MIN * 60, start + (minutes + AFTER_MIN) * 60
    kq = [kalshi_quotes(series, t["ticker"], a, b) for t in kg["teams"]]
    if not all(kq):
        return None
    # Polymarket: team A's token. Minute prices if it's still kept, else 5-minute prices.
    tok = pg["tokens"][perm[0]]
    p1 = poly_prices(tok, a, b, 60)
    p5 = poly_prices(tok, a, b, 300) if not p1 else {}
    if not (p1 or p5):
        return None
    out = dict(event=kg["event"], slug=pg["slug"], start=start, date=kg["date"],
               names=[t["name"] for t in kg["teams"]], codes=[t["code"] for t in kg["teams"]],
               poly_names=[pg["names"][perm[0]], pg["names"][perm[1]]], won=0 if kg["teams"][0]["won"] else 1,
               poly_fee=pg["fee_rate"], kalshi=kq, poly1=p1, poly5=p5)
    return out


# ------------------------------------------------------------------ pull a league
def pull(lg, since):
    series, tag, label, _ = LEAGUES[lg]
    path = os.path.join(CACHE, lg + ".jsonl")
    done = set()
    if os.path.exists(path):
        for line in open(path):
            try:
                r = json.loads(line)
                if "err" not in r:              # failed downloads are retried on the next run
                    done.add(r["event"])
            except Exception:
                pass
    ks = kalshi_games(series, since)
    ps = poly_games(tag, since)
    by_date = {}
    for pg in ps.values():
        by_date.setdefault(pg["date"], []).append(pg)
    todo = []
    for ev, kg in ks.items():
        if ev in done:
            continue
        pg, perm = match(kg, by_date)
        if pg:
            todo.append((kg, pg, perm))
    log(f"{lg}: {len(ks)} Kalshi games, {len(ps)} Polymarket games, {len(todo)} new pairs to download")
    with open(path, "a") as f, ThreadPoolExecutor(6) as ex:
        def work(x):
            try:
                return x[0]["event"], game(lg, *x)
            except Exception as e:
                return x[0]["event"], {"err": repr(e)}
        for i, (ev, row) in enumerate(ex.map(work, todo)):
            row = row or {"skip": True}
            row["event"] = ev
            f.write(json.dumps(row, separators=(",", ":")) + "\n"); f.flush()
            if i % 100 == 0:
                log(f"{lg}: {i} of {len(todo)}")


# ------------------------------------------------------------------ build the browser files
# One character per half cent (0-200). "~" marks a missing value.
ALPHA = "".join(chr(c) for c in range(35, 127) if chr(c) not in "\\~") + "".join(chr(c) for c in range(161, 300))
assert len(ALPHA) >= 201 and '"' not in ALPHA


def enc(xs):
    return "".join("~" if x is None else ALPHA[max(0, min(200, round(x * 2)))] for x in xs)


def build_rows(rows, step):
    out = []
    for r in rows:
        poly = r["poly1"] if step == 60 else (r["poly5"] or r["poly1"])
        if not poly:
            continue
        poly = {int(k): v for k, v in poly.items()}
        kq = [{int(k): v for k, v in q.items()} for q in r["kalshi"]]
        t0 = r["start"] - BEFORE_MIN * 60
        last = max(max(poly), *(max(q) for q in kq))
        n = min(int((last - t0) // step) + 1, (BEFORE_MIN + 400) * 60 // step)
        if n < 10:
            continue
        side = []
        for q in kq:
            s = sample(q, t0, step, n)
            side.append(([None if v is None else v[0] for v in s], [None if v is None else v[1] for v in s]))
        p = sample(poly, t0, step, n)
        if sum(v is not None for v in p) < n / 2:
            continue
        out.append([r["start"], r["date"], r["names"][0], r["names"][1], r["codes"][0], r["codes"][1], r["won"],
                    r["poly_fee"], r["slug"], r["event"], enc(side[0][0]), enc(side[0][1]), enc(side[1][0]),
                    enc(side[1][1]), enc(p)])
    return sorted(out, key=lambda x: -x[0])


def build():
    os.makedirs(OUT, exist_ok=True)
    index = {}
    for lg, (series, tag, label, minutes) in LEAGUES.items():
        path = os.path.join(CACHE, lg + ".jsonl")
        if not os.path.exists(path):
            continue
        rows = {}
        for line in open(path):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if "kalshi" in r:
                rows[r["event"]] = r
        rows = list(rows.values())
        for step, tag2 in ((300, "5"), (60, "1")):
            out = build_rows(rows, step)
            if not out:
                continue
            name = f"xv{tag2}_{lg}"
            with open(os.path.join(OUT, name + ".js"), "w", encoding="utf-8") as f:
                f.write(f'(window.ARB_DATA=window.ARB_DATA||{{}})["{name}"]=')
                json.dump({"cols": ["start", "date", "A", "B", "codeA", "codeB", "won", "poly_fee", "slug", "event",
                                    "kAb", "kAa", "kBb", "kBa", "p"], "rows": out}, f, separators=(",", ":"), ensure_ascii=False)
                f.write(";\n")
            index.setdefault(lg, {"label": label, "series": series, "minutes": minutes})[f"n{tag2}"] = len(out)
            index[lg][f"first{tag2}"], index[lg][f"last{tag2}"] = out[-1][1], out[0][1]
            log(f"{name}: {len(out)} games")
    ipath, keep = os.path.join(OUT, "xv_index.js"), {}
    if os.path.exists(ipath):                    # keep the Polymarket US section (scripts/pull_crossvenue_us.py)
        text = open(ipath, encoding="utf-8").read()
        keep = {k: v for k, v in json.loads(text[text.index("=") + 1:].rstrip().rstrip(";")).items() if k == "us"}
    with open(ipath, "w", encoding="utf-8") as f:
        f.write("window.ARB_INDEX=")
        json.dump({"built": time.strftime("%Y-%m-%d"), "alphabet": ALPHA, "before_min": BEFORE_MIN, "leagues": index, **keep},
                  f, ensure_ascii=False)
        f.write(";\n")


if __name__ == "__main__":
    os.makedirs(CACHE, exist_ok=True)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    since = datetime.now(timezone.utc) - timedelta(days=80)
    for a in sys.argv[1:]:
        if a.startswith("--since="):
            since = datetime.fromisoformat(a.split("=", 1)[1]).replace(tzinfo=timezone.utc)
    if "--build" not in sys.argv:
        for lg in args or LEAGUES:
            pull(lg, since)
    build()
