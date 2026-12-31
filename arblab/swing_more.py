"""Round 2 of the swing study: in-game strategies that each come with a reason someone is on the wrong side.

    python -m arblab.swing_more          # every test (about 2 minutes), writes results/swings/round2.json

Pre-registered before running (docs/SWINGS.md, "Round 2"):
  T0  why prices reach levels a bit less often than fair prices allow (sampling check, no trades)
  T1  follow the jump: buy the side that just jumped 8c/12c, hold or sell 10 minutes later          16 versions
  T2  in-game favourite-longshot bias: buy a team the first time it crosses 80/85/90/95c              64 versions
  T3  NBA scoring runs (hot-hand fallacy): fade or follow an 8/10/12-0 run, from ESPN play-by-play     12 versions
  T4  NBA halftime: spread and drift while nothing happens (descriptive)
  T5  live tennis favourites: set-1 winner by price, first cross of 70c/75c                           5 versions
Costs: Kalshi taker fee rounded up on a 1-contract order; buy at the ask of the sample after the signal (limit: the
signal sample's ask + 3c), sell at the bid. Holm across all 97 versions.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from . import swing_tests as w

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "swings"
GROUP = dict(nba="basketball", wnba="basketball", ncaab="basketball", nfl="football", ncaaf="football",
             nhl="hockey", mlb="baseball", epl="soccer", ucl="soccer", laliga="soccer", mls="soccer",
             atp="tennis", wta="tennis", ufc="ufc")


def fee(c):
    return float(w.fee(w.K_T, c))


def settle_fill(s: w.Side) -> np.ndarray:
    """Mid path with interior gaps carried forward and the empty book at the end set to the settlement price."""
    m = s.mid.copy()
    ok = np.where(~np.isnan(m))[0]
    if not ok.size:
        return m
    m[ok[-1] + 1:] = 100.0 * s.won
    for j in range(1, m.size):
        if m[j] != m[j]:
            m[j] = m[j - 1]
    return m


def bid_at(s: w.Side, k: int) -> float:
    """Sell price at sample k: the bid there, the last bid before it if the book is briefly empty, or the
    settlement value once the book is gone for good."""
    ok = np.where(~np.isnan(s.bid))[0]
    if not ok.size or k > ok[-1]:
        return 100.0 * s.won
    prev = ok[ok <= k]
    return float(s.bid[prev[-1]]) if prev.size else math.nan


def buy(s: w.Side, j: int):
    """Taker buy at the sample after signal j, limit = ask at j + 3c. Returns (fill index, all-in cost) or None."""
    if j + 1 >= s.ask.size:
        return None
    a0, a1 = s.ask[j], s.ask[j + 1]
    if a1 != a1 or a0 != a0 or a1 > a0 + 3 or a1 >= 99:
        return None
    return j + 1, a1 + fee(a1)


def sell(s: w.Side, k: int, cost: float) -> float:
    b = bid_at(s, k)
    if b != b:
        return math.nan
    if b >= 100 or b <= 0:
        return b - cost
    return b - fee(b) - cost


# ---------------------------------------------------------------------------------------------- T0
def hit_by_sampling(sides: list[w.Side], every=(1, 2, 5), ups=(5, 10, 20)) -> dict:
    """Observed / fair level-hit ratio when the same minute data is read every 1, 2 or 5 minutes."""
    out = {}
    for k in every:
        acc = {d: [0, 0.0] for d in ups}
        for s in sides:
            m = s.mid[s.s0::k]
            if not m.size or m[0] != m[0] or not (35 <= m[0] <= 65):
                continue
            hi = 100.0 if s.won else np.nanmax(m)
            for d in ups:
                acc[d][0] += hi >= m[0] + d
                acc[d][1] += m[0] / (m[0] + d)
        out[k] = {d: a[0] / a[1] for d, a in acc.items()}
    return out


# ---------------------------------------------------------------------------------------------- T1
def follow_jump(pairs, J: float, exit_: str):
    """First in-game one-sample move of J+ cents (15-85c before it): buy the side that rose."""
    rows = []
    for a, b in pairs:
        m = settle_fill(a)
        last = np.where(~np.isnan(a.mid))[0]
        if not last.size:
            continue
        for j in range(max(a.s0, 1) + 1, last[-1] + 1):
            x0, x1 = m[j - 1], m[j]
            if 15 <= x0 <= 85 and abs(x1 - x0) >= J and a.mid[j] == a.mid[j]:
                s = a if x1 > x0 else b
                if s is b and GROUP[a.lg] == "soccer":      # three-way: A falling need not mean B rising
                    mb = settle_fill(b)
                    if mb[j] - mb[j - 1] < J:
                        continue
                f = buy(s, j)
                if f is None:
                    break
                k, cost = f
                v = 100.0 * s.won - cost if exit_ == "hold" else sell(s, k + max(1, round(10 / s.step)), cost)
                rows.append((s.date, s.lg, v))
                break
    return rows


# ---------------------------------------------------------------------------------------------- T2
def cross_level(pairs, L: float, phase: str | None, leagues=None):
    """First in-game sample where either team's mid crosses up through L (below L the sample before); buy it, hold.
    phase: 'first' / 'second' half of a typical game, or None for any time."""
    rows = []
    for a, b in pairs:
        if leagues and a.lg not in leagues:
            continue
        best = None
        for s in (a, b):
            m = settle_fill(s)
            live = ~np.isnan(s.mid)
            idx = np.arange(m.size)
            hit = (idx > s.s0) & (m >= L) & np.roll(m < L, 1) & live
            j = w._first(hit)
            if j is not None and (best is None or j < best[0]):
                best = (j, s)
        if best is None:
            continue
        j, s = best
        half = s.s0 + DUR_HALF(s)
        if phase == "first" and j >= half or phase == "second" and j < half:
            continue
        f = buy(s, j)
        if f is None:
            continue
        rows.append((s.date, s.lg, 100.0 * s.won - f[1]))
    return rows


def DUR_HALF(s: w.Side) -> int:
    return int(w.DUR[s.lg] / 2 / s.step)


# ---------------------------------------------------------------------------------------------- NBA play-by-play
def nba_games(data=ROOT / "data" / "nba"):
    """ESPN play-by-play matched to Kalshi minute candles (same matching as analysis/nba_build.py)."""
    m = pd.read_csv(data / "nba_markets.csv")
    p = pd.read_csv(data / "nba_prices.csv")
    g = pd.read_csv(data / "nba_games.csv")
    pl = pd.read_csv(data / "nba_plays.csv")
    mp = {"GSW": "GS", "NYK": "NY", "SAS": "SA", "NOP": "NO", "UTA": "UTAH", "WAS": "WSH"}
    seg = m.ticker.str.split("-")
    m["date"] = pd.to_datetime(seg.str[1].str[:7], format="%y%b%d").dt.date.astype(str)
    m["away"] = seg.str[1].str[7:10].map(lambda x: mp.get(x, x))
    m["home"] = seg.str[1].str[10:13].map(lambda x: mp.get(x, x))
    m["yes"] = seg.str[2].map(lambda x: mp.get(x, x))
    g["date"] = g.date.astype(str)
    mg = m.merge(g, on=["date", "home", "away"], how="inner").drop_duplicates("gid")
    pl["ts"] = pd.to_datetime(pl.wallclock).astype("datetime64[s, UTC]").astype("int64")
    pl = pl.sort_values(["gid", "ts"], kind="stable")
    pg = dict(tuple(p.groupby("ticker")))
    plg = dict(tuple(pl.groupby("gid")))
    out = []
    for _, r in mg.iterrows():
        if r.ticker not in pg or r.gid not in plg:
            continue
        pr = pg[r.ticker].sort_values("ts")
        yes_home = r.yes == r.home
        hb = (pr.bid.values if yes_home else 1 - pr.ask.values) * 100
        ha = (pr.ask.values if yes_home else 1 - pr.bid.values) * 100
        ok = (ha > hb) & (hb > 0) & (ha < 100)
        out.append(dict(gid=r.gid, date=r.date, home_won=int(r.home_pts > r.away_pts), ts=pr.ts.values[ok],
                        hb=np.round(hb[ok]), ha=np.round(ha[ok]), plays=plg[r.gid]))
    return out


def _quote_after(G, t, wait=60):
    """First minute candle that closes >= wait seconds after t: (index) or None."""
    k = int(np.searchsorted(G["ts"], t + wait))
    return k if k < G["ts"].size else None


def nba_runs(G_all, R: int, mode: str, exit_: str):
    rows = []
    for G in G_all:
        q = G["plays"]
        q = q[q.period <= 3]
        h, aw = q.home.values, q.away.values
        dh, da = np.diff(h, prepend=0), np.diff(aw, prepend=0)
        run_team, run = 0, 0
        sig = None
        for i in range(len(q)):
            if dh[i] > 0 and da[i] == 0:
                run = run + dh[i] if run_team == 1 else dh[i]
                run_team = 1
            elif da[i] > 0 and dh[i] == 0:
                run = run + da[i] if run_team == -1 else da[i]
                run_team = -1
            if run >= R:
                sig = (int(q.ts.values[i]), run_team)
                break
        if sig is None:
            continue
        t, team = sig
        k = _quote_after(G, t)
        if k is None:
            continue
        buy_home = (team == 1) == (mode == "follow")
        a = G["ha"][k] if buy_home else 100 - G["hb"][k]
        won = G["home_won"] if buy_home else 1 - G["home_won"]
        cost = a + fee(a)
        if exit_ == "hold":
            v = 100.0 * won - cost
        else:
            k2 = _quote_after(G, int(G["ts"][k]), 600)
            if k2 is None:
                v = 100.0 * won - cost
            else:
                b = G["hb"][k2] if buy_home else 100 - G["ha"][k2]
                v = b - fee(b) - cost
        rows.append((G["date"], "nba", v))
    return rows


def nba_halftime(G_all):
    """Spread and minute-to-minute mid change during halftime vs during live play in quarters 1-3."""
    sp_ht, sp_live, mv_ht, mv_live, drift = [], [], [], [], []
    for G in G_all:
        q = G["plays"]
        q2, q3 = q[q.period == 2], q[q.period == 3]
        if not len(q2) or not len(q3):
            continue
        t_end, t_back = int(q2.ts.max()), int(q3.ts.min())
        t_tip = int(q.ts.min())
        ts, mid, sp = G["ts"], (G["ha"] + G["hb"]) / 2, G["ha"] - G["hb"]
        ht = (ts >= t_end + 120) & (ts <= t_back - 60)
        live = (ts >= t_tip + 120) & (ts <= int(q3.ts.max())) & ~((ts > t_end) & (ts < t_back + 60))
        if ht.sum() < 5:
            continue
        sp_ht.append(sp[ht].mean())
        sp_live.append(sp[live].mean())
        dm = np.abs(np.diff(mid))
        mv_ht.append(dm[ht[1:] & ht[:-1]].mean())
        mv_live.append(dm[live[1:] & live[:-1]].mean())
        i = np.where(ht)[0]
        drift.append(mid[i[-1]] - mid[i[0]])
    return dict(games=len(sp_ht), spread_halftime=float(np.mean(sp_ht)), spread_live=float(np.mean(sp_live)),
                move_per_min_halftime=float(np.mean(mv_ht)), move_per_min_live=float(np.mean(mv_live)),
                halftime_drift_abs=float(np.mean(np.abs(drift))), halftime_drift=float(np.mean(drift)))


# ---------------------------------------------------------------------------------------------- T5
def tennis_set1(lo, hi, path=ROOT / "data" / "tennis" / "set1_all.csv"):
    s = pd.read_csv(path)
    rows = []
    for r in s.itertuples():
        a = round(r.ask * 100)
        if not (lo <= a < hi) or a >= 99:
            continue
        date = pd.Timestamp(int(r.start), unit="s").strftime("%Y-%m-%d")
        rows.append((date, "set1", 100.0 * bool(r.won) - a - fee(a)))
    return rows


# ---------------------------------------------------------------------------------------------- stats
def summarise(name, rows, median_date):
    v = np.array([x[2] for x in rows], float)
    v = v[~np.isnan(v)]
    d = np.array([x[0] for x in rows if not math.isnan(x[2])])
    lg = [x[1] for x in rows if not math.isnan(x[2])]
    ex = np.array([dd < median_date(l) for dd, l in zip(d, lg)], bool) if len(d) else np.array([], bool)
    mu, t, p = w._t(v)
    return dict(name=name, n=int(v.size), net=mu, t=t, p=p, explore=w._t(v[ex])[0] if ex.any() else math.nan,
                confirm=w._t(v[~ex])[0] if (~ex).any() else math.nan, n_explore=int(ex.sum()),
                win=float(np.mean(v > 0)) if v.size else math.nan)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    A, B = w.load_a(), w.load_b()
    pairsA, pairsB = list(zip(A[::2], A[1::2])), list(zip(B[::2], B[1::2]))
    pairs = pairsA + pairsB
    med = {}
    for s in A + B:
        med.setdefault(s.lg, []).append(s.date)
    med = {lg: (w.SPLIT_A if lg in w.A_LEAGUES else sorted(v)[len(v) // 2]) for lg, v in med.items()}
    G = nba_games()
    med["nba_pbp"] = sorted(x["date"] for x in G)[len(G) // 2]
    set1 = pd.read_csv(ROOT / "data" / "tennis" / "set1_all.csv")
    med["set1"] = pd.Timestamp(int(set1.start.median()), unit="s").strftime("%Y-%m-%d")
    split = lambda lg: med[lg]

    res = {"T0": hit_by_sampling(A)}
    tests = []
    groups = {"all": None, "hockey": {"nhl"}, "soccer": {"epl", "ucl", "laliga", "mls"}, "ufc+tennis": {"ufc", "atp", "wta"}}
    for J in (8, 12):
        for ex in ("hold", "10min"):
            for gname, lgs in groups.items():
                pp = [p for p in pairs if lgs is None or p[0].lg in lgs]
                tests.append((f"T1 follow jump {J}c, {ex}, {gname}", follow_jump(pp, J, ex)))
    g2 = {"all": None}
    for lg, gr in GROUP.items():
        g2.setdefault(gr, set()).add(lg)
    for L in (80, 85, 90, 95):
        for ph in ("first", "second"):
            for gname, lgs in g2.items():
                tests.append((f"T2 cross {L}c, {ph} half, {gname}", cross_level(pairs, L, ph, lgs)))
    for R in (8, 10, 12):
        for mode in ("fade", "follow"):
            for ex in ("hold", "10min"):
                rows = [(d, "nba_pbp", v) for d, _, v in nba_runs(G, R, mode, ex)]
                tests.append((f"T3 NBA {R}-0 run, {mode}, {ex}", rows))
    for lo, hi, nm in ((0, 70, "<70c"), (70, 85, "70-85c"), (85, 99, "85c+")):
        tests.append((f"T5 tennis set-1 winner {nm}", tennis_set1(lo, hi)))
    tennis = [p for p in pairsB if p[0].lg in ("atp", "wta")]
    for L in (70, 75):
        tests.append((f"T5 tennis first cross {L}c, hold", cross_level(tennis, L, None)))
    S = [summarise(n, r, split) for n, r in tests]
    adj = w.holm([s["p"] for s in S])
    for s, a in zip(S, adj):
        s["holm"] = a
    res["tests"] = S
    res["T4"] = nba_halftime(G)
    res["splits"] = med
    with open(OUT / "round2.json", "w") as f:
        json.dump(res, f, indent=1, default=float)
    for s in sorted(S, key=lambda s: -(s["net"] if s["net"] == s["net"] else -99)):
        print(f"{s['name']:42s} n{s['n']:6d} net{s['net']:+6.2f} ex{s['explore']:+6.2f} cf{s['confirm']:+6.2f} "
              f"p{s['p']:.3f} holm{s['holm']:.2f}")
    print("T0", res["T0"])
    print("T4", res["T4"])


if __name__ == "__main__":
    main()
