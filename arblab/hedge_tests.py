"""Hedged two-venue ideas on the 2026 Polymarket US minute data (app/data/xvus1_*.js).

Every idea here holds both teams, or sells back on the same venue, so none of them is a one-sided bet:

* ``lock``   Buy team A on one venue and team B on the other, both as taker, when they cost under $1 after fees.
* ``make``   Rest a bid for one team on one venue, priced so that if it fills, buying the other team on the other venue
             right away still locks in ``margin`` cents. Makers pay nothing on Polymarket US and 0.0175 x p x (1-p) on
             Kalshi's game series. Fill: the next minute's ask on that venue is at or below the bid (an ask at or under
             a resting bid can only exist once the bid has traded, so this is a sure fill; fills that touched and bounced
             within the minute are missed).
* ``follow`` Kalshi usually moves first (the Dec 26 recording: Kalshi opened 174 of 197 gaps). When Kalshi's price moves
             ``move`` cents in a minute and Polymarket US still offers the same team ``stale`` cents under Kalshi's mid,
             buy it there, then ``hold`` minutes later either sell it back on Polymarket US or lock it with the other
             team on Kalshi, whichever pays more at that moment.

Clock: the stored Polymarket US history used to line up best with Kalshi's candle one minute *later* (its stamps mark
the start of each minute, Kalshi's the end), which showed Polymarket a minute early and faked locks and lag trades.
The data files are now built with Polymarket US moved one minute later (scripts/pull_crossvenue_us.py,
POLY_US_CLOCK_S); ``offset_check`` confirms the best match is at lag 0. ``load(shift=-1)`` puts the old clock back.

    python -m arblab.hedge_tests                 # every variant, both halves of 2026, Holm-corrected
    python -m arblab.hedge_tests --contracts 1   # Adi's real order size (2% of the bankroll is about 1-2 contracts)
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass

import numpy as np

from . import arb

LEAGUES = ("nba", "nhl", "nfl", "ncaaf", "ncaab")
SPLIT = "2026-07-01"                 # explore on games before, confirm on games from this date
RECENT = "2026-10-01"                # the market as it is now: cross-venue gaps nearly vanished from October
K_TAKER, K_MAKER, P_TAKER, P_MAKER = 0.07, 0.0175, 0.0695, 0.0


# ---------------------------------------------------------------------------------------------- data
@dataclass
class Game:
    date: str
    start: int
    t0: int
    won: int
    kb: np.ndarray       # [2, n] Kalshi YES bid per team, NaN when the book is unusable
    ka: np.ndarray       # [2, n] Kalshi YES ask per team
    pb: np.ndarray       # [2, n] Polymarket US bid per team
    pa: np.ndarray       # [2, n] Polymarket US ask per team
    name: str

    @property
    def n(self) -> int:
        return self.kb.shape[1]

    def ingame(self, i: int) -> bool:
        return self.t0 + 60 * i >= self.start


def _prepare(g: dict, shift: int) -> Game:
    kb = np.array([g["k"][s]["bid"] for s in (0, 1)], float)
    ka = np.array([g["k"][s]["ask"] for s in (0, 1)], float)
    bad = ~((kb > 0) & (ka < 100) & (ka - kb <= 30))
    kb[bad] = np.nan
    ka[bad] = np.nan
    b, a = np.array(g["pb"], float), np.array(g["pa"], float)
    if shift > 0:
        b = np.concatenate([np.full(shift, np.nan), b[:-shift]])
        a = np.concatenate([np.full(shift, np.nan), a[:-shift]])
    elif shift < 0:
        b = np.concatenate([b[-shift:], np.full(-shift, np.nan)])
        a = np.concatenate([a[-shift:], np.full(-shift, np.nan)])
    bad = ~((b > 0) & (a < 100) & (b <= a))
    b[bad] = np.nan
    a[bad] = np.nan
    pb = np.array([b, 100 - a])         # team B's bid is 100 minus team A's ask
    pa = np.array([a, 100 - b])
    return Game(g["date"], g["start"], g["t0"], g["won"], kb, ka, pb, pa, f"{g['names'][0]} v {g['names'][1]}")


def load(leagues=LEAGUES, shift: int = 0) -> list[Game]:
    """Minute games, with Polymarket US moved ``shift`` minutes later (0 = as stored, -1 = the old, wrong clock)."""
    return [_prepare(g, shift) for g in arb.load(list(leagues), step=60, source="us") if "pa" in g]


def offset_check(games: list[Game], lags=range(-2, 3)) -> dict:
    """Mean |Polymarket US mid at i - Kalshi mid at i+lag| for team A in minutes when Kalshi moved 6c+ over 2 minutes.
    The lag with the smallest gap is the true alignment."""
    out = {}
    for L in lags:
        tot = cnt = 0
        for g in games:
            km = (g.kb[0] + g.ka[0]) / 2
            pm = (g.pb[0] + g.pa[0]) / 2
            n = g.n
            i = np.arange(3, n - 3)
            vol = np.abs(km[i + 1] - km[i - 1]) >= 6
            d = np.abs(pm[i] - km[i + L])
            m = vol & ~np.isnan(d)
            tot += d[m].sum()
            cnt += m.sum()
        out[L] = tot / cnt if cnt else math.nan
    return out


# ---------------------------------------------------------------------------------------------- costs
def fee(rate: float, c: float, n: int) -> float:
    """Fee per contract in cents for n contracts at c cents, rounded up to the cent per order."""
    if rate == 0 or c != c:
        return 0.0 if c == c else math.nan
    p = c / 100
    return math.ceil(rate * n * p * (1 - p) * 100 - 1e-9) / n


def kalshi_take(g: Game, s: int, i: int, n: int) -> float:
    """All-in cents to buy team s on Kalshi now: its YES ask or the other team's NO, whichever is cheaper."""
    opts = [c for c in (g.ka[s, i], 100 - g.kb[1 - s, i]) if c == c]
    c = min(opts) if opts else math.nan
    return c + fee(K_TAKER, c, n)


def poly_take(g: Game, s: int, i: int, n: int) -> float:
    c = g.pa[s, i]
    return c + fee(P_TAKER, c, n)


def take(g, venue, s, i, n):
    return kalshi_take(g, s, i, n) if venue == "kalshi" else poly_take(g, s, i, n)


def in_window(g: Game, i: int, window: str) -> bool:
    return window == "all" or (g.ingame(i) if window == "in" else not g.ingame(i))


# ---------------------------------------------------------------------------------------------- ideas
def lock(g: Game, window: str, delay: int, n: int):
    """Taker both legs across venues; filled `delay` minutes after it was seen. One per game."""
    for i in range(g.n - delay):
        if not in_window(g, i, window):
            continue
        for s in (0, 1):
            seen = 100 - poly_take(g, s, i, n) - kalshi_take(g, 1 - s, i, n)
            if not seen >= 1:
                continue
            e = i + delay
            a, b = poly_take(g, s, e, n), kalshi_take(g, 1 - s, e, n)
            if np.isnan(a) or np.isnan(b):
                continue
            return dict(i=i, seen=seen, net=100 - a - b)
    return None


def make(g: Game, venue: str, margin: float, window: str, delay: int, n: int):
    """Rest a bid for team s on `venue`; when it fills, buy the other team on the other venue `delay` minutes after
    the minute in which the fill was seen. One per game."""
    other = "poly" if venue == "kalshi" else "kalshi"
    mrate = K_MAKER if venue == "kalshi" else P_MAKER
    ask = g.ka if venue == "kalshi" else g.pa
    for i in range(g.n - 1 - delay):
        if not in_window(g, i, window):
            continue
        for s in (0, 1):
            hedge = take(g, other, 1 - s, i, n)
            if np.isnan(hedge) or np.isnan(ask[s, i]):
                continue
            room = 100 - hedge - margin
            x = math.floor(room)
            while x >= 1 and x + fee(mrate, x, n) > room + 1e-9:
                x -= 1
            if x < 1 or x >= ask[s, i]:              # can't pay that little, or it would cross (that's `lock`)
                continue
            if not ask[s, i + 1] <= x:                 # NaN means no quote: no fill seen
                continue
            cost = x + fee(mrate, x, n)
            for j in range(i + 1 + delay, min(g.n, i + 7 + delay)):
                h = take(g, other, 1 - s, j, n)
                if not np.isnan(h):
                    return dict(i=i, seen=100 - cost - hedge, net=100 - cost - h, side=s, x=x, hedged=True)
            return dict(i=i, seen=100 - cost - hedge, net=(100 if g.won == s else 0) - cost, side=s, x=x, hedged=False)
    return None


def follow(g: Game, move: float, stale: float, hold: int, delay: int, window: str, n: int):
    """Kalshi moved, Polymarket US hasn't: buy there, close `hold` minutes later. Many per game, never overlapping."""
    out = []
    km = (g.kb[0] + g.ka[0]) / 2
    i = 1
    while i < g.n - delay - hold:
        if not in_window(g, i, window):
            i += 1
            continue
        d = km[i] - km[i - 1]
        if not abs(d) >= move:
            i += 1
            continue
        s = 0 if d > 0 else 1
        kmid = km[i] if s == 0 else 100 - km[i]
        if not poly_take(g, s, i, n) <= kmid - stale:
            i += 1
            continue
        e = i + delay
        buy = g.pa[s, e]
        if np.isnan(buy):
            i += 1
            continue
        cost = buy + fee(P_TAKER, buy, n)
        x = e + hold
        sell = g.pb[s, x] - fee(P_TAKER, g.pb[s, x], n)
        lockv = 100 - kalshi_take(g, 1 - s, x, n)
        exits = [v for v in (sell, lockv) if v == v]
        best = max(exits) if exits else math.nan
        net = (best if not np.isnan(best) else (100 if g.won == s else 0)) - cost
        out.append(dict(i=i, net=net, side=s))
        i = x + 1
    return out


# ---------------------------------------------------------------------------------------------- stats
def stats(rows: list[tuple[str, float]]) -> dict:
    """rows = (game key, net cents). Mean per trade with a game-clustered standard error."""
    if not rows:
        return dict(n=0, games=0, mean=math.nan, t=math.nan, p=math.nan)
    by = {}
    for k, v in rows:
        by.setdefault(k, []).append(v)
    sums = np.array([sum(v) for v in by.values()])
    cnts = np.array([len(v) for v in by.values()])
    N, G = cnts.sum(), len(by)
    mean = sums.sum() / N
    resid = sums - mean * cnts
    se = math.sqrt(G / max(1, G - 1) * (resid ** 2).sum()) / N
    t = mean / se if se > 0 else math.nan
    p = math.erfc(abs(t) / math.sqrt(2)) if t == t else math.nan
    return dict(n=int(N), games=G, mean=mean, t=t, p=p, won=float(np.mean([v > 0 for _, v in rows])))


def holm(ps: list[float]) -> list[float]:
    order = sorted(range(len(ps)), key=lambda k: ps[k] if ps[k] == ps[k] else 1.0)
    adj, run = [1.0] * len(ps), 0.0
    for r, k in enumerate(order):
        p = ps[k] if ps[k] == ps[k] else 1.0
        run = max(run, min(1.0, (len(ps) - r) * p))
        adj[k] = run
    return adj


def variants():
    for w in ("pre", "in"):
        for d in (0, 1):
            yield f"lock  {w:3s} fill +{d}m", "lock", dict(window=w, delay=d)
    for venue in ("poly", "kalshi"):
        for w in ("pre", "in"):
            for m in (1, 3, 5):
                for d in (0, 1):
                    yield f"make  on {venue:6s} {w:3s} margin {m}c hedge +{d}m", "make", dict(venue=venue, margin=m, window=w, delay=d)
    for mv in (5, 10):
        for h in (1, 5):
            yield f"follow Kalshi move {mv:2d}c hold {h}m", "follow", dict(move=mv, stale=2, hold=h, delay=0, window="in")
            yield f"follow Kalshi move {mv:2d}c hold {h}m late", "follow", dict(move=mv, stale=2, hold=h, delay=1, window="in")


FUN = {"lock": lock, "make": make, "follow": follow}


def run(games: list[Game], kind: str, n: int, **kw):
    rows = []
    for gi, g in enumerate(games):
        r = FUN[kind](g, n=n, **kw)
        for t in (r if isinstance(r, list) else [r] if r else []):
            rows.append((gi, g.date, t))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--contracts", type=int, default=10)
    ap.add_argument("--leagues", default=",".join(LEAGUES))
    ap.add_argument("--old-clock", action="store_true", help="put back the old one-minute-early clock (shows the artifact)")
    a = ap.parse_args(argv)
    games = load(a.leagues.split(","), shift=-1 if a.old_clock else 0)
    print(f"{len(games)} games; Polymarket US vs Kalshi mid gap by clock offset:",
          {k: round(v, 2) for k, v in offset_check(games).items()})
    res = []
    for label, kind, kw in variants():
        rows = run(games, kind, a.contracts, **kw)
        A = stats([(gi, t["net"]) for gi, d, t in rows if d < SPLIT])
        B = stats([(gi, t["net"]) for gi, d, t in rows if d >= SPLIT])
        C = stats([(gi, t["net"]) for gi, d, t in rows if d >= RECENT])
        res.append((label, A, B, C))
    adj = holm([B["p"] for _, _, B, _ in res])
    print(f"\n{'variant':44s} {'Jan-Jun n':>9s} {'c/trade':>8s} {'Jul-Dec n':>9s} {'c/trade':>8s} {'t':>6s} {'Holm p':>7s}"
          f" {'Oct-Dec n':>9s} {'c/trade':>8s}")
    for (label, A, B, C), q in zip(res, adj):
        print(f"{label:44s} {A['n']:9d} {A['mean']:8.2f} {B['n']:9d} {B['mean']:8.2f} {B['t']:6.1f} {q:7.3f}"
              f" {C['n']:9d} {C['mean']:8.2f}")
    print(f"\n{len(res)} variants. Cents per contract after fees at {a.contracts} contracts; t is clustered by game.")


if __name__ == "__main__":
    main()
