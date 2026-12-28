"""Calendar spreads on Polymarket "by <date>" ladders (international site; data from scripts/pull_poly_ladders.py).

Two rungs of one ladder: the front ("by Jan 15", price f) and the back ("by Jan 31", price b). Buying NO on the front
and YES on the back costs (1 - f) + b and pays:

    happens before Jan 15      NO front 0 + YES back 1 = $1
    happens Jan 15 - Jan 31    NO front 1 + YES back 1 = $2
    never happens              NO front 1 + YES back 0 = $1

So it always returns at least $1 and gets a second dollar only if the event lands in the window between the two
deadlines. It is a bet that the window is underpriced: the profit is 1[in window] - (b - f) - costs. When f > b the
cost is under $1 and it is a lock (the daily scan checks that case on live books).

Why the window could be cheap (fixed before any data was read): planned things tend to slip rather than die
(Kahneman and Tversky's planning fallacy; Buehler, Griffin & Ross 1994). A crowd that is too hopeful about the front
deadline and slow to move probability to the next one leaves the window too cheap. The other reading of the same bias
is that both rungs are too high, which would make the spread lose and plain NO on the front win. We test both:

    calendar   NO front + YES back, D days before the front deadline (D = 7 is the main test; 3 and 14 shown)
    no_front   NO front alone, same moment

Costs: 1c half spread on each leg (2c with --stress) plus the market's own taker fee. Prices are Polymarket's hourly
history (not the order book), the last value at or before the signal hour and no older than two days.
Split: rungs whose front deadline is before 2026-10-01 are the find half, the rest the confirm half. Event-clustered
bootstrap, Holm across the six variants.

    python -m arblab.calendar_tests
"""
from __future__ import annotations

import argparse
import gzip
import json
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

CACHE = Path(__file__).resolve().parents[1] / "data" / "linked_cache"
SPLIT = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
DAYS = (7, 3, 14)


def price_at(hist: list[list], t: float, max_age: float = 2 * 86400) -> float | None:
    ts = [h[0] for h in hist]
    i = bisect_right(ts, t) - 1
    if i < 0 or t - ts[i] > max_age:
        return None
    return float(hist[i][1])


def pairs(ladders: list[dict], days: int, half: float):
    """One row per consecutive rung pair with prices at the signal time."""
    rows = []
    for L in ladders:
        rs = L["rungs"]
        for f, b in zip(rs, rs[1:]):
            if f["result"] not in ("yes", "no") or b["result"] not in ("yes", "no"):
                continue
            if not f.get("history") or not b.get("history"):
                continue
            t = f["deadline"] - days * 86400
            pf, pb = price_at(f["history"], t), price_at(b["history"], t)
            if pf is None or pb is None or not (0.02 <= pf <= 0.95) or not (0.02 <= pb <= 0.98):
                continue
            fee_f = f["fee_rate"] * pf * (1 - pf)
            fee_b = b["fee_rate"] * pb * (1 - pb)
            no_cost = 1 - pf + half + fee_f
            yes_cost = pb + half + fee_b
            pay_no = 1.0 if f["result"] == "no" else 0.0
            pay_yes = 1.0 if b["result"] == "yes" else 0.0
            rows.append({"event": L["slug"], "title": L["title"], "front": f["label"], "back": b["label"],
                         "deadline": f["deadline"], "pf": pf, "pb": pb, "window_price": pb - pf,
                         "in_window": f["result"] == "no" and b["result"] == "yes",
                         "broken": f["result"] == "yes" and b["result"] == "no",
                         "calendar": pay_no + pay_yes - no_cost - yes_cost, "no_front": pay_no - no_cost,
                         "lock": pf > pb + 2 * half + fee_f + fee_b})
    return rows


def cluster_stats(rows: list[dict], key: str, n_boot: int = 2000, seed: int = 0) -> dict:
    by = defaultdict(list)
    for r in rows:
        by[r["event"]].append(r[key])
    if not by:
        return {"n": 0, "events": 0, "mean_c": float("nan"), "lo_c": float("nan"), "hi_c": float("nan"), "p": 1.0}
    ev = list(by.values())
    sums = np.array([sum(v) for v in ev]); cnts = np.array([len(v) for v in ev])
    mean = sums.sum() / cnts.sum()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(ev), size=(n_boot, len(ev)))
    boot = sums[idx].sum(axis=1) / cnts[idx].sum(axis=1)
    p = 2 * min((boot <= 0).mean(), (boot >= 0).mean())
    return {"n": int(cnts.sum()), "events": len(ev), "mean_c": 100 * mean, "lo_c": 100 * np.quantile(boot, 0.025),
            "hi_c": 100 * np.quantile(boot, 0.975), "p": max(p, 1 / n_boot)}


def holm(ps):
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    out, m, run = [0.0] * len(ps), len(ps), 0.0
    for k, i in enumerate(order):
        run = max(run, min(1.0, (m - k) * ps[i]))
        out[i] = run
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stress", action="store_true", help="2c half spread instead of 1c")
    a = ap.parse_args(argv)
    with gzip.open(CACHE / "poly_ladders.json.gz", "rt") as fh:
        lad = json.load(fh)["ladders"]
    half = 0.02 if a.stress else 0.01
    res = []
    for d in DAYS:
        rows = pairs(lad, d, half)
        for part, sel in (("find", [r for r in rows if r["deadline"] < SPLIT]),
                          ("confirm", [r for r in rows if r["deadline"] >= SPLIT])):
            for trade in ("calendar", "no_front"):
                s = cluster_stats(sel, trade)
                wf = np.mean([r["in_window"] for r in sel]) if sel else float("nan")
                wp = np.mean([r["window_price"] for r in sel]) if sel else float("nan")
                res.append(dict(days=d, part=part, trade=trade, window_freq=wf, window_price=wp,
                                locks=sum(r["lock"] for r in sel), broken=sum(r["broken"] for r in sel), **s))
    for part in ("find", "confirm"):
        idx = [i for i, r in enumerate(res) if r["part"] == part]
        for i, q in zip(idx, holm([res[i]["p"] for i in idx])):
            res[i]["holm"] = q
    print(f"{'days':>4} {'part':>8} {'trade':>9} {'pairs':>6} {'events':>6} {'cents':>7} {'95% range':>16} "
          f"{'holm p':>7} {'window happened':>15} {'window priced':>13} {'locks':>5} {'broken':>6}")
    for r in res:
        print(f"{r['days']:>4} {r['part']:>8} {r['trade']:>9} {r['n']:>6} {r['events']:>6} {r['mean_c']:>+7.2f} "
              f"{r['lo_c']:>+7.2f} to {r['hi_c']:>+6.2f} {r['holm']:>7.3f} {100 * r['window_freq']:>14.1f}% "
              f"{100 * r['window_price']:>12.1f}% {r['locks']:>5} {r['broken']:>6}")


if __name__ == "__main__":
    main()
