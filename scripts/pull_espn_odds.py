"""Pull the sportsbook moneyline ESPN shows for each game (its "pickcenter": the opening and closing line of its
lead provider, DraftKings in 2026) for the leagues in the Arb lab's Polymarket US minute data.

    python scripts/pull_espn_odds.py --since 2025-12-30 --until 2026-12-27      # writes data/espn_odds/<league>.csv

The line ESPN calls "close" is the last one before the game started. It carries no timestamp, and the "open" line has
none either, so this data can say whether the book's price at the start knew more than Kalshi's, but not how long a
gap lasted. Public endpoint, no key. Re-runs skip games already in the file.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "espn_odds"
BASE = "https://site.api.espn.com/apis/site/v2/sports"
LEAGUES = {
    "nba": ("basketball/nba", ""),
    "nfl": ("football/nfl", ""),
    "nhl": ("hockey/nhl", ""),
    "ncaaf": ("football/college-football", "&groups=80"),
    "ncaab": ("basketball/mens-college-basketball", "&groups=50"),
}
COLS = ["event_id", "start", "home", "away", "home_abbr", "away_abbr", "home_won", "provider",
        "ml_home_open", "ml_away_open", "ml_home_close", "ml_away_close"]


def get(url: str, tries: int = 4):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-client"}),
                                        timeout=30) as r:
                return json.load(r)
        except Exception:
            if k == tries - 1:
                return None
            time.sleep(2 * (k + 1))


def american(s):
    try:
        return float(str(s).replace("+", ""))
    except (TypeError, ValueError):
        return None


def games_on(league: str, day: dt.date) -> list[dict]:
    path, extra = LEAGUES[league]
    d = get(f"{BASE}/{path}/scoreboard?dates={day:%Y%m%d}&limit=500{extra}") or {}
    out = []
    for e in d.get("events", []):
        c = e["competitions"][0]
        if c.get("status", {}).get("type", {}).get("name") != "STATUS_FINAL":
            continue
        t = {x["homeAway"]: x for x in c["competitors"]}
        if set(t) != {"home", "away"}:
            continue
        out.append(dict(event_id=e["id"], start=e["date"], home=t["home"]["team"].get("location", ""),
                        away=t["away"]["team"].get("location", ""), home_abbr=t["home"]["team"].get("abbreviation"),
                        away_abbr=t["away"]["team"].get("abbreviation"), home_won=int(bool(t["home"].get("winner")))))
    return out


def add_odds(league: str, g: dict) -> dict:
    d = get(f"{BASE}/{LEAGUES[league][0]}/summary?event={g['event_id']}") or {}
    for p in d.get("pickcenter", []):
        ml = p.get("moneyline") or {}
        h, a = ml.get("home", {}), ml.get("away", {})
        hc, ac = american(h.get("close", {}).get("odds")), american(a.get("close", {}).get("odds"))
        if hc is None or ac is None:
            continue
        return dict(g, provider=p["provider"]["name"], ml_home_close=hc, ml_away_close=ac,
                    ml_home_open=american(h.get("open", {}).get("odds")),
                    ml_away_open=american(a.get("open", {}).get("odds")))
    return dict(g, provider="")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-12-30")
    ap.add_argument("--until", default=str(dt.date.today() - dt.timedelta(days=1)))
    ap.add_argument("--leagues", default=",".join(LEAGUES))
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    d0, d1 = dt.date.fromisoformat(a.since), dt.date.fromisoformat(a.until)
    days = [d0 + dt.timedelta(n) for n in range((d1 - d0).days + 1)]
    for lg in a.leagues.split(","):
        path = OUT / f"{lg}.csv"
        have = {r["event_id"] for r in csv.DictReader(path.open())} if path.exists() else set()
        with ThreadPoolExecutor(a.workers) as ex:
            games = [g for day in ex.map(lambda d: games_on(lg, d), days) for g in day if g["event_id"] not in have]
            new = list(ex.map(lambda g: add_odds(lg, g), games))
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, COLS)
            if not have:
                w.writeheader()
            w.writerows(new)
        print(f"{lg}: {len(new)} new games, {sum(1 for g in new if g['provider'])} with a moneyline -> {path}")


if __name__ == "__main__":
    main()
