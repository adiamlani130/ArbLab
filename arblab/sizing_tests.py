"""Position sizing on both sides of one game: can uneven stakes leave a profit whichever team wins?

Adi's question (2026-12-31): put less on the underdog and more on the favorite (or the other way), sized so you
"make just enough to profit if they win or lose". This module tests that on the 2026 Kalshi + Polymarket US minute
books (app/data/xvus1_*.js, the same data as hedge_tests) and tests the sizing rules people use around it.

The algebra comes first, because it decides most of the answer. Buy ``a`` contracts of team A at all-in cost ``x``
and ``b`` of team B at ``y`` (cents, fees included; a contract pays 100 if its team wins). Total cost
``C = a*x + b*y``. You profit whichever team wins only if ``100*a > C`` and ``100*b > C``. Multiply the first by
``x``, the second by ``y`` and add: ``100*C > (x + y) * C``, so ``x + y < 100``. Uneven sizes cannot turn a pair that
costs a dollar or more into a sure profit; they only move the loss from one outcome to the other. When
``x + y < 100`` the best sure profit comes from equal *payouts* (a = b), which is just the plain lock.

Studies (cents per contract of the first leg, after fees, taker fills; explore Jan-Jun 2026, confirm Jul-Dec,
show Oct-Dec separately because cross-venue gaps nearly vanished then; Holm across every variant):

* ``pair``    Both teams at the same minute just before the start, each on its cheaper venue. For every
              size pair (a, b) from 1 to 20 contracts, is there any that profits whichever team wins? And what do
              the usual uneven splits pay on average (2:1 favorite, 2:1 underdog, "just enough on the dog to get
              the stake back if it wins")?
* ``hedge``   Buy one team before the start (the favorite or the underdog, 10 contracts), then in the game buy the
              other team when a trigger fires, sized four ways: hold (no hedge), equal payout ("green up"), half,
              and "break-even" (just enough so you lose nothing if the hedge team wins, and keep the upside if
              your first team wins). Triggers: a lock of 0/5/10c appears, or the first team's price fell 20/35c
              (a stop). Filled one minute after the trigger, as in hedge_tests.
* ``dollars`` One side only, $1 at a time: favorite vs underdog before the start. Mechanisms that predict the
              favorite loses less per dollar: the fee is 0.07*p*(1-p) per contract, which is 7%*(1-p) of the
              money staked (5.6% at 20c, 1.4% at 80c), and the favorite-longshot bias (cheap contracts win less
              often than their price; Snowberg and Wolfers 2010; Burgi, Deng and Whelan 2025 on Kalshi).
* ``rounding`` Kalshi rounds each order's fee up to the cent, so the number of contracts per order changes the
              fee per contract. A table of the fee per contract by order size.

    python -m arblab.sizing_tests            # all studies
    python -m arblab.sizing_tests --only hedge
"""
from __future__ import annotations

import argparse
import math

import numpy as np

from . import hedge_tests as H

N0 = 10                     # first-leg contracts in the hedge study (enough to size the hedge in steps)


# ---------------------------------------------------------------------------------------------- helpers
def start_index(g: H.Game) -> int:
    return max(0, min(g.n, (g.start - g.t0 + 59) // 60))


def best_take(g: H.Game, s: int, i: int, n: int, venues: str) -> tuple[float, str]:
    """All-in cost (cents, fee included at n contracts) to buy team s at minute i, cheapest allowed venue."""
    k = H.kalshi_take(g, s, i, n)
    if venues == "kalshi":
        return k, "kalshi"
    p = H.poly_take(g, s, i, n)
    opts = [(c, v) for c, v in ((k, "kalshi"), (p, "poly")) if c == c]
    return min(opts) if opts else (math.nan, "")


def kmid(g: H.Game, s: int, i: int) -> float:
    return (g.kb[s, i] + g.ka[s, i]) / 2


def pregame_minute(g: H.Game, venues: str, n: int = 1, back: int = 30) -> int | None:
    """Last minute before the start (within `back` minutes) where both teams can be bought."""
    s0 = start_index(g)
    for i in range(s0 - 1, max(-1, s0 - 1 - back), -1):
        if i < g.n and all(best_take(g, s, i, n, venues)[0] == best_take(g, s, i, n, venues)[0] for s in (0, 1)) \
                and kmid(g, 0, i) == kmid(g, 0, i):
            return i
    return None


def fav_side(g: H.Game, i: int, venues: str = "both") -> int:
    """The team that costs more right now (Kalshi's two books can disagree, so compare all-in costs)."""
    return 0 if best_take(g, 0, i, 1, venues)[0] >= best_take(g, 1, i, 1, venues)[0] else 1


# ---------------------------------------------------------------------------------------------- pair study
def pair_rows(games, venues="both"):
    """One row per game: costs of favorite and underdog at the last pre-start minute, and the outcome."""
    out = []
    for gi, g in enumerate(games):
        i = pregame_minute(g, venues)
        if i is None:
            continue
        f = fav_side(g, i, venues)
        out.append(dict(gi=gi, g=g, i=i, f=f, fav_won=int(g.won == f)))
    return out


def pair_payoff(g, i, f, a, b, venues):
    """Net cents for a contracts of the favorite and b of the underdog, (if fav wins, if dog wins)."""
    x = best_take(g, f, i, a, venues)[0] if a else 0.0
    y = best_take(g, 1 - f, i, b, venues)[0] if b else 0.0
    C = a * x + b * y
    return 100 * a - C, 100 * b - C, C


SPLITS = {
    "equal 10 fav + 10 dog": lambda x, y: (10, 10),
    "2:1 favorite (10 fav + 5 dog)": lambda x, y: (10, 5),
    "2:1 underdog (5 fav + 10 dog)": lambda x, y: (5, 10),
    "dog just covers stake (10 fav + b dog)": lambda x, y: (10, max(1, math.ceil(10 * x / max(1e-9, 100 - y)))),
}


def pair_study(games, venues="both"):
    rows = pair_rows(games, venues)
    sure_any = sure_equal = 0
    sums = []
    for r in rows:
        g, i, f = r["g"], r["i"], r["f"]
        x1, y1 = best_take(g, f, i, 1, venues)[0], best_take(g, 1 - f, i, 1, venues)[0]
        sums.append(x1 + y1)
        found = False
        for a in range(1, 21):
            for b in range(1, 21):
                w1, w2, _ = pair_payoff(g, i, f, a, b, venues)
                if w1 > 0 and w2 > 0:
                    found = True
                    break
            if found:
                break
        sure_any += found
        w1, w2, _ = pair_payoff(g, i, f, 10, 10, venues)
        sure_equal += (w1 > 0 and w2 > 0)
    res = dict(games=len(rows), sure_any=sure_any, sure_equal=sure_equal, pair_cost=np.array(sums))
    # average result of each split, per game, in cents and as % of money staked
    res["splits"] = {}
    for name, fn in SPLITS.items():
        per = []
        for r in rows:
            g, i, f = r["g"], r["i"], r["f"]
            x, y = best_take(g, f, i, 1, venues)[0], best_take(g, 1 - f, i, 1, venues)[0]
            a, b = fn(x, y)
            w1, w2, C = pair_payoff(g, i, f, a, b, venues)
            net = w1 if r["fav_won"] else w2
            per.append((r["gi"], r["g"].date, net, C, w1, w2))
        res["splits"][name] = per
    return res


# ---------------------------------------------------------------------------------------------- hedge study
TRIGGERS = [("lock 0c", ("lock", 0)), ("lock 5c", ("lock", 5)), ("lock 10c", ("lock", 10)),
            ("stop 20c", ("stop", 20)), ("stop 35c", ("stop", 35))]
SIZES = ("equal", "half", "breakeven")


def hedge_size(rule, n, x, y):
    if rule == "equal":
        return n
    if rule == "half":
        return max(1, n // 2)
    if rule == "breakeven":            # smallest b with b*100 >= n*x + b*y: lose nothing if the hedge team wins
        return min(3 * n, max(1, math.ceil(n * x / max(1e-9, 100 - y))))
    raise ValueError(rule)


def hedge_game(g, entry, trig, rule, venues, n=N0, delay=1):
    """Returns dict(net, hedged, b) for one game or None if no entry."""
    i = pregame_minute(g, venues, n)
    if i is None:
        return None
    f = fav_side(g, i, venues)
    s = f if entry == "fav" else 1 - f
    x = best_take(g, s, i, n, venues)[0]
    e0 = kmid(g, s, i)
    kind, m = trig
    hedged, b, y = False, 0, 0.0
    if rule != "hold":
        for j in range(start_index(g), g.n - delay):
            if kind == "lock":
                yj = best_take(g, 1 - s, j, n, venues)[0]
                fire = yj == yj and x + yj <= 100 - m
            else:
                mj = kmid(g, s, j)
                fire = mj == mj and e0 - mj >= m
            if not fire:
                continue
            jj = j + delay
            y1 = best_take(g, 1 - s, jj, 1, venues)[0]
            if y1 != y1:
                continue
            b = hedge_size(rule, n, x, y1)
            y = best_take(g, 1 - s, jj, b, venues)[0]
            hedged = True
            break
    C = n * x + b * y
    net = (100 * n if g.won == s else 100 * b) - C
    return dict(net=net / n, hedged=hedged, b=b, cost=C)


def hedge_variants():
    for venues in ("kalshi", "both"):
        for entry in ("fav", "dog"):
            yield f"{entry} {venues:6s} hold", (entry, ("lock", 0), "hold", venues)
            for tl, trig in TRIGGERS:
                for rule in SIZES:
                    yield f"{entry} {venues:6s} {tl:8s} {rule}", (entry, trig, rule, venues)


# ---------------------------------------------------------------------------------------------- dollars study
def dollar_rows(games, side, venues="kalshi"):
    """$1 on one side before the start: (game, date, net cents per $1 staked, price)."""
    out = []
    for gi, g in enumerate(games):
        i = pregame_minute(g, venues)
        if i is None:
            continue
        f = fav_side(g, i, venues)
        s = f if side == "fav" else 1 - f
        c1 = best_take(g, s, i, 1, venues)[0]
        n = max(1, int(round(100 / c1)))          # about $1 of contracts
        c = best_take(g, s, i, n, venues)[0]
        win = 100 * n if g.won == s else 0
        out.append((gi, g.date, (win - n * c) / (n * c) * 100, kmid(g, s, i)))
    return out


# ---------------------------------------------------------------------------------------------- rounding table
def rounding_table(prices=(10, 20, 30, 50, 70, 80, 90), sizes=(1, 2, 3, 4, 5, 10, 20)):
    rows = []
    for c in prices:
        fair = 0.07 * c / 100 * (1 - c / 100) * 100
        rows.append((c, fair, [H.fee(H.K_TAKER, c, n) for n in sizes]))
    return sizes, rows


# ---------------------------------------------------------------------------------------------- report
def _three(rows):
    """rows = (gi, date, value). Stats for Jan-Jun, Jul-Dec, Oct-Dec."""
    A = H.stats([(gi, v) for gi, d, v in rows if d < H.SPLIT])
    B = H.stats([(gi, v) for gi, d, v in rows if d >= H.SPLIT])
    C = H.stats([(gi, v) for gi, d, v in rows if d >= H.RECENT])
    return A, B, C


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", choices=("pair", "hedge", "dollars", "rounding"))
    ap.add_argument("--leagues", default=",".join(H.LEAGUES))
    a = ap.parse_args(argv)
    games = H.load(a.leagues.split(","))
    print(f"{len(games)} games with Kalshi and Polymarket US minute books\n")
    tests = []        # (label, B p) for Holm across everything

    if a.only in (None, "rounding"):
        sizes, rows = rounding_table()
        print("Kalshi taker fee per contract (cents) by order size; fee rounds up to the cent per order")
        print(f"{'price':>6s} {'exact':>6s} " + " ".join(f"{n:>5d}" for n in sizes))
        for c, fair, fs in rows:
            print(f"{c:5d}c {fair:6.2f} " + " ".join(f"{v:5.2f}" for v in fs))
        print()

    if a.only in (None, "pair"):
        for venues in ("kalshi", "both"):
            r = pair_study(games, venues)
            pc = r["pair_cost"]
            print(f"PAIR ({venues}): {r['games']} games, last minute before start. Favorite + underdog, 1 contract each,"
                  f" fees in: median {np.median(pc):.1f}c, 5th pct {np.percentile(pc, 5):.1f}c,"
                  f" under 100c in {int((pc < 100).sum())} games")
            print(f"  any size pair 1-20 x 1-20 that profits either way: {r['sure_any']} games;"
                  f" equal 10+10 does: {r['sure_equal']}")
            print(f"  {'split':42s} {'Jan-Jun c/game':>14s} {'Jul-Dec':>8s} {'t':>6s} {'Oct-Dec':>8s}"
                  f" {'% stake':>8s} {'lose if fav':>11s} {'lose if dog':>11s}")
            for name, per in r["splits"].items():
                A, B, C = _three([(gi, d, net) for gi, d, net, *_ in per])
                stake = np.mean([c for *_, c, _, _ in per])
                lf = np.mean([w1 < 0 for *_, w1, _ in per]) * 100
                ld = np.mean([w2 < 0 for *_, w2 in per]) * 100
                print(f"  {name:42s} {A['mean']:14.1f} {B['mean']:8.1f} {B['t']:6.1f} {C['mean']:8.1f}"
                      f" {100 * np.mean([net / c for _, _, net, c, *_ in per]):7.2f}% {lf:10.0f}% {ld:10.0f}%")
                tests.append((f"pair {venues} {name}", B["p"]))
            print()

    if a.only in (None, "hedge"):
        print(f"HEDGE: buy {N0} contracts of one team before the start, hedge in the game. Cents per first-leg contract.")
        print(f"{'variant':34s} {'Jan-Jun':>8s} {'Jul-Dec':>8s} {'t':>6s} {'Oct-Dec':>8s} {'hedged':>7s}"
              f" {'avg b':>6s} {'SD/game':>8s} {'lost':>5s}")
        res = []
        for label, (entry, trig, rule, venues) in hedge_variants():
            rows = []
            for gi, g in enumerate(games):
                t = hedge_game(g, entry, trig, rule, venues)
                if t:
                    rows.append((gi, g.date, t))
            A, B, C = _three([(gi, d, t["net"]) for gi, d, t in rows])
            hed = np.mean([t["hedged"] for *_, t in rows]) * 100
            bb = np.mean([t["b"] for *_, t in rows if t["hedged"]]) if hed else 0
            sd = np.std([t["net"] for *_, t in rows])
            lost = np.mean([t["net"] < 0 for *_, t in rows]) * 100
            res.append((label, A, B, C, hed, bb, sd, lost))
            tests.append((f"hedge {label}", B["p"]))
            print(f"{label:34s} {A['mean']:8.2f} {B['mean']:8.2f} {B['t']:6.1f} {C['mean']:8.2f} {hed:6.0f}%"
                  f" {bb:6.1f} {sd:8.1f} {lost:4.0f}%")
        print()

    if a.only in (None, "dollars"):
        print("DOLLARS: about $1 on one side, last minute before start. Net cents per $1 staked.")
        for venues in ("kalshi", "both"):
            for side in ("fav", "dog"):
                rows = dollar_rows(games, side, venues)
                A, B, C = _three([(gi, d, v) for gi, d, v, _ in rows])
                tests.append((f"dollars {venues} {side}", B["p"]))
                print(f"  {side} {venues:6s}  Jan-Jun {A['mean']:6.2f} (n {A['n']})  Jul-Dec {B['mean']:6.2f}"
                      f" t {B['t']:5.1f}  Oct-Dec {C['mean']:6.2f}")
            # by price band on Kalshi, all of 2026
        rows = dollar_rows(games, "fav", "kalshi") + dollar_rows(games, "dog", "kalshi")
        print("  by price band (Kalshi), net cents per $1:")
        for lo, hi in ((1, 20), (20, 35), (35, 50), (50, 65), (65, 80), (80, 99)):
            A, B, C = _three([(gi, d, v) for gi, d, v, p in rows if lo <= p < hi])
            tests.append((f"dollars band {lo}-{hi}", B["p"]))
            print(f"    {lo:2d}-{hi:2d}c  Jan-Jun n {A['n']:5d} {A['mean']:7.2f}   Jul-Dec n {B['n']:5d} {B['mean']:7.2f}"
                  f" t {B['t']:5.1f}   Oct-Dec {C['mean']:7.2f}")
        print()

    if tests:
        adj = H.holm([p for _, p in tests])
        best = sorted(zip(tests, adj), key=lambda t: t[1])[:5]
        print(f"{len(tests)} variants tested. Losing variants also show small p values; only a POSITIVE mean counts.")
        print("Smallest Holm-adjusted p on Jul-Dec:")
        for (label, p), q in best:
            print(f"  {label:50s} raw p {p:.4f}  Holm {q:.3f}")


if __name__ == "__main__":
    main()
