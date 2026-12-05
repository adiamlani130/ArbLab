"""Pull settled Kalshi threshold ladders ("above X" / "below X" rungs on one event) with hourly bid and ask for the
last days of trading, for the ladder-consistency test (analysis/ladders.py). No API key needed. Cached and resumable.

    python scripts/pull_ladders.py          # about 20-30 minutes

A ladder is an event with 3+ markets of strike_type greater/greater_or_equal (or less/less_or_equal) and a numeric
strike. Every series in the categories where numeric ladders live is listed, then events are sampled at random (seed 5, at most PER_SERIES per series), never
by volume or result, so the sample is not tilted toward surprising outcomes.
"""
import json, os, random, sys
from concurrent.futures import ThreadPoolExecutor
import pull_universe as U

OUT = os.path.join(U.ROOT, "data", "ladder_cache")
UP, DOWN = {"greater", "greater_or_equal"}, {"less", "less_or_equal"}
PER_SERIES, MAX_EVENTS, DAYS = 3, 700, 5
CATS = {"Economics", "Financials", "Crypto", "Commodities", "Climate and Weather", "Science and Technology",
        "Companies", "Health", "Transportation", "World", "Social"}      # where numeric ladders live

def series_ladders(x):
    r = U.get("/markets", series_ticker=x["ticker"], status="settled", limit=200)       # newest 200 settled: plenty of events
    ev = {}
    for m in r.get("markets", []):
        st = m.get("strike_type")
        k = m.get("floor_strike") if st in UP else m.get("cap_strike") if st in DOWN else None
        if k is None or m.get("result") not in ("yes", "no"): continue
        ev.setdefault((m["event_ticker"], "up" if st in UP else "down"), []).append(
            dict(ticker=m["ticker"], strike=float(k), st=st, result=m["result"], open=m["open_time"], close=m["close_time"]))
    return [dict(series=x["ticker"], cat=x["category"], freq=x.get("frequency"), event=e, dir=d, rungs=sorted(v, key=lambda r: r["strike"]))
            for (e, d), v in ev.items() if len({r["strike"] for r in v}) >= 3]

def hourly(series, tk, a, b):
    for path in (f"/series/{series}/markets/{tk}/candlesticks", f"/historical/markets/{tk}/candlesticks"):
        got = U.get(path, start_ts=a, end_ts=b, period_interval=60).get("candlesticks") or []
        if got: break
    f = lambda c, k: (lambda v: None if v is None else round(float(v) * 100))((c.get(k) or {}).get("close_dollars", (c.get(k) or {}).get("close")))
    return [[c["end_period_ts"], f(c, "yes_bid"), f(c, "yes_ask")] for c in sorted(got, key=lambda c: c["end_period_ts"])]

def main():
    os.makedirs(OUT, exist_ok=True)
    idx_path = os.path.join(OUT, "index.json")
    if os.path.exists(idx_path):
        idx = json.load(open(idx_path))
    else:
        S = [s for s in U.series_list() if s["category"] in CATS]
        part = os.path.join(OUT, "listing.jsonl")                  # resumable: one line per series listed
        done = {json.loads(l)["s"]: json.loads(l)["l"] for l in open(part)} if os.path.exists(part) else {}
        U.log(len(S), "series to list,", len(done), "already done")
        todo = [x for x in S if x["ticker"] not in done]
        with open(part, "a") as f, ThreadPoolExecutor(8) as ex:
            for x, ls in zip(todo, ex.map(series_ladders, todo)):
                done[x["ticker"]] = ls; f.write(json.dumps(dict(s=x["ticker"], l=ls)) + "\n"); f.flush()
        lad = [l for x in S for l in done.get(x["ticker"], [])]
        U.log(len(lad), "settled ladders found")
        rnd = random.Random(5); rnd.shuffle(lad)
        per, idx = {}, []
        for l in lad:
            if per.get(l["series"], 0) >= PER_SERIES: continue
            per[l["series"]] = per.get(l["series"], 0) + 1; idx.append(l)
        idx = idx[:MAX_EVENTS]
        json.dump(idx, open(idx_path, "w"))
    U.log(len(idx), "ladders sampled from", len({l["series"] for l in idx}), "series")
    def one(l):
        path = os.path.join(OUT, U.fname(l["event"] + "_" + l["dir"]) + ".json")
        if os.path.exists(path): return
        b = max(U.ts(r["close"]) for r in l["rungs"])
        q = {r["ticker"]: hourly(l["series"], r["ticker"], max(U.ts(r["open"]), b - DAYS * 86400), b + 3600) for r in l["rungs"]}
        json.dump(q, open(path, "w"))
    with ThreadPoolExecutor(8) as ex: list(ex.map(one, idx))
    U.log("done")

if __name__ == "__main__":
    main()
