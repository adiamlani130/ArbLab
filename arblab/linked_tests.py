"""Linked-market and basket arbitrage on two months of Kalshi minute quotes.

Every contract in a group pays on one number: a city's high temperature, Bitcoin's price at 7 pm, the S&P 500 at the
close, the Fed rate. Each contract is a range of that number (``between``), or everything above or below a strike.
That makes the logic exact, and three kinds of locked trade follow from it:

* ``nest``     One range sits inside another ("above 100" inside "above 90"; the 41-42 degree bucket inside "above 40";
               a range bucket inside an 'above' strike from the sister series). Buy YES on the big one and NO on the
               small one. If the small one wins, the big one wins too, so the pair pays at least $1.
* ``cover``    YES contracts whose ranges cover every possible number (all six temperature buckets; or "above X" plus
               "below X" plus buckets). Exactly one... or at least one wins, so the set pays at least $1.
               The cheapest cover is found by dynamic programming. This is the "buy every outcome" basket.
* ``disjoint`` NO contracts whose ranges cannot both win (the 41-42 bucket and the 45-46 bucket). With k of them, at
               most one loses, so they pay at least k - 1 dollars. This is the "sell every outcome" basket, and on
               Polymarket's neg-risk markets it is the same trade as converting one NO into YES on the others.

Prices: Kalshi's candles carry each market's best bid and ask at the end of every minute, so all legs are read at the
same moment. A minute with no candle keeps the last quote. Fees: Kalshi's taker fee, 7% x C x P x (1 - P) rounded up to
the cent per order, for 1 contract and for 10.

What counts:
  * ``seen``   the lock is there at the end of a minute (needs a robot that saw it at that instant);
  * ``real``   the same legs still lock after fees one minute later, at that minute's quotes. That is what a person or
               a slow script could get. Each run of consecutive minutes counts once.

Nothing here is fitted, so there is nothing to overfit: the rules are logic, fixed before any data was read. The only
check made against results is that the logic holds (no settled set paid less than its floor).

    python scripts/pull_linked.py           # download (cached in data/linked_cache/)
    python -m arblab.linked_tests           # every series, report on screen
    python -m arblab.linked_tests --csv out.csv
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

CACHE = Path(__file__).resolve().parents[1] / "data" / "linked_cache"
INF = 10 ** 12
BIG = 10                  # the second order size reported (--size)
FEE_RATE = 0.07           # Kalshi taker; --fee-rate 0 shows the gross picture

# series that pay on the same number at the same moment (event suffix shared), with the price step of that number
FAMILIES = {
    "weather": (["KXHIGHNY"], 1.0), "weather_chi": (["KXHIGHCHI"], 1.0), "weather_mia": (["KXHIGHMIA"], 1.0),
    "weather_aus": (["KXHIGHAUS"], 1.0), "weather_lax": (["KXHIGHLAX"], 1.0), "weather_den": (["KXHIGHDEN"], 1.0),
    "weather_phil": (["KXHIGHPHIL"], 1.0),
    "btc": (["KXBTC", "KXBTCD"], 0.01), "eth": (["KXETH", "KXETHD"], 0.01),
    "sp500": (["KXINX", "KXINXU"], 0.01), "nasdaq": (["KXNASDAQ100", "KXNASDAQ100U"], 0.01),
    "fed_rate": (["KXFED"], 0.01), "fed_decision": (["KXFEDDECISION"], None),
    "btc_touch": (["KXBTCD", "KXBTCMAXH", "KXBTCMINH"], 0.01),
    "cpi_yoy": (["KXCPIYOY"], 0.01), "cpi_mom": (["KXCPI"], 0.01), "gas": (["KXAAAGASD"], 0.001),
}


# ---------------------------------------------------------------------------------------------- fees
def fee(p, n: int = 1):
    """Kalshi taker fee per contract for one order of n contracts at price p (array-friendly)."""
    p = np.asarray(p, dtype=float)
    raw = FEE_RATE * n * p * (1 - p)
    return np.ceil(np.round(raw * 100, 9)) / 100 / n


# ---------------------------------------------------------------------------------------------- data
@dataclass
class Contract:
    ticker: str
    lo: int                 # inclusive, in price steps; -INF = no floor
    hi: int                 # inclusive; INF = no cap
    result: str | None
    label: str | None = None
    touch: bool = False     # pays if the price touches the range at any minute (KXBTCMAXH/MINH), not on the final value
    close: int | None = None


@dataclass
class Group:
    key: str
    family: str
    contracts: list[Contract]
    ts: np.ndarray                                  # minute end times
    bid: np.ndarray                                 # T x n, nan when no quote yet
    ask: np.ndarray
    exclusive: bool = False
    exhaustive: bool = False
    notes: list[str] = field(default_factory=list)


def interval(m: dict, step: float) -> tuple[int, int] | None:
    """The values a contract pays on, as whole price steps. Kalshi: 'greater' x pays above x, 'less' x pays below x,
    'between' a, b pays a to b inclusive."""
    st, f, c = m.get("strike_type"), m.get("floor"), m.get("cap")
    u = lambda x: x / step
    if st in ("greater", "greater_or_equal") and f is not None and c is None:
        lo = u(f)
        return (math.floor(lo + 1e-6) + (1 if st == "greater" else 0) if abs(lo - round(lo)) < 1e-6 else math.ceil(lo)), INF
    if st in ("less", "less_or_equal") and c is not None and f is None:
        hi = u(c)
        return -INF, (round(hi) - (1 if st == "less" else 0) if abs(hi - round(hi)) < 1e-6 else math.floor(hi))
    if st == "between" and f is not None and c is not None:
        return math.ceil(u(f) - 1e-6), math.floor(u(c) + 1e-6)
    return None


TOUCH = {"KXBTCMAXH", "KXBTCMINH"}


def _suffix(event: str) -> str:
    """KXBTCD-26DEC2719 and KXBTCMAXH-BTC-26DEC2719 both -> 26DEC2719."""
    s = event.split("-", 1)[1] if "-" in event else event
    return re.sub(r"^(BTC|ETH)-", "", s)


def load_series(series: str) -> dict:
    with gzip.open(CACHE / f"{series}.json.gz", "rt") as fh:
        return json.load(fh)


def groups(family: str) -> list[Group]:
    series, step = FAMILIES[family]
    data = {s: load_series(s) for s in series if (CACHE / f"{s}.json.gz").exists()}
    by_key = defaultdict(list)                    # suffix -> [(series, event, markets)]
    candles = {}
    for s, d in data.items():
        candles.update(d["candles"])
        for e in d["events"]:
            by_key[_suffix(e["event"])].append((s, e))
    out = []
    for key, evs in by_key.items():
        cons, close = [], set()
        excl = len(evs) == 1 and evs[0][1]["exclusive"]
        for s, e in evs:
            for m in e["markets"]:
                if m["ticker"] not in candles or not candles[m["ticker"]]:
                    continue
                if step is None:          # categorical (Fed decision): each outcome its own point
                    iv = None
                else:
                    iv = interval(m, step)
                    if iv is None:
                        continue
                cons.append((m, iv))
                close.add(m["close"])
        if len(cons) < 2:
            continue
        if step is None:              # outcomes as points 0..n-1, the ends stretched so a full set covers everything
            cs = [Contract(m["ticker"], i, i, m["result"], m.get("label")) for i, (m, _) in enumerate(cons)]
            cs[0].lo, cs[-1].hi = -INF, INF
        else:
            cs = [Contract(m["ticker"], iv[0], iv[1], m["result"], m.get("label"),
                           touch=m["ticker"].split("-")[0] in TOUCH, close=m.get("close")) for m, iv in cons]
        tset = sorted({r[0] for c in cs for r in candles[c.ticker]})
        ts = np.array(tset, dtype=np.int64)
        T, n = len(ts), len(cs)
        bid = np.full((T, n), np.nan); ask = np.full((T, n), np.nan)
        pos = {t: i for i, t in enumerate(tset)}
        for j, c in enumerate(cs):
            for t, b, a, _v in candles[c.ticker]:
                i = pos[t]
                bid[i, j] = b if b is not None else np.nan
                ask[i, j] = a if a is not None else np.nan
        # carry the last quote forward through minutes with no candle
        for arr in (bid, ask):
            for j in range(n):
                col = arr[:, j]
                idx = np.where(~np.isnan(col), np.arange(T), 0)
                np.maximum.accumulate(idx, out=idx)
                arr[:, j] = col[idx]
                first = np.argmax(~np.isnan(col)) if (~np.isnan(col)).any() else T
                arr[:first, j] = np.nan
        # a market cannot be traded after it closes (touch markets close early once hit)
        for j, c in enumerate(cs):
            if c.close:
                bid[ts > c.close, j] = np.nan; ask[ts > c.close, j] = np.nan
        # no ask = nobody selling (Kalshi shows 0 or 1); no bid = nobody buying
        ask[(ask <= 0) | (ask >= 1)] = np.nan
        bid[(bid <= 0) | (bid >= 1)] = np.nan
        g = Group(key, family, cs, ts, bid, ask, exclusive=excl)
        n_all = sum(len(e["markets"]) for _, e in evs)
        g.exhaustive = exhaustive(cs) if step is not None else (excl and len(cs) == n_all)
        out.append(g)
    return out


def exhaustive(cs: list[Contract]) -> bool:
    """True if the contracts' ranges together cover every number (checked from the strikes, not the results)."""
    iv = sorted((c.lo, c.hi) for c in cs)
    reach = -INF - 1
    if iv[0][0] != -INF:
        return False
    for lo, hi in iv:
        if lo > reach + 1:
            return False
        reach = max(reach, hi)
    return reach >= INF


# ---------------------------------------------------------------------------------------------- the three locks
def nest_pairs(cs: list[Contract]) -> list[tuple[int, int]]:
    """(big, small): small's range inside big's, and not the same range."""
    out = []
    for i, a in enumerate(cs):
        for j, b in enumerate(cs):
            # a touch market can be the big one (a final price in its range means the price touched it) but never
            # the small one, and two touch markets nest only if they look the same way
            if b.touch and not a.touch:
                continue
            if i != j and a.lo <= b.lo and b.hi <= a.hi and ((a.lo, a.hi) != (b.lo, b.hi) or a.touch != b.touch):
                out.append((i, j))
    return out


def nest_profit(g: Group, pairs, n: int = 1) -> np.ndarray:
    """T x P profit per contract of YES big + NO small, after fees."""
    if not pairs:
        return np.zeros((len(g.ts), 0))
    I = np.array([p[0] for p in pairs]); J = np.array([p[1] for p in pairs])
    a = g.ask[:, I]; b = g.bid[:, J]
    no = 1 - b
    return 1 - (a + fee(a, n)) - (no + fee(no, n))


def _legs_yes(g: Group, t: int, n: int):
    """Candidate covering legs at minute t: YES on each range, NO on each ray (= YES on its complement)."""
    legs = []
    for j, c in enumerate(g.contracts):
        a = g.ask[t, j]
        if not np.isnan(a):
            legs.append((c.lo, c.hi, a + float(fee(a, n)), (j, "yes", a)))
        b = g.bid[t, j]
        if not np.isnan(b) and not c.touch:
            no = 1 - b
            if c.lo == -INF and c.hi < INF:
                legs.append((c.hi + 1, INF, no + float(fee(no, n)), (j, "no", no)))
            elif c.hi == INF and c.lo > -INF:
                legs.append((-INF, c.lo - 1, no + float(fee(no, n)), (j, "no", no)))
    return legs


def best_cover(g: Group, t: int, n: int = 1):
    """Cheapest set of legs covering every number at minute t: (cost, legs) or (inf, [])."""
    legs = sorted(_legs_yes(g, t, n), key=lambda x: x[1])
    best = []                                     # (hi, cost, chain)
    for lo, hi, cost, leg in legs:
        if lo == -INF:
            cand = (cost, [leg])
        else:
            prev = [(c, ch) for h, c, ch in best if h >= lo - 1]
            if not prev:
                continue
            c0, ch0 = min(prev, key=lambda x: x[0])
            cand = (c0 + cost, ch0 + [leg])
        best.append((hi, cand[0], cand[1]))
    full = [(c, ch) for h, c, ch in best if h >= INF]
    return min(full, key=lambda x: x[0]) if full else (math.inf, [])


def best_disjoint(g: Group, t: int, n: int = 1):
    """Most valuable set of NO legs on ranges that cannot both win: (profit, legs)."""
    items = []
    for j, c in enumerate(g.contracts):
        b = g.bid[t, j]
        if np.isnan(b) or c.touch:
            continue
        no = 1 - b
        w = b - float(fee(no, n))
        if w > 0:
            items.append((c.lo, c.hi, w, (j, "no", no)))
    items.sort(key=lambda x: x[1])
    best = []                                     # (hi, value, chain)
    for lo, hi, w, leg in items:
        prev = [(v, ch) for h, v, ch in best if h < lo]
        v0, ch0 = max(prev, key=lambda x: x[0]) if prev else (0.0, [])
        best.append((hi, v0 + w, ch0 + [leg]))
    if not best:
        return -math.inf, []
    v, ch = max(((v, ch) for _, v, ch in best), key=lambda x: x[0])
    # k NO legs pay at least k - 1 and cost sum(1 - bid + fee), so the profit is sum(bid - fee) - 1
    return (v - 1.0 if len(ch) >= 2 else -math.inf), ch


def _leg_table(g: Group, n: int, kind: str):
    """Every candidate leg as (lo, hi, j, side) plus a T x L matrix of its cost (cover) or value (disjoint)."""
    meta, cols = [], []
    for j, c in enumerate(g.contracts):
        a, b = g.ask[:, j], g.bid[:, j]
        if kind == "cover":
            meta.append((c.lo, c.hi, j, "yes")); cols.append(a + fee(np.nan_to_num(a), n))
            if c.touch:
                continue
            no = 1 - b
            if c.lo == -INF and c.hi < INF:
                meta.append((c.hi + 1, INF, j, "no")); cols.append(no + fee(np.nan_to_num(no), n))
            elif c.hi == INF and c.lo > -INF:
                meta.append((-INF, c.lo - 1, j, "no")); cols.append(no + fee(np.nan_to_num(no), n))
        elif not c.touch:
            meta.append((c.lo, c.hi, j, "no")); cols.append(b - fee(np.nan_to_num(1 - b), n))
    M = np.column_stack(cols) if cols else np.zeros((len(g.ts), 0))
    order = sorted(range(len(meta)), key=lambda k: meta[k][1])
    return [meta[k] for k in order], M[:, order]


def cover_screen(g: Group, n: int = 1) -> np.ndarray:
    """T-vector: 1 - cheapest covering cost (same answer as best_cover, all minutes at once)."""
    meta, C = _leg_table(g, n, "cover")
    C = np.where(np.isnan(C), np.inf, C)
    T, L = C.shape
    F = np.full((T, L), np.inf)
    his = np.array([m[1] for m in meta])
    for k, (lo, hi, _, _) in enumerate(meta):
        if lo == -INF:
            F[:, k] = C[:, k]
        else:
            p = int(np.searchsorted(his[:k], lo - 1, side="left"))
            if p < k:
                F[:, k] = C[:, k] + F[:, p:k].min(axis=1)
    ends = [k for k, m in enumerate(meta) if m[1] >= INF]
    return 1 - F[:, ends].min(axis=1) if ends else np.full(T, -np.inf)


def disjoint_screen(g: Group, n: int = 1) -> np.ndarray:
    """T-vector: best profit of NO legs on ranges that cannot both win (same answer as best_disjoint)."""
    meta, W = _leg_table(g, n, "disjoint")
    W = np.where(np.isnan(W) | (W <= 0), -np.inf, W)
    T, L = W.shape
    G = np.full((T, L), -np.inf); K = np.zeros((T, L))
    his = np.array([m[1] for m in meta])
    for k, (lo, hi, _, _) in enumerate(meta):
        p = int(np.searchsorted(his[:k], lo, side="left"))          # items ending before lo
        if p > 0:
            pm = G[:, :p].max(axis=1); pk = K[:, :p][np.arange(T), G[:, :p].argmax(axis=1)]
        else:
            pm = np.full(T, -np.inf); pk = np.zeros(T)
        use = pm > 0
        G[:, k] = np.where(use, pm + W[:, k], W[:, k]); K[:, k] = np.where(use, pk + 1, 1)
        G[~np.isfinite(W[:, k]), k] = -np.inf
    if L == 0:
        return np.full(T, -np.inf)
    best = G.max(axis=1); kk = K[np.arange(T), G.argmax(axis=1)]
    return np.where(kk >= 2, best - 1, -np.inf)


def reprice(g: Group, t: int, legs, n: int, kind: str) -> float:
    """Profit per contract of the same legs at minute t's quotes."""
    cost = 0.0
    for j, side, _ in legs:
        p = g.ask[t, j] if side == "yes" else (1 - g.bid[t, j])
        if np.isnan(p):
            return -math.inf
        cost += p + float(fee(p, n))
    floor = 1.0 if kind == "cover" else len(legs) - 1
    return floor - cost


# ---------------------------------------------------------------------------------------------- replay
@dataclass
class Hit:
    family: str
    key: str
    kind: str
    legs: str
    start: int
    minutes: int
    seen: float          # best profit while it lasted, same-minute
    real: float          # profit of the first minute's legs one minute later (nan if gone)
    real10: float
    payout_ok: bool | None


def _runs(mask: np.ndarray):
    """(start, length) of runs of True."""
    out, i, T = [], 0, len(mask)
    while i < T:
        if mask[i]:
            j = i
            while j + 1 < T and mask[j + 1]:
                j += 1
            out.append((i, j - i + 1)); i = j + 1
        else:
            i += 1
    return out


def _payout(g: Group, legs, kind: str) -> bool | None:
    res = [g.contracts[j].result for j, _, _ in legs]
    if any(r not in ("yes", "no") for r in res):
        return None
    got = sum((r == "yes") if side == "yes" else (r == "no") for (j, side, _), r in zip(legs, res))
    return got >= (1 if kind == "cover" else len(legs) - 1)


def replay(g: Group, gap_min: int = 2) -> list[Hit]:
    hits = []
    T = len(g.ts)
    # minute t+1 means the next minute on the clock, so map each stamp to the stamp 60 s later (carried quote)
    nxt = np.searchsorted(g.ts, g.ts + 60, side="right") - 1
    pairs = nest_pairs(g.contracts) if g.family != "fed_decision" else []
    if pairs:
        P = nest_profit(g, pairs, 1)
        P10 = nest_profit(g, pairs, BIG)
        P = np.nan_to_num(P, nan=-1.0); P10 = np.nan_to_num(P10, nan=-1.0)
        for k in np.where((P10 > 0).any(axis=0))[0]:      # bigger orders pay less fee per contract: screen on them
            i, j = pairs[k]
            for s, ln in _runs(P10[:, k] > 0):
                t1 = nxt[s] if nxt[s] > s else min(s + 1, T - 1)
                legs = [(i, "yes", g.ask[s, i]), (j, "no", 1 - g.bid[s, j])]
                hits.append(Hit(g.family, g.key, "nest", f"YES {g.contracts[i].label} + NO {g.contracts[j].label}",
                                int(g.ts[s]), ln, float(P10[s:s + ln, k].max()), float(P[t1, k]), float(P10[t1, k]),
                                _payout(g, legs, "nest")))
    # baskets: quick screens before the per-minute dynamic programs
    for kind in ("cover", "disjoint"):
        if kind == "cover" and not g.exhaustive:
            continue
        prof = cover_screen(g, BIG) if kind == "cover" else disjoint_screen(g, BIG)
        for s, ln in _runs(prof > 1e-9):
            legs = (best_cover(g, s, BIG) if kind == "cover" else best_disjoint(g, s, BIG))[1]
            t1 = nxt[s] if nxt[s] > s else min(s + 1, T - 1)
            hits.append(Hit(g.family, g.key, kind, " + ".join(f"{side.upper()} {g.contracts[j].label}" for j, side, _ in legs),
                            int(g.ts[s]), ln, float(prof[s:s + ln].max()), reprice(g, t1, legs, 1, kind),
                            reprice(g, t1, legs, BIG, kind), _payout(g, legs, kind)))
    return hits


def summarize(hits: list[Hit], groups_n: dict, minutes: dict) -> list[dict]:
    rows = []
    fams = sorted({h.family for h in hits} | set(groups_n))
    for f in fams:
        for kind in ("nest", "cover", "disjoint"):
            hs = [h for h in hits if h.family == f and h.kind == kind]
            real = [h for h in hs if h.real > 0]
            rows.append({"family": f, "kind": kind, "groups": groups_n.get(f, 0), "minutes": minutes.get(f, 0),
                         "seen_runs": len(hs), "seen_groups": len({h.key for h in hs}),
                         "real_runs": len(real), "real_groups": len({h.key for h in real}),
                         "real_cents_1": round(100 * sum(h.real for h in real), 1),
                         "real10_runs": sum(h.real10 > 0 for h in hs),
                         "real_cents_10": round(100 * sum(h.real10 for h in hs if h.real10 > 0), 1),
                         "best_real_c": round(100 * max((h.real for h in hs), default=0), 1),
                         "payout_broken": sum(h.payout_ok is False for h in hs)})
    return rows


def run(families=None) -> tuple[list[Hit], list[dict]]:
    hits, gn, mins = [], {}, {}
    for f in families or FAMILIES:
        try:
            gs = groups(f)
        except FileNotFoundError:
            continue
        gn[f] = len(gs); mins[f] = int(sum(len(g.ts) for g in gs))
        for g in gs:
            hits += replay(g)
    return hits, summarize(hits, gn, mins)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--families", nargs="*", default=None)
    ap.add_argument("--csv", default=None, help="write every lock seen to this CSV")
    ap.add_argument("--size", type=int, default=10, help="second order size to price (contracts per leg)")
    ap.add_argument("--fee-rate", type=float, default=0.07, help="0 = before fees (diagnostic)")
    a = ap.parse_args(argv)
    global FEE_RATE, BIG
    FEE_RATE, BIG = a.fee_rate, a.size
    hits, rows = run(a.families)
    hdr = ["family", "kind", "groups", "minutes", "seen_runs", "real_runs", "real_groups", "real_cents_1",
           "real10_runs", "real_cents_10", "best_real_c", "payout_broken"]
    print("  ".join(f"{h:>13}" for h in hdr))
    for r in rows:
        if r["groups"] or r["seen_runs"]:
            print("  ".join(f"{str(r[h]):>13}" for h in hdr))
    if a.csv:
        import csv
        with open(a.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["family", "key", "kind", "legs", "start", "minutes", "seen", "real", "real10", "payout_ok"])
            for h in hits:
                w.writerow([h.family, h.key, h.kind, h.legs, h.start, h.minutes, round(h.seen, 4), round(h.real, 4),
                            round(h.real10, 4), h.payout_ok])


if __name__ == "__main__":
    main()
