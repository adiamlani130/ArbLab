"""Close-game swings: how prices move during games, and Adi's "buy one side, lock the other on a swing" strategy.

The idea (Adi, 2026-12-31): buy team A before a close game. Close games swing a lot, so at some point team B gets cheap
enough that buying it locks in a profit whatever happens (A + B + fees < $1). If that moment never comes, you hold A.

Locking with the other team is the same trade as selling A back (a YES on A plus a NO on A always pays $1), so the
strategy is "buy A, sell it as soon as the bid is high enough to clear fees plus m cents, otherwise follow an exit rule".

Why it can't win on fair prices (optional stopping): if prices are fair, a team at p ever reaches u with probability at
most p/u. Buy at 50c, lock at 54c: lock chance 50/54 = 92.6%, gain 4c; miss 7.4%, lose 50c; average 0 before fees. So
the only way it works is if games swing *more* than fair prices allow. ``hit_test`` measures exactly that.

    python -m arblab.swing_tests                  # everything (about 3 minutes), writes results/swings/
    python -m arblab.swing_tests --part swings    # just the descriptive swing tables

Versions were fixed before any result was looked at; see docs/SWINGS.md (pre-registration) for the list.
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path

import numpy as np

from . import data as sdata
from . import hedge_tests as ht

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "swings"
A_LEAGUES = ("nba", "nhl", "nfl", "ncaaf", "ncaab")
B_LEAGUES = ("wnba", "mlb", "epl", "ucl", "laliga", "mls", "ufc", "atp", "wta")
# typical minutes from start to final whistle (scripts/pull_sports.py LEAGUES), used for the "halftime" exit
DUR = dict(nfl=190, ncaaf=205, nba=150, wnba=125, ncaab=125, mlb=170, nhl=155, epl=115, ucl=115, laliga=115,
           mls=115, ufc=20, atp=110, wta=100)
SPLIT_A, RECENT_A = "2026-07-01", "2026-10-01"
K_T, K_M, P_T, P_M = 0.07, 0.0175, 0.0695, 0.0
STRICT = 1   # resting orders fill only if the price trades this many cents through them (0 = a touch counts)


def fee(rate: float, c, n: int = 1):
    """Fee per contract in cents at c cents, rounded up to the cent per order of n contracts (vectorised)."""
    c = np.asarray(c, float)
    return np.ceil(rate * n * (c / 100) * (1 - c / 100) * 100 - 1e-9) / n


# ---------------------------------------------------------------------------------------------- one side of a game
@dataclass
class Side:
    lg: str
    date: str
    gid: int
    won: int                  # 1 if this side's contract paid $1
    step: int                 # minutes per sample
    bid: np.ndarray           # this side's best bid from 30 min before the start (A) / from the start (B); NaN = no book
    ask: np.ndarray
    s0: int                   # index of the start
    pbid: np.ndarray | None = None   # Polymarket US bid / ask for the same side (data A only)
    pask: np.ndarray | None = None
    other: "Side | None" = field(default=None, repr=False)
    t0: int = 0               # unix time of sample 0 (sample i is at t0 + 60 * step * i)
    team: str = ""            # this side's team name as Kalshi lists it

    @property
    def mid(self):
        return (self.bid + self.ask) / 2


def _first(a: np.ndarray):
    """Index of the first True or None."""
    if not a.size:
        return None
    i = int(np.argmax(a))
    return i if a[i] else None


def load_a(leagues=A_LEAGUES) -> list[Side]:
    """Data A: Kalshi + Polymarket US minute books. Each game gives two Sides (team 0 and team 1)."""
    out, gid = [], 0
    for lg in leagues:
        for g in ht.load((lg,)):
            s0 = (g.start - g.t0) // 60
            lo = s0 - 30
            if lo < 0:
                continue
            sides = []
            for s in (0, 1):
                # best price for team s across its own market and the other team's market
                bid = np.fmax(g.kb[s], 100 - g.ka[1 - s])
                ask = np.fmin(g.ka[s], 100 - g.kb[1 - s])
                bad = ~(ask > bid)
                bid, ask = bid.copy(), ask.copy()
                bid[bad] = np.nan
                ask[bad] = np.nan
                won = int(g.won == s)
                sides.append(Side(lg, g.date, gid, won, 1, bid[lo:], ask[lo:], 30, g.pb[s][lo:], g.pa[s][lo:],
                                  t0=g.t0 + 60 * lo, team=g.name.split(" v ")[s]))
            sides[0].other, sides[1].other = sides[1], sides[0]
            out += sides
            gid += 1
    return out


def load_b(leagues=B_LEAGUES) -> list[Side]:
    """Data B: Kalshi 2-minute in-game paths from the start, plus the 5-minute pre-game quote at index 0.

    Two-way sports: side B is the complement of A. Soccer: each team has its own market (a draw pays neither)."""
    idx = sdata.index()
    code = {ch: i for i, ch in enumerate(idx["alphabet"])}
    out, gid = [], 10_000_000
    for lg in leagues:
        meta = idx["leagues"][lg]
        t = sdata.read_js(sdata.DATA / f"sports_{lg}.js")
        ix = {c: i for i, c in enumerate(t["cols"])}
        three = meta["three"]
        for r in t["rows"]:
            g = lambda k: r[ix[k]] if k in ix else None
            from datetime import datetime
            from zoneinfo import ZoneInfo
            date = datetime.fromtimestamp(g("ts"), ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

            def path(pre, bs, as_):
                if not pre:
                    return None
                b = np.array([code.get(ch, np.nan) for ch in bs], float)   # unknown char = no real quote
                a = np.array([code.get(ch, np.nan) for ch in as_], float)
                bad = ~((b > 0) & (a < 100) & (a - b <= 30) & (a > b))
                b[bad] = np.nan
                a[bad] = np.nan
                return np.concatenate([[pre[0]], b]), np.concatenate([[pre[1]], a])

            pA = path(g("pre"), g("b"), g("a"))
            if pA is None:
                continue
            wonA = int(g("won") == 1 and not g("draw"))
            if three:
                pB = path(g("Bpre"), g("Bb"), g("Ba"))
                if pB is None:
                    continue
                wonB = int(not g("won") and not g("draw"))
            else:
                pB = (100 - pA[1], 100 - pA[0])
                wonB = 1 - wonA
            t0 = g("ts") - 60 * meta["step"]       # sample 0 is the pre-game quote, sample 1 the start
            sa = Side(lg, date, gid, wonA, meta["step"], pA[0], pA[1], 1, t0=t0, team=g("A"))
            sb = Side(lg, date, gid, wonB, meta["step"], pB[0], pB[1], 1, t0=t0, team=g("B"))
            sa.other, sb.other = sb, sa
            out += [sa, sb]
            gid += 1
    return out


# ---------------------------------------------------------------------------------------------- part 1: swings
def _pre_mid(s: Side) -> float:
    """Mid just before the start (data B: the 5-minute pre-game quote; data A: last quote in the 5 minutes before)."""
    if s.s0 == 1:
        return float(s.mid[0])
    w = s.mid[s.s0 - 5:s.s0]
    w = w[~np.isnan(w)]
    return float(w[-1]) if w.size else math.nan


def swing_rows(sides: list[Side]) -> list[dict]:
    """One row per game, from the pre-game favourite's side: in-game high/low, lead changes, the loser's best price."""
    rows = []
    for a, b in zip(sides[::2], sides[1::2]):
        pa, pb = _pre_mid(a), _pre_mid(b)
        if pa != pa or pb != pb:
            continue
        s = a if pa >= pb else b
        m = s.mid[s.s0:]
        m = m[~np.isnan(m)]
        if m.size < 10:
            continue
        loser = s.other if s.won else s
        lm = loser.mid[loser.s0:]
        lm = lm[~np.isnan(lm)]
        winner = s if s.won else (s.other if s.other.won else None)
        wl = math.nan
        if winner is not None:
            wm = winner.mid[winner.s0:]
            wm = wm[~np.isnan(wm)]
            wl = float(wm.min()) if wm.size else math.nan
        sign = np.sign(m - 50)
        sign = sign[sign != 0]
        flips = int((np.diff(sign) != 0).sum()) if sign.size > 1 else 0
        rows.append(dict(lg=s.lg, gid=s.gid, date=s.date, p0=_pre_mid(s), won=s.won, hi=float(m.max()),
                         lo=float(m.min()), flips=flips, loser_hi=float(lm.max()) if lm.size else math.nan,
                         winner_lo=wl, vol=float(np.nanmean(np.abs(np.diff(m))) / s.step), step=s.step))
    return rows


def phase_vol(sides: list[Side]) -> dict:
    """Average absolute price change per minute by tenth of the game (favourite's side), all games and toss-ups."""
    acc = {}
    for a, b in zip(sides[::2], sides[1::2]):
        pa, pb = _pre_mid(a), _pre_mid(b)
        if pa != pa or pb != pb:
            continue
        s, p0 = (a, pa) if pa >= pb else (b, pb)
        d = np.abs(np.diff(s.mid[s.s0:])) / s.step
        dur = DUR[s.lg] / s.step
        for k, v in enumerate(d):
            if v != v:
                continue
            dec = min(int(10 * k / dur), 12)
            for key in ("all", "toss") if p0 <= 55 else ("all",):
                x = acc.setdefault((s.lg, key, dec), [0.0, 0])
                x[0] += v
                x[1] += 1
    return {f"{lg}|{key}|{dec}": x[0] / x[1] for (lg, key, dec), x in acc.items() if x[1] > 50}


def reversal(sides: list[Side], move: float = 8.0, horizons=(1, 2, 5, 10, 20)) -> dict:
    """After a one-sample in-game mid move of `move`+ cents (price 15-85c before it), the average further move in
    the same direction after each horizon (minutes). Fair prices: 0. Negative = the swing fades back."""
    acc = {}
    for s in sides[::2]:            # one side per game; the other is the mirror image (soccer: team A only)
        st = s.step
        m = s.mid.copy()
        # A book that vanishes at the end (bid 0 / ask 100 once the result is known) is the settlement price, not a
        # missing value: dropping it would keep only the swings that came back and fake a reversal.
        ok = np.where(~np.isnan(m))[0]
        if not ok.size:
            continue
        m[ok[-1] + 1:] = 100.0 * s.won
        for j in range(1, m.size):
            if m[j] != m[j]:
                m[j] = m[j - 1]
        for j in range(max(s.s0, 1) + 1, ok[-1] + 1):
            x0, x1 = m[j - 1], m[j]
            if x0 != x0 or x1 != x1 or abs(x1 - x0) < move or not (15 <= x0 <= 85):
                continue
            sg = 1 if x1 > x0 else -1
            for h in horizons:
                k = min(j + max(1, round(h / st)), m.size - 1)
                acc.setdefault((s.lg, h), []).append((s.gid, sg * (m[k] - x1)))
            acc.setdefault((s.lg, "end"), []).append((s.gid, sg * (100.0 * s.won - x1)))
    out = {}
    for (lg, h), v in acc.items():
        gids = np.array([g for g, _ in v])
        x = np.array([y for _, y in v])
        # standard error clustered by game
        u, inv = np.unique(gids, return_inverse=True)
        sums = np.bincount(inv, weights=x - x.mean())
        se = math.sqrt((sums ** 2).sum()) / len(x)
        out[f"{lg}|{h}"] = (float(x.mean()), float(se), len(x), int(len(u)))
    return out


def hit_test(sides: list[Side], ups=(3, 5, 10, 15, 20, 30)) -> list[dict]:
    """Did each side's price ever reach start + d during the game, against the fair-price rule p/(p+d)?

    Start = mid at the start. A side that won reached 100 by definition. Minute sampling and jumps both push the
    observed rate *below* p/u even when prices are fair, so observed > fair is the evidence Adi's idea needs."""
    rows = []
    for s in sides:
        m = s.mid[s.s0:]
        p0 = m[0] if m.size and m[0] == m[0] else np.nan
        if not (p0 == p0) or not (5 <= p0 <= 95):
            continue
        mm = m[~np.isnan(m)]
        hi = 100.0 if s.won else mm.max()
        for d in ups:
            u = p0 + d
            if u >= 99:
                continue
            rows.append(dict(lg=s.lg, gid=s.gid, date=s.date, p0=p0, d=d, hit=int(hi >= u), fair=p0 / u,
                             toss=int(35 <= p0 <= 65)))
    return rows


# ---------------------------------------------------------------------------------------------- part 2: strategy
@dataclass(frozen=True)
class V:
    fam: str            # core | polyus | dip
    side: str           # fav | dog
    close: str          # all | toss
    entry: str          # taker | maker | dip5 | dip10
    m: int              # lock margin after fees (cents)
    leg: str            # taker | maker | pmaker (resting on Polymarket US)
    exit: str           # hold | half | stop20
    size: str           # one | split

    def key(self):
        return f"{self.fam}:{self.side}:{self.close}:{self.entry}:m{self.m}:{self.leg}:{self.exit}:{self.size}"


def variants_a() -> list[V]:
    out = [V("core", sd, cl, en, m, lg, ex, sz) for sd, cl, en, m, lg, ex, sz in
           product(("fav", "dog"), ("all", "toss"), ("taker", "maker"), (3, 10), ("taker", "maker"),
                   ("hold", "half", "stop20"), ("one", "split"))]
    out += [V("polyus", sd, "toss", "maker", m, "pmaker", "half", sz) for sd in ("fav", "dog") for m in (3, 10)
            for sz in ("one", "split")]
    out += [V("dip", "any", "toss", en, m, lg, ex, "one") for en in ("dip5", "dip10") for m in (3, 10)
            for lg in ("taker", "maker") for ex in ("hold", "half")]
    return out


def variants_b() -> list[V]:
    return [V("core", sd, cl, "taker", m, lg, ex, sz) for sd, cl, m, lg, ex, sz in
            product(("fav", "dog"), ("all", "toss"), (3, 10), ("taker", "maker"), ("hold", "half", "stop20"),
                    ("one", "split"))]


def _entry(s: Side, v: V):
    """(fill index, cost incl. fee, decision mid) or None. Uses only quotes up to the decision/fill."""
    if s.s0 == 1:                                   # data B: only the 5-minute pre-game quote
        b, a = s.bid[0], s.ask[0]
        if a != a:
            return None
        return 0, a + float(fee(K_T, a)), (a + b) / 2
    if v.entry == "taker":
        w = s.ask[s.s0 - 5:s.s0]
        ok = np.where(~np.isnan(w))[0]
        if not ok.size:
            return None
        j = s.s0 - 5 + ok[0]
        a = s.ask[j]
        return j, a + float(fee(K_T, a)), (s.bid[j] + a) / 2
    if v.entry == "maker":
        x = s.bid[0]                                # bid placed 30 minutes before the start
        if x != x:
            return None
        later = s.ask[1:s.s0]
        f = _first(later <= x - STRICT)                  # strict: someone sold through our bid
        if f is None:
            return None
        return 1 + f, x + float(fee(K_M, x)), (s.bid[0] + s.ask[0]) / 2
    return None


def _decide_mid(s: Side, v: V):
    """Mid used to call favourite / toss-up, at the moment the entry decision is made."""
    if s.s0 == 1:
        return (s.bid[0] + s.ask[0]) / 2
    j = 0 if v.entry == "maker" else s.s0 - 5
    return (s.bid[j] + s.ask[j]) / 2


def _lock_after(s: Side, j0: int, cost: float, m: int, leg: str, stop_ix: int | None, end_ix: int):
    """First sample in (j0, end) where a lock of >= m cents fills; returns (index, locked profit) or None."""
    b = s.bid[j0 + 1:end_ix]
    if leg == "taker":
        net = b - fee(K_T, b) - cost
        sig = net >= m
        # signal at k, limit sell at bid[k] fills at k+1 only if bid[k+1] >= bid[k]
        ok = sig[:-1] & (b[1:] >= b[:-1])
        k = _first(np.nan_to_num(ok, nan=0).astype(bool))
        if k is None:
            return None
        return j0 + 2 + k, float(b[k] - fee(K_T, b[k]) - cost)
    if leg == "maker":
        xs = np.arange(1, 100)
        okx = xs - fee(K_M, xs) - cost >= m
        if not okx.any():
            return None
        x = float(xs[np.argmax(okx)])
        k = _first(np.nan_to_num(b >= x + STRICT, nan=0).astype(bool))   # strict: bid traded through our resting offer
        if k is None:
            return None
        return j0 + 1 + k, float(x - fee(K_M, x) - cost)
    if leg == "pmaker":
        # resting bid for the OTHER team on Polymarket US at y = 100 - x (maker fee 0); fills if its ask goes below y
        if s.other is None or s.other.pask is None:
            return None
        pa = s.other.pask[j0 + 1:end_ix]
        ys = np.arange(1, 100)
        oky = 100 - ys - cost >= m
        if not oky.any():
            return None
        y = float(ys[oky][-1])                       # highest bid that still locks m
        k = _first(np.nan_to_num(pa <= y - STRICT, nan=0).astype(bool))
        if k is None:
            return None
        return j0 + 1 + k, float(100 - y - cost)
    raise ValueError(leg)


def _exit(s: Side, j0: int, cost: float, exit_: str, until: int):
    """What an unlocked contract is worth: held to settlement, sold at halftime, or stopped out."""
    if exit_ == "hold":
        return 100 * s.won - cost, "held"
    if exit_ == "half":
        b = s.bid[until:until + 4]
        b = b[~np.isnan(b)]
        if b.size:
            return float(b[0] - fee(K_T, b[0]) - cost), "halftime"
        return 100 * s.won - cost, "held"
    raise ValueError(exit_)


def run_one(s: Side, v: V):
    """Net cents per contract for one side of one game under version v, plus what happened. None = no trade."""
    if v.fam == "dip":
        return run_dip(s, v)
    dm = _decide_mid(s, v)
    if dm != dm:
        return None
    if (v.side == "fav") != (dm > 50) and dm != 50:
        return None
    if dm == 50 and v.side == "dog":
        return None
    if v.close == "toss" and not (dm <= 55 if dm >= 50 else dm >= 45):
        return None
    e = _entry(s, v)
    if e is None:
        return None
    j0, cost, _ = e
    n = s.bid.size
    half = min(n - 1, s.s0 + int(DUR[s.lg] / 2 / s.step)) if v.exit == "half" else n
    stop_k = None
    if v.exit == "stop20":
        b = s.bid[j0 + 1:]
        sk = _first(np.nan_to_num(b <= cost - 20, nan=0).astype(bool))   # 20c under what was paid all-in
        if sk is not None and j0 + 2 + sk < n:
            stop_k = j0 + 2 + sk                   # signal at the dip, market sell at the next sample's bid
    end = half if v.exit == "half" else (stop_k if stop_k is not None else n)
    targets = (v.m,) if v.size == "one" else (v.m, 2 * v.m)
    res, last = [], -1
    for m in targets:
        lk = _lock_after(s, j0, cost, m, v.leg, stop_k, end)
        if lk is not None:
            res.append((lk[1], "locked"))
            last = max(last, lk[0])
        elif v.exit == "stop20" and stop_k is not None:
            b = s.bid[stop_k]
            if b != b:
                res.append((100 * s.won - cost, "held"))
            else:
                res.append((float(b - fee(K_T, b) - cost), "stopped"))
        else:
            res.append(_exit(s, j0, cost, "hold" if v.exit == "stop20" else v.exit, half))
    pnl = float(np.mean([r[0] for r in res]))
    return pnl, res[0][1], [r[1] for r in res], last


def run_dip(s: Side, v: V):
    """Toss-ups only, no pre-game buy: in the first half, buy the first team whose ask falls d below its own
    pre-game mid (signal at k, limit buy at ask[k] fills at k+1 if the ask is still there), then lock m."""
    pre = (s.bid[s.s0 - 5] + s.ask[s.s0 - 5]) / 2
    if pre != pre or not (45 <= pre <= 55):
        return None
    d = 5 if v.entry == "dip5" else 10
    half = min(s.bid.size - 1, s.s0 + int(DUR[s.lg] / 2 / s.step))
    best = None
    for side in (s, s.other):
        pm = (side.bid[side.s0 - 5] + side.ask[side.s0 - 5]) / 2
        a = side.ask[side.s0:half]
        sig = a <= pm - d
        ok = sig[:-1] & (a[1:] <= a[:-1])
        k = _first(np.nan_to_num(ok, nan=0).astype(bool))
        if k is not None and (best is None or k < best[0]):
            best = (k, side)
    if best is None:
        return None
    k, side = best
    j0 = side.s0 + k + 1
    px = side.ask[j0 - 1]
    cost = px + float(fee(K_T, px))
    lk = _lock_after(side, j0, cost, v.m, v.leg, None, half if v.exit == "half" else side.bid.size)
    if lk is not None:
        return lk[1], "locked", ["locked"], lk[0]
    r = _exit(side, j0, cost, v.exit, half)
    return r[0], r[1], [r[1]], -1


def evaluate(sides: list[Side], vs: list[V], split_of) -> list[dict]:
    """Every version on every game. Dip versions run once per game (they pick the team themselves)."""
    out = []
    for v in vs:
        rows = []
        seen = set()
        for s in sides:
            if v.fam == "dip":
                if s.gid in seen:
                    continue
                seen.add(s.gid)
            r = run_one(s, v)
            if r is None:
                continue
            rows.append((s.date, s.lg, r[0], r[1]))
        out.append(summarise(v, rows, split_of))
    return out


def _t(x):
    x = np.asarray(x, float)
    if x.size < 5:
        return math.nan, math.nan, math.nan
    mu, se = x.mean(), x.std(ddof=1) / math.sqrt(x.size)
    t = mu / se if se > 0 else 0.0
    p = math.erfc(abs(t) / math.sqrt(2))
    return float(mu), float(t), float(p)


def summarise(v: V, rows, split_of) -> dict:
    pnl = np.array([r[2] for r in rows], float)
    what = np.array([r[3] for r in rows])
    halves = np.array([split_of(r[0], r[1]) for r in rows])
    miss = what != "locked"
    mu, t, p = _t(pnl)
    d = dict(key=v.key(), fam=v.fam, side=v.side, close=v.close, entry=v.entry, m=v.m, leg=v.leg, exit=v.exit,
             size=v.size, n=int(pnl.size), locked=float((~miss).mean()) if pnl.size else math.nan,
             never=float(miss.mean()) if pnl.size else math.nan,
             miss_avg=float(pnl[miss].mean()) if miss.any() else math.nan,
             lock_avg=float(pnl[~miss].mean()) if (~miss).any() else math.nan,
             net=mu, t=t, p=p)
    for h in ("explore", "confirm", "now"):
        sel = halves == h if h != "now" else np.array([r[0] >= RECENT_A for r in rows])
        d[h] = _t(pnl[sel])[0] if sel.any() else math.nan
        d["n_" + h] = int(sel.sum())
    return d


def frictionless(sides: list[Side], margins=(3, 5, 10, 20), exits=("hold", "half", "stop20")) -> list[dict]:
    """Adi's strategy at the mid price with no fees and no spread: buy at the pre-game mid, lock as soon as the mid
    is m above it, otherwise exit. On fair prices this averages exactly 0 (optional stopping), whatever the swings.
    Clearly above 0 = games swing back more than prices say; this is the test the idea lives or dies on."""
    rows = []
    for a, b in zip(sides[::2], sides[1::2]):
        for s in (a, b):
            p0 = _pre_mid(s)
            if p0 != p0 or not (5 <= p0 <= 95):
                continue
            m = s.mid[s.s0:].copy()
            ok = np.where(~np.isnan(m))[0]
            if ok.size < 5:
                continue
            m[ok[-1] + 1:] = 100.0 * s.won
            for j in range(1, m.size):
                if m[j] != m[j]:
                    m[j] = m[j - 1]
            if m[0] != m[0]:
                m[0] = p0
            half = min(m.size - 1, int(DUR[s.lg] / 2 / s.step))
            for mg in margins:
                for ex in exits:
                    end = half if ex == "half" else m.size
                    hit = _first(m[:end] >= p0 + mg)
                    stop = _first(m[:end] <= p0 - 20) if ex == "stop20" else None
                    if hit is not None and (stop is None or hit < stop):
                        v = m[hit] - p0
                    elif stop is not None:
                        v = m[stop] - p0
                    elif ex == "half":
                        v = m[half] - p0
                    else:
                        v = 100.0 * s.won - p0
                    rows.append(dict(lg=s.lg, gid=s.gid, date=s.date, fav=int(p0 > 50), toss=int(45 <= p0 <= 55),
                                     m=mg, exit=ex, v=float(v), locked=int(hit is not None and (stop is None or hit < stop))))
    return rows


def holm(ps):
    order = sorted(range(len(ps)), key=lambda i: (ps[i] if ps[i] == ps[i] else 1.0))
    adj, run = [1.0] * len(ps), 0.0
    for r, i in enumerate(order):
        p = ps[i] if ps[i] == ps[i] else 1.0
        run = max(run, min(1.0, (len(ps) - r) * p))
        adj[i] = run
    return adj


# ---------------------------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("all", "swings", "strategy"), default="all")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    A = load_a()
    B = load_b()
    print(f"data A: {len(A) // 2} games, data B: {len(B) // 2} games")
    res = {}
    if args.part in ("all", "swings"):
        res["swing_rows"] = swing_rows(A) + swing_rows(B)
        res["phase_vol"] = {**phase_vol(A), **phase_vol(B)}
        res["reversal"] = {**reversal(A), **reversal(B)}
        res["hit"] = hit_test(A) + hit_test(B)
        res["frictionless"] = frictionless(A) + frictionless(B)
    if args.part in ("all", "strategy"):
        med = {}
        for s in B:
            med.setdefault(s.lg, []).append(s.date)
        med = {lg: sorted(v)[len(v) // 2] for lg, v in med.items()}
        split_a = lambda date, lg: "explore" if date < SPLIT_A else "confirm"
        split_b = lambda date, lg: "explore" if date < med[lg] else "confirm"
        ra = evaluate(A, variants_a(), split_a)
        rb = evaluate(B, variants_b(), split_b)
        for r, a in zip(ra, holm([r["p"] for r in ra])):
            r["holm"] = a
        for r, a in zip(rb, holm([r["p"] for r in rb])):
            r["holm"] = a
        res["strategy_a"], res["strategy_b"] = ra, rb
        res["split_b"] = med
    with open(OUT / f"raw_{args.part}.json", "w") as f:          # per-game rows, ~70 MB, git-ignored
        json.dump(res, f, default=float)
    with open(OUT / f"summary_{args.part}.json", "w") as f:
        json.dump(summary(res), f, default=float, indent=1)
    print("wrote", OUT / f"summary_{args.part}.json")


def summary(res: dict) -> dict:
    """The committed results: every strategy version, plus per-league aggregates of the per-game tables."""
    out = {k: res[k] for k in ("strategy_a", "strategy_b", "split_b", "phase_vol", "reversal") if k in res}
    if "hit" in res:
        acc = {}
        for h in res["hit"]:
            for key in ((h["lg"], h["d"], "all"), ("ALL", h["d"], "all")) + (
                    ((h["lg"], h["d"], "toss"), ("ALL", h["d"], "toss")) if h["toss"] else ()):
                a = acc.setdefault("|".join(map(str, key)), [0, 0.0, 0])
                a[0] += h["hit"]
                a[1] += h["fair"]
                a[2] += 1
        out["hit"] = {k: dict(n=n, observed=o / n, fair=f / n) for k, (o, f, n) in acc.items()}
    if "frictionless" in res:
        acc = {}
        for r in res["frictionless"]:
            for lg in (r["lg"], "ALL"):
                for cl in ("all", "toss") if r["toss"] else ("all",):
                    half = "explore" if r["date"] < SPLIT_A else "confirm"
                    for h in ("both", half):
                        acc.setdefault(f"{lg}|{cl}|m{r['m']}|{r['exit']}|{h}", []).append((r["v"], r["locked"]))
        out["frictionless"] = {k: dict(n=len(v), net=float(np.mean([x for x, _ in v])),
                                       se=float(np.std([x for x, _ in v]) / math.sqrt(len(v))),
                                       locked=float(np.mean([y for _, y in v]))) for k, v in acc.items()}
    if "swing_rows" in res:
        acc = {}
        for r in res["swing_rows"]:
            for cl in ("all", "toss") if r["p0"] <= 55 else ("all",):
                acc.setdefault(f"{r['lg']}|{cl}", []).append(r)
        out["swings"] = {k: dict(n=len(v), median_range=float(np.median([r["hi"] - r["lo"] for r in v])),
                                 lead_changes=float(np.mean([r["flips"] for r in v])),
                                 loser_hi_70=float(np.nanmean([r["loser_hi"] >= 70 for r in v])),
                                 loser_hi_80=float(np.nanmean([r["loser_hi"] >= 80 for r in v])),
                                 loser_hi_90=float(np.nanmean([r["loser_hi"] >= 90 for r in v])))
                         for k, v in acc.items()}
    return out


if __name__ == "__main__":
    main()
