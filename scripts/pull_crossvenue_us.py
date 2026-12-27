"""Pull the same games from Kalshi and Polymarket US, side by side, for the Arb lab (app/arb.html).

    python scripts/pull_crossvenue_us.py                   # nba nhl nfl ncaab ncaaf since --since (resumable)
    python scripts/pull_crossvenue_us.py nba nhl           # just some leagues
    python scripts/pull_crossvenue_us.py --since=2026-06-01
    python scripts/pull_crossvenue_us.py --build           # rebuild app/data/xvus*_*.js from the cache only

This is the US twin of scripts/pull_crossvenue.py, which pairs Kalshi with the *international* Polymarket. That
history is only a last-trade price, so the Arb lab has to guess Polymarket's spread. Polymarket US is the site you
can actually trade from the US, and its public price history (gateway.polymarket.us /v1/price-history, no key)
is book-derived: for each market, about once a minute,
  * longPrice  = the best ask of the market's "long" team (normally from the book's best ask),
  * shortPrice = the best ask of the other team (one minus the long team's best bid).
So for every game this saves the real best bid and ask on Polymarket US next to Kalshi's best bid and ask on both
team markets, on one time grid that starts an hour before the scheduled start. It has no sizes: nothing says how
many contracts sat at those prices. A one-minute view also can't see gaps that open and close within a minute;
the trading program's live recordings (arb record) are the place to check those.

Polymarket US launched game markets in late 2025; games from about January 2026 on have usable books.

Matching reuses scripts/pull_crossvenue.py: date, team codes and names, and both venues must agree on the winner.
Polymarket US's winner is read from the end of its price history (the long side goes to 1 or 0).

Raw downloads are cached in data/xvus_cache/ (git-ignored). Output: app/data/xvus{1,5}_<league>.js and an "us"
section in app/data/xv_index.js, which the Arb lab offers as "Polymarket US".
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pull_crossvenue as xv  # noqa: E402  (Kalshi listing, matching, sampling and encoding are shared)

GATEWAY = "https://gateway.polymarket.us"
ROOT = xv.ROOT
CACHE = os.path.join(ROOT, "data", "xvus_cache")
OUT = xv.OUT
# Arb lab league -> the league code in Polymarket US slugs (aec-<code>-<a>-<b>-<date>)
US_CODE = {"nba": "nba", "nhl": "nhl", "nfl": "nfl", "ncaab": "cbb", "ncaaf": "cfb"}
SLUG = re.compile(r"^aec-([a-z0-9]+)-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})(?:-v\d+)?$")
PU = xv.Http(8.0)          # public limit is 20 requests/second/IP; stay well under it
log = xv.log


# ------------------------------------------------------------------ Kalshi listings, including its archive
def kalshi_games(series, since):
    """Settled Kalshi games since `since`, from the live market list (pull_crossvenue.kalshi_games) and from Kalshi's
    historical archive, where markets move a few weeks after they settle. The archive ignores date filters, so it is
    paged whole and filtered here."""
    out = xv.kalshi_games(series, since)
    raw, cur = {}, None
    while True:
        r = xv.K.get(f"{xv.KALSHI}/historical/markets", series_ticker=series, limit=1000, cursor=cur)
        for m in r.get("markets", []):
            if m.get("result") not in ("yes", "no") or (xv.ts(m.get("close_time")) or 0) < since.timestamp():
                continue
            ev = m["event_ticker"]
            mt = re.match(r"(\d{2})([A-Z]{3})(\d{2})(\d{4})?([A-Z0-9]+)$", ev.split("-", 1)[1])
            if not mt or ev in out:
                continue
            yy, mon, dd = mt.group(1), mt.group(2), mt.group(3)
            g = raw.setdefault(ev, dict(event=ev, date=f"20{yy}-{xv.MON.index(mon) + 1:02d}-{dd}", order=mt.group(5), teams=[]))
            g["teams"].append(dict(code=m["ticker"].rsplit("-", 1)[1], name=m.get("yes_sub_title") or "",
                                   ticker=m["ticker"], won=m["result"] == "yes"))
        cur = r.get("cursor")
        if not cur or not r.get("markets"):
            break
    out.update({ev: g for ev, g in raw.items() if len(g["teams"]) == 2 and sum(t["won"] for t in g["teams"]) == 1})
    return out


# ------------------------------------------------------------------ Polymarket US listings
def us_markets(refresh: bool = False) -> list[dict]:
    """Every closed Polymarket US moneyline market, cached in data/xvus_cache/markets.json."""
    path = os.path.join(CACHE, "markets.json")
    if os.path.exists(path) and not refresh and time.time() - os.path.getmtime(path) < 6 * 3600:
        return json.load(open(path))
    out, page = [], 500
    for n in range(1000):
        batch = PU.get(f"{GATEWAY}/v1/markets", closed="true", marketTypes="moneyline", limit=page, offset=n * page)
        batch = batch.get("markets") or []
        for m in batch:
            sides = m.get("marketSides") or []
            mt = SLUG.match(m.get("slug", ""))
            if len(sides) != 2 or not mt or mt.group(1) not in US_CODE.values():
                continue                       # keep the game markets of the leagues above (the list is mostly tennis)
            out.append(dict(slug=m["slug"], start=xv.ts(m.get("gameStartTime")),
                            sides=[dict(long=bool(s.get("long")), code=(s.get("team") or {}).get("abbreviation") or "",
                                        # the team's full name ("Golden State Warriors"): Kalshi names teams by
                                        # place ("Golden State"), the side's description by nickname ("Warriors")
                                        name=(s.get("team") or {}).get("name") or s.get("description") or "")
                                   for s in sides]))
        if not batch:              # pages are sometimes one short, so only an empty page ends the list
            break
    json.dump(out, open(path, "w"))
    return out


def us_games(markets: list[dict], lg: str, since: datetime) -> dict:
    """slug -> game, in the shape pull_crossvenue.match() expects. Outcome 0 is always the long team.
    The winner is unknown until the price history is read, so both are tried there (see game())."""
    code, out = US_CODE[lg], {}
    for m in markets:
        mt = SLUG.match(m["slug"])
        if not mt or mt.group(1) != code or not m["start"] or m["start"] < since.timestamp():
            continue
        long_side = [s for s in m["sides"] if s["long"]]
        short_side = [s for s in m["sides"] if not s["long"]]
        if len(long_side) != 1 or len(short_side) != 1:
            continue
        sides = long_side + short_side
        out[m["slug"]] = dict(slug=m["slug"], date=mt.group(4), codes=[s["code"].lower() for s in sides],
                              names=[s["name"] for s in sides], start=m["start"], winner=None, fee_rate=0.0)
    return out


def us_history(slug: str, a: int, b: int) -> list[dict]:
    """Book-derived display prices, about one a minute, for at most 24 hours."""
    r = PU.get(f"{GATEWAY}/v1/price-history", symbol=slug, fidelity=1,
               **{"timestamp.startTimestamp": a, "timestamp.endTimestamp": min(b, a + 24 * 3600)})
    return r.get("history") or []


def winner_from(history: list[dict]):
    """0 if the long team won, 1 if the other did, None if the history doesn't settle it."""
    for h in reversed(history):
        lp = h.get("longPrice")
        if lp is None:
            continue
        lp = float(lp)
        return 0 if lp >= 0.97 else 1 if lp <= 0.03 else None
    return None


def team_quotes(history: list[dict], outcome: int) -> dict:
    """timestamp -> [bid, ask] in cents for one Polymarket US outcome (0 = long team, 1 = the other).
    The long team's ask is longPrice and its bid is 1 - shortPrice; the other team's are the mirror image."""
    out = {}
    for h in history:
        lp, sp = h.get("longPrice"), h.get("shortPrice")
        if lp is None or sp is None:
            continue
        lp, sp = float(lp) * 100, float(sp) * 100
        bid, ask = (100 - sp, lp) if outcome == 0 else (100 - lp, sp)
        out[int(h["timestamp"])] = [round(bid, 1), round(ask, 1)]
    return out


# Kalshi team code -> Polymarket US's, where they differ other than by length (gs / GSW is handled in score())
ALIAS = {"phx": "pho", "vgk": "veg", "mtl": "mon", "nsh": "nas", "wsh": "was"}


def score(kcode, kname, pcode, pname):
    """pull_crossvenue's name/code score, plus credit for codes that are the same team written differently:
    Polymarket US abbreviates some teams shorter (gs / GSW, sa / SAS, ny / NYK) or otherwise (ALIAS). Polymarket US
    names some leagues' teams by nickname only ("Devils"), which shares nothing with Kalshi's "New Jersey", so the
    codes carry most of the match there."""
    k, p = ALIAS.get(kcode.lower(), kcode.lower()), (pcode or "").lower()
    s = xv.score(k, kname, p, pname)
    if k != p and len(p) >= 2 and (k.startswith(p) or p.startswith(k)):
        s += 0.75
    return s


def match(kg, polys_by_date):
    """pull_crossvenue.match() with the score above: the game, and which Polymarket US outcome is each Kalshi team."""
    best = (0.0, None, None)
    day = datetime.strptime(kg["date"], "%Y-%m-%d")
    for d in (day, day - timedelta(days=1), day + timedelta(days=1)):
        for pg in polys_by_date.get(d.strftime("%Y-%m-%d"), []):
            for perm in ((0, 1), (1, 0)):
                s = sum(score(kg["teams"][i]["code"], kg["teams"][i]["name"], pg["codes"][perm[i]], pg["names"][perm[i]])
                        for i in range(2))
                if all(ALIAS.get(kg["teams"][i]["code"].lower(), kg["teams"][i]["code"].lower()) == pg["codes"][perm[i]]
                       for i in range(2)):
                    s += 1                           # both codes agree: the same game unless the date is off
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


# ------------------------------------------------------------------ one game
def game(lg, kg, pg, perm, history):
    series, _, _, minutes = xv.LEAGUES[lg]
    start = pg["start"]
    a, b = start - xv.BEFORE_MIN * 60, start + (minutes + xv.AFTER_MIN) * 60
    kq = [xv.kalshi_quotes(series, t["ticker"], a, b) for t in kg["teams"]]
    if not all(kq):
        return None
    pq = team_quotes(history, perm[0])        # Kalshi team A's Polymarket US outcome
    if not pq:
        return None
    return dict(event=kg["event"], slug=pg["slug"], start=start, date=kg["date"],
                names=[t["name"] for t in kg["teams"]], codes=[t["code"] for t in kg["teams"]],
                poly_names=[pg["names"][perm[0]], pg["names"][perm[1]]], won=0 if kg["teams"][0]["won"] else 1,
                poly_fee=0.0, kalshi=kq, polyus=pq)


def pull(lg, since, markets):
    series, _, _, minutes = xv.LEAGUES[lg]
    path = os.path.join(CACHE, lg + ".jsonl")
    done = set()
    if os.path.exists(path):
        for line in open(path):
            try:
                r = json.loads(line)
                if "err" not in r:
                    done.add(r["event"])
            except Exception:
                pass
    ks = kalshi_games(series, since)
    ps = us_games(markets, lg, since)
    by_date = {}
    for pg in ps.values():
        by_date.setdefault(pg["date"], []).append(pg)
    log(f"{lg}: {len(ks)} settled Kalshi games, {len(ps)} closed Polymarket US games")

    hist_cache = {}

    def history(pg):
        if pg["slug"] not in hist_cache:
            a = pg["start"] - xv.BEFORE_MIN * 60
            hist_cache[pg["slug"]] = us_history(pg["slug"], a, pg["start"] + (minutes + xv.AFTER_MIN) * 60)
        return hist_cache[pg["slug"]]

    def work(kg):
        try:
            # match() needs the winner; read it from the history of each candidate game on the day.
            day = datetime.strptime(kg["date"], "%Y-%m-%d")
            cands = {}
            for d in (day, day - timedelta(days=1), day + timedelta(days=1)):
                for pg in by_date.get(d.strftime("%Y-%m-%d"), []):
                    cands[pg["slug"]] = pg
            # cheap pre-filter on codes/names before downloading any history
            scored = []
            for pg in cands.values():
                s = max(sum(score(kg["teams"][i]["code"], kg["teams"][i]["name"], pg["codes"][p[i]], pg["names"][p[i]])
                            for i in range(2)) for p in ((0, 1), (1, 0)))
                if s >= 2.0:
                    scored.append(pg)
            for pg in scored:
                if pg["winner"] is None:
                    pg["winner"] = winner_from(history(pg))
            known = {}
            for p in scored:
                if p["winner"] is not None:
                    known.setdefault(p["date"], []).append(p)
            pick, perm = match(kg, known)
            if not pick:
                return kg["event"], {"skip": True}
            return kg["event"], game(lg, kg, pick, perm, history(pick)) or {"skip": True}
        except Exception as e:
            return kg["event"], {"err": repr(e)}

    todo = [kg for ev, kg in ks.items() if ev not in done]
    log(f"{lg}: {len(todo)} Kalshi games to check")
    with open(path, "a") as f, ThreadPoolExecutor(6) as ex:
        for i, (ev, row) in enumerate(ex.map(work, todo)):
            row["event"] = ev
            f.write(json.dumps(row, separators=(",", ":")) + "\n"); f.flush()
            if i % 100 == 0:
                log(f"{lg}: {i} of {len(todo)}")


# ------------------------------------------------------------------ build the browser files
COLS = ["start", "date", "A", "B", "codeA", "codeB", "won", "poly_fee", "slug", "event",
        "kAb", "kAa", "kBb", "kBa", "p", "pb", "pa"]


# Polymarket US stamps each price-history point at the start of its minute; Kalshi's candles are stamped at the end.
# Matched against Kalshi, a Polymarket US point lines up with the Kalshi candle one minute later (docs/HEDGE-TESTS.md),
# so without this shift the grid shows Polymarket a minute early: a peek at the future that fakes gaps.
POLY_US_CLOCK_S = 60


def build_rows(rows, step):
    out = []
    for r in rows:
        pq = {int(k) + POLY_US_CLOCK_S: v for k, v in r["polyus"].items()}
        kq = [{int(k): v for k, v in q.items()} for q in r["kalshi"]]
        if not pq or not all(kq):
            continue
        t0 = r["start"] - xv.BEFORE_MIN * 60
        last = max(max(pq), *(max(q) for q in kq))
        n = min(int((last - t0) // step) + 1, (xv.BEFORE_MIN + 400) * 60 // step)
        if n < 10:
            continue
        side = []
        for q in kq:
            s = xv.sample(q, t0, step, n)
            side.append(([None if v is None else v[0] for v in s], [None if v is None else v[1] for v in s]))
        ps = xv.sample(pq, t0, step, n)
        pb = [None if v is None else v[0] for v in ps]
        pa = [None if v is None else v[1] for v in ps]
        # a book with nothing on one side shows as 0 / 100; treat that as "no quote", like Kalshi's
        live = [b is not None and a is not None and 0 < b <= a < 100 for b, a in zip(pb, pa)]
        if sum(live) < n / 2:
            continue
        pb = [b if ok else None for b, ok in zip(pb, live)]
        pa = [a if ok else None for a, ok in zip(pa, live)]
        mid = [None if b is None else (b + a) / 2 for b, a in zip(pb, pa)]
        out.append([r["start"], r["date"], r["names"][0], r["names"][1], r["codes"][0], r["codes"][1], r["won"],
                    r["poly_fee"], r["slug"], r["event"], xv.enc(side[0][0]), xv.enc(side[0][1]), xv.enc(side[1][0]),
                    xv.enc(side[1][1]), xv.enc(mid), xv.enc(pb), xv.enc(pa)])
    return sorted(out, key=lambda x: -x[0])


def build():
    os.makedirs(OUT, exist_ok=True)
    us = {}
    for lg, (series, tag, label, minutes) in xv.LEAGUES.items():
        path = os.path.join(CACHE, lg + ".jsonl")
        if not os.path.exists(path):
            continue
        rows = {}
        for line in open(path):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if "polyus" in r:
                rows[r["event"]] = r
        for step, tag2 in ((300, "5"), (60, "1")):
            out = build_rows(list(rows.values()), step)
            if not out:
                continue
            name = f"xvus{tag2}_{lg}"
            with open(os.path.join(OUT, name + ".js"), "w", encoding="utf-8") as f:
                f.write(f'(window.ARB_DATA=window.ARB_DATA||{{}})["{name}"]=')
                json.dump({"cols": COLS, "rows": out}, f, separators=(",", ":"), ensure_ascii=False)
                f.write(";\n")
            us.setdefault(lg, {"label": label, "series": series, "minutes": minutes})[f"n{tag2}"] = len(out)
            us[lg][f"first{tag2}"], us[lg][f"last{tag2}"] = out[-1][1], out[0][1]
            log(f"{name}: {len(out)} games")
    # add (or replace) the "us" section of the shared index without touching the international one
    ipath = os.path.join(OUT, "xv_index.js")
    text = open(ipath, encoding="utf-8").read()
    idx = json.loads(text[text.index("=") + 1:].rstrip().rstrip(";"))
    idx["us"] = {"built": time.strftime("%Y-%m-%d"), "poly_clock_s": POLY_US_CLOCK_S, "leagues": us}
    with open(ipath, "w", encoding="utf-8") as f:
        f.write("window.ARB_INDEX=")
        json.dump(idx, f, ensure_ascii=False)
        f.write(";\n")


if __name__ == "__main__":
    os.makedirs(CACHE, exist_ok=True)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for a in sys.argv[1:]:
        if a.startswith("--since="):
            since = datetime.fromisoformat(a.split("=", 1)[1]).replace(tzinfo=timezone.utc)
    if "--build" not in sys.argv:
        markets = us_markets(refresh="--refresh" in sys.argv)
        log(f"Polymarket US: {len(markets)} closed moneyline markets")
        for lg in args or US_CODE:
            pull(lg, since, markets)
    build()
