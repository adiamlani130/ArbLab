"""Weather baskets built from resting bids (Kalshi), graded on trade prints.

Why it could work: in 339 of 343 weather events the six buckets' bids added to less than $1 at some point
(docs/LINKED-TESTS.md), and Kalshi charges makers nothing on these series. If a bid on every bucket fills, the set
costs the sum of the bids and pays exactly $1, with no fee.
Why it could fail: adverse selection. Bids fill when sellers come, and sellers come for the buckets that just became
less likely. The bucket that is going to win gets bought away from you, so you are left with the losers.

Rule (fixed before any trade print was read):
  * 10:00 ET on the day of the high (15:00 UTC), rest one YES bid on each of the six buckets, at the best bid
    (``join``) or one cent above it when that is still under the ask (``improve``).
  * Leave them until 18:00 ET (23:00 UTC), then cancel what has not filled. Filled legs are held to settlement.
  * ``hold``: do nothing else. ``complete``: after each fill, if the filled legs plus taker asks for the rest (with
    taker fees) cost under $1 at the next minute's quotes, buy the rest and stop.
A bucket nobody bids on gets a 1c bid; one that already offers at 1c is bought as taker at 10:00 (1c plus a 1c fee).
Fill: a trade print where a seller hit the bids (taker_side "no") strictly below a ``join`` price (the queue ahead of
us was gone) or at or below an ``improve`` price (ours was the best bid). Every event counts, complete or not.

    python -m arblab.maker_baskets --pull     # download the trade prints (cached)
    python -m arblab.maker_baskets
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
from datetime import datetime, timezone

import numpy as np

from . import linked_tests as lt

CITIES = ["weather", "weather_chi", "weather_mia", "weather_aus", "weather_lax", "weather_den", "weather_phil"]
TRADES = lt.CACHE / "weather_trades.json.gz"
SPLIT = datetime(2026, 11, 28, tzinfo=timezone.utc).timestamp()
API = "https://api.elections.kalshi.com/trade-api/v2"


def day_window(key: str) -> tuple[int, int]:
    """'26DEC20' -> (15:00 UTC, 23:00 UTC) on 2026-12-20."""
    d = datetime.strptime(key, "%y%b%d").replace(tzinfo=timezone.utc)
    t = int(d.timestamp())
    return t + 15 * 3600, t + 23 * 3600


def pull():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from arblab.scan.http import RateLimitedSession
    http = RateLimitedSession(rate_per_s=3.0, timeout=60)
    out = json.load(gzip.open(TRADES, "rt")) if TRADES.exists() else {}
    for fam in CITIES:
        for g in lt.groups(fam):
            t0, t1 = day_window(g.key)
            for c in g.contracts:
                if c.ticker in out:
                    continue
                rows, cur = [], None
                while True:
                    p = {"ticker": c.ticker, "min_ts": t0, "max_ts": t1, "limit": 1000}
                    if cur:
                        p["cursor"] = cur
                    d = http.get_json(API + "/markets/trades", p)
                    for t in d.get("trades", []):
                        ts = int(datetime.fromisoformat(t["created_time"].replace("Z", "+00:00")).timestamp())
                        rows.append([ts, float(t["yes_price_dollars"]), float(t.get("count_fp") or 0), t["taker_side"]])
                    cur = d.get("cursor")
                    if not cur or not d.get("trades"):
                        break
                out[c.ticker] = sorted(rows)
        with gzip.open(TRADES, "wt") as fh:
            json.dump(out, fh)
        print(fam, "done", len(out), flush=True)


def quote(g, t):
    i = int(np.searchsorted(g.ts, t, side="right")) - 1
    return (g.bid[i], g.ask[i]) if i >= 0 else (np.full(len(g.contracts), np.nan),) * 2


def prices(g, t, place):
    """Our six bid prices at time t, which buckets we buy as taker at once, and whether our bid is alone at the top."""
    bid, ask = quote(g, t)
    lone = np.isnan(bid)
    bid = np.where(lone, 0.0, bid)
    price = np.where(lone, 0.01, bid)
    if place == "improve":
        price = np.where(~lone & (bid + 0.01 < ask - 1e-9), bid + 0.01, price)
    taker = lone & (ask <= 0.01 + 1e-9)
    cost = np.where(taker, ask + lt.fee(np.nan_to_num(ask), 1), price)
    return bid, ask, price, lone, taker, float(np.nansum(cost))


def simulate(g, trades: dict, place: str, handle: str, trigger: float | None = None):
    """One event: dict with pnl (dollars per contract a leg), legs filled, complete flag. None if not tradable.
    trigger: instead of 10:00 sharp, wait for the first minute (10:00-18:00 ET) when the six bids, priced as above,
    cost at most 1 - trigger."""
    t0, t1 = day_window(g.key)
    if trigger is not None:
        start = None
        for t in g.ts[(g.ts >= t0) & (g.ts < t1)]:
            _, a, _, _, _, c = prices(g, int(t), place)
            if not np.isnan(a).any() and c <= 1 - trigger + 1e-9:
                start = int(t); break
        if start is None:
            return {"pnl": 0.0, "legs": 0, "complete": False, "taker_done": False, "entered": False}
        t0 = start
    bid, ask = quote(g, t0)
    if len(g.contracts) != 6 or not g.exhaustive or np.isnan(ask).any():
        return None
    # a bucket nobody bids on: rest at 1c (we are then the best bid), or, if it already offers at 1c, buy it as taker
    lone = np.isnan(bid)
    bid = np.where(lone, 0.0, bid)
    price = np.where(lone, 0.01, bid)
    if place == "improve":
        price = np.where(~lone & (bid + 0.01 < ask - 1e-9), bid + 0.01, price)
    best = lone | (price > bid + 1e-9)         # our bid is alone at the top
    held, fills = {}, []
    for j in range(6):
        if lone[j] and ask[j] <= 0.01 + 1e-9:
            held[j] = ask[j] + float(lt.fee(ask[j], 1))
    for j, c in enumerate(g.contracts):
        if j in held:
            continue
        for ts, p, _n, side in trades.get(c.ticker, []):
            if ts <= t0 or ts > t1 or side != "no":
                continue
            hit = p <= price[j] + 1e-9 if best[j] else p < price[j] - 1e-9
            if hit:
                fills.append((ts, j)); break
    fills.sort()
    for ts, j in fills:
        held[j] = price[j]
        if handle == "complete" and len(held) < 6:
            b1, a1 = quote(g, ts + 60)
            rest = [k for k in range(6) if k not in held]
            if not np.isnan(a1[rest]).any():
                cost = sum(held.values()) + sum(a1[k] + float(lt.fee(a1[k], 1)) for k in rest)
                if cost < 1:
                    return {"pnl": 1 - cost, "legs": len(held), "complete": True, "taker_done": True, "entered": True}
    won = sum(1.0 for j in held if g.contracts[j].result == "yes")
    return {"pnl": won - sum(held.values()), "legs": len(held), "complete": len(held) == 6, "taker_done": False,
            "gap": 1 - float(sum(held.get(j, price[j]) for j in range(6))), "entered": True}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pull", action="store_true")
    a = ap.parse_args(argv)
    if a.pull:
        pull()
    trades = json.load(gzip.open(TRADES, "rt"))
    groups = [g for f in CITIES for g in lt.groups(f)]
    print(f"{'start':>7} {'bids':>8} {'then':>9} {'half':>8} {'events':>6} {'cents/event':>11} {'95% range':>16} "
          f"{'all 6 filled':>12} {'legs filled':>11} {'gap at 10am':>11}")
    rng = np.random.default_rng(0)
    for trig in (None, 0.02):
     for place in ("join", "improve"):
        for handle in ("hold", "complete"):
            for half in ("first", "second", "both"):
                rs = []
                for g in groups:
                    t0, _ = day_window(g.key)
                    if half != "both" and ((t0 < SPLIT) != (half == "first")):
                        continue
                    r = simulate(g, trades, place, handle, trig)
                    if r:
                        rs.append(r)
                pn = np.array([r["pnl"] for r in rs])
                boot = pn[rng.integers(0, len(pn), (4000, len(pn)))].mean(axis=1)
                gaps = [r["gap"] for r in rs if "gap" in r]
                ent = [r for r in rs if r.get("entered", True)]
                print(f"{'10am' if trig is None else 'gap2c':>7} {place:>8} {handle:>9} {half:>8} {len(rs):>6} {100 * pn.mean():>+11.2f} "
                      f"{100 * np.quantile(boot, .025):>+7.2f} to {100 * np.quantile(boot, .975):>+6.2f} "
                      f"{np.mean([r['complete'] for r in ent]):>11.0%} {np.mean([r['legs'] for r in ent]):>11.1f} "
                      f"{100 * np.mean(gaps) if gaps else float('nan'):>+10.1f}c  entered {len(ent)}")


if __name__ == "__main__":
    main()
