"""Ladder arbitrage: are Kalshi's "above X" (and "below X") rungs on one event priced consistently?

For L < H, "above L" must be worth at least "above H". If at some hour YES on L costs less than YES on H can be sold
for, buy YES on L and NO on H: the pair pays at least $1 whatever happens (and $2 if the value lands in between).
That is a locked-in profit if   ask(L) + (100 - bid(H)) + fees < 100.   For "below X" ladders the roles swap.

Timing (no look-ahead): a gap is spotted on one hour's closing quotes and traded on the NEXT hour's closing quotes,
and it only counts if it is still a lock then. Fees are Kalshi's taker fee on 100 contracts per leg. Every lock is
also checked against the real results: the pair must have paid at least $1.

    python scripts/pull_ladders.py && python analysis/ladders.py
"""
import glob, json, os, sys
from collections import Counter, defaultdict
sys.path.insert(0, os.path.dirname(__file__))
import engine as E

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LC = os.path.join(ROOT, "data", "ladder_cache")
N = 100     # contracts per leg

def cost(buy_yes_ask, sell_bid):
    """Dollars for N pairs: buy YES at ask on the lower-bound rung, buy NO (= 100 - YES bid) on the other, plus fees."""
    a, b = buy_yes_ask / 100, (100 - sell_bid) / 100
    return N * (a + b) + E.fee(a, N) + E.fee(b, N)

def lock_pairs(rungs, q, t):
    """Locked pairs at hour t: (low-side ticker, high-side ticker, profit in $ per N pairs)."""
    out = []
    for i, lo in enumerate(rungs):
        for hi in rungs[i + 1:]:
            if hi["strike"] == lo["strike"]: continue
            # "above": YES on the lower strike is the bigger event. "below": YES on the higher strike is.
            big, small = (lo, hi) if lo["dir"] == "up" else (hi, lo)
            A, B = q[big["ticker"]].get(t), q[small["ticker"]].get(t)
            if not A or not B or A[1] is None or B[0] is None or A[0] is None or B[1] is None: continue
            if not (0 < A[1] - A[0] <= 20 and 0 < B[1] - B[0] <= 20): continue     # two-sided books only
            p = N - cost(A[1], B[0])
            if p > 0: out.append((big["ticker"], small["ticker"], round(p, 2), big, small))
    return out

def main():
    idx = json.load(open(os.path.join(LC, "index.json")))
    res = dict(ladders=0, rungs=0, hours=0, pair_hours=0, gross_gap=Counter(), spotted=0, executable=0, events_with_lock=0, profit=[], bad_payoff=0,
               by_series=Counter(), by_cat=Counter(), examples=[])
    for l in idx:
        path = os.path.join(LC, (l["event"] + "_" + l["dir"]).replace("/", "~") + ".json")
        if not os.path.exists(path): continue
        raw = json.load(open(path))
        rungs = [dict(r, dir=l["dir"]) for r in l["rungs"] if raw.get(r["ticker"])]
        if len(rungs) < 3: continue
        res["ladders"] += 1; res["rungs"] += len(rungs)
        q = {r["ticker"]: {t: (b, a) for t, b, a in raw[r["ticker"]]} for r in rungs}
        hours = sorted({t for r in rungs for t in q[r["ticker"]]})
        res["hours"] += len(hours)
        for t in hours:                                  # how close did any pair come, before fees?
            for i, lo in enumerate(rungs):
                for hi in rungs[i + 1:]:
                    if hi["strike"] == lo["strike"]: continue
                    big, small = (lo, hi) if lo["dir"] == "up" else (hi, lo)
                    A, B = q[big["ticker"]].get(t), q[small["ticker"]].get(t)
                    if not A or not B or None in A or None in B or not (0 < A[1] - A[0] <= 20 and 0 < B[1] - B[0] <= 20): continue
                    g = B[0] - A[1]                      # > 0: the smaller event bids above the bigger one's ask
                    res["pair_hours"] += 1; res["gross_gap"][max(-5, min(5, g))] += 1
        got = False
        for h0, h1 in zip(hours, hours[1:]):
            if h1 - h0 > 3600: continue                                  # next hour's quotes must exist
            seen = lock_pairs(rungs, q, h0)
            if not seen: continue
            res["spotted"] += len(seen)
            still = {(a, b): (p, x, y) for a, b, p, x, y in lock_pairs(rungs, q, h1)}
            for a, b, _, _, _ in seen:
                if (a, b) not in still: continue
                p, big, small = still[(a, b)]
                pays = (big["result"] == "yes") + (small["result"] == "no")      # YES on the big event + NO on the small
                if pays < 1: res["bad_payoff"] += 1
                res["executable"] += 1; res["profit"].append(p); got = True
                res["by_series"][l["series"]] += 1; res["by_cat"][l["cat"]] += 1
                if len(res["examples"]) < 25:
                    res["examples"].append(dict(event=l["event"], buy_yes=a, buy_no=b, hour=h1, profit=p, paid=pays))
        res["events_with_lock"] += got
    pr = sorted(res["profit"])
    res["profit_summary"] = dict(n=len(pr), median=pr[len(pr) // 2] if pr else None, total=round(sum(pr), 2),
                                 over_1=sum(p >= 1 for p in pr), over_5=sum(p >= 5 for p in pr))
    res["by_series"] = res["by_series"].most_common(15); res["by_cat"] = res["by_cat"].most_common()
    del res["profit"]
    res["gross_gap"] = {str(k): v for k, v in sorted(res["gross_gap"].items())}      # cents; -5 means -5 or less
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, "results", "ladders.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "examples"}, indent=1))
    for e in res["examples"][:10]: print(e)

if __name__ == "__main__":
    main()
