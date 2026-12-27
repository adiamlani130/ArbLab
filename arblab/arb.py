"""Two-venue strategy backtests: the Python mirror of the Arb lab's engine (app/arbengine.js).

Same games, same rules, same numbers as the browser; tests/test_arb.py runs both and compares them trade by trade.
Use it from a terminal or a notebook to sweep settings the page can't:

    from arblab import arb
    games = arb.load(["nba", "nhl"])                          # 5-minute grid; arb.load(..., step=60) for 1-minute
    trades = arb.run(games, "lock", legA="best", legB="best", minEdge=1, delay=0)
    print(arb.summary(trades, contracts=10))

A game holds Kalshi's bid and ask on both team markets and Polymarket's price for team A, in cents, on one grid
that starts an hour before the scheduled start. Every decision reads only the past; orders fill `delay` samples
later. The international Polymarket history has no bid or ask, so buying there costs its price plus `halfSpread`;
the Polymarket US data (`arb.load(..., source="us")`) has the real best bid and ask, so no spread is assumed.
"""
from __future__ import annotations

import math
from pathlib import Path

from .data import read_js
from .rules import js_round

NAN = float("nan")
DATA = Path(__file__).resolve().parent.parent / "app" / "data"
INSTRUMENTS = ("kalshi_yes", "kalshi_no", "poly")
DEFAULTS = dict(window="all", delay=1, contracts=10, halfSpread=1, polyFee="us", exec="market", polyBlackout=10)
PARAMS = {
    "lock": dict(legA="best", legB="best", minEdge=1),
    "gap": dict(buyOn="kalshi", gap=4, exit="hold", close=1, hold=30),
    "lag": dict(leader="poly", move=6, lag=4, minutes=10, exit="time", hold=15, close=1),
}


def isnan(x) -> bool:
    return x != x


def sign(x: float) -> float:
    return NAN if x != x else (x > 0) - (x < 0)


# ---------------------------------------------------------------------------------------------- fees
def _ceil_to(x: float, unit: float) -> float:
    return math.ceil(x / unit - 1e-9) * unit


def fee_cents(venue: str, c: float, n: int, o: dict, rate: float) -> float:
    """Fee per contract in cents for an order of n contracts at c cents."""
    if isnan(c):
        return NAN
    p = c / 100
    if venue == "kalshi":
        total = _ceil_to(0.07 * n * p * (1 - p), 0.01)
    elif o["polyFee"] == "us":
        total = _ceil_to(0.0695 * n * p * (1 - p), 0.01)
    elif o["polyFee"] == "intl":
        total = _ceil_to((rate or 0) * n * p * (1 - p), 0.0001)
    else:
        total = 0.0
    return 100 * total / n


# ---------------------------------------------------------------------------------------------- data
def load(leagues, step: int = 300, source: str = "intl") -> list:
    """Games from app/data/xv{5|1}_<league>.js (source "intl": international Polymarket, built by
    scripts/pull_crossvenue.py) or app/data/xvus{5|1}_<league>.js (source "us": Polymarket US with its real bid and
    ask, built by scripts/pull_crossvenue_us.py)."""
    idx = read_js(DATA / "xv_index.js")
    code = {ch: i / 2 for i, ch in enumerate(idx["alphabet"])}
    dec = lambda s: [code.get(ch, NAN) for ch in s]
    tag = "5" if step == 300 else "1"
    games = []
    for lg in leagues:
        path = DATA / f"xv{'us' if source == 'us' else ''}{tag}_{lg}.js"
        if not path.exists():
            continue
        t = read_js(path)
        ix = {c: i for i, c in enumerate(t["cols"])}
        for r in t["rows"]:
            g = lambda k: r[ix[k]]
            games.append(dict(league=lg, step=step, start=g("start"), date=g("date"), names=[g("A"), g("B")],
                              codes=[g("codeA"), g("codeB")], won=g("won"), polyRate=g("poly_fee"), slug=g("slug"),
                              event=g("event"), t0=g("start") - idx["before_min"] * 60,
                              k=[dict(bid=dec(g("kAb")), ask=dec(g("kAa"))), dict(bid=dec(g("kBb")), ask=dec(g("kBa")))],
                              p=dec(g("p")), n=len(g("p")),
                              **({"pb": dec(g("pb")), "pa": dec(g("pa"))} if "pb" in ix else {})))
    return games


# ---------------------------------------------------------------------------------------------- prices
def k_live(g, s, i):
    k = g["k"][s]
    return k["ask"][i] - k["bid"][i] <= 30 and k["bid"][i] > 0 and k["ask"][i] < 100


def has_book(g) -> bool:
    return "pa" in g


def p_live(g, i, o=None):
    """A Polymarket price is usable strictly inside (0, 100) and outside the start blackout: Polymarket clears
    resting orders when a game starts, and the prints in the next minutes are stale or one-off trades.
    With a real book (Polymarket US) it needs a two-sided quote: 0 < bid <= ask < 100."""
    if has_book(g):
        b, a = g["pb"][i], g["pa"][i]
        if not (b > 0 and a < 100 and b <= a):        # NaN fails every comparison
            return False
    elif not 0 < g["p"][i] < 100:
        return False
    t = g["t0"] + i * g["step"]
    return not (o and g["start"] <= t < g["start"] + o["polyBlackout"] * 60)


def poly_mid(g, s, i):
    return g["p"][i] if s == 0 else 100 - g["p"][i]


def venue_of(inst):
    return "poly" if inst == "poly" else "kalshi"


def buy_price(g, inst, s, i, o):
    if inst == "kalshi_yes": return g["k"][s]["ask"][i] if k_live(g, s, i) else NAN
    if inst == "kalshi_no": return 100 - g["k"][1 - s]["bid"][i] if k_live(g, 1 - s, i) else NAN
    if not p_live(g, i, o):
        return NAN
    if has_book(g):
        return g["pa"][i] if s == 0 else 100 - g["pb"][i]
    return min(99.5, poly_mid(g, s, i) + o["halfSpread"])


def sell_price(g, inst, s, i, o):
    if inst == "kalshi_yes": return g["k"][s]["bid"][i] if k_live(g, s, i) else NAN
    if inst == "kalshi_no": return 100 - g["k"][1 - s]["ask"][i] if k_live(g, 1 - s, i) else NAN
    if not p_live(g, i, o):
        return NAN
    if has_book(g):
        return g["pb"][i] if s == 0 else 100 - g["pa"][i]
    return max(0.5, poly_mid(g, s, i) - o["halfSpread"])


def all_in(g, inst, s, i, o):
    c = buy_price(g, inst, s, i, o)
    return c + fee_cents(venue_of(inst), c, o["contracts"], o, g["polyRate"])


def cheapest(g, insts, s, i, o):
    best = (insts[0], NAN)
    for inst in insts:
        c = buy_price(g, inst, s, i, o)
        if c < best[1] or (isnan(best[1]) and not isnan(c)):
            best = (inst, c)
    return best


def mid(g, venue, s, i, o=None):
    if venue == "poly": return poly_mid(g, s, i) if p_live(g, i, o) else NAN
    return (g["k"][s]["bid"][i] + g["k"][s]["ask"][i]) / 2 if k_live(g, s, i) else NAN


def in_window(g, i, w):
    t = g["t0"] + i * g["step"]
    return w == "all" or (t < g["start"] if w == "pre" else t >= g["start"])


# ---------------------------------------------------------------------------------------------- strategies
def lock(g, o):
    """Buy team A on one instrument and team B on another for under 100 cents all-in: locked whoever wins."""
    def pick(leg, s, i):
        best = (None, math.inf)
        for inst in (INSTRUMENTS if leg == "best" else (leg,)):
            c = all_in(g, inst, s, i, o)
            if c < best[1]: best = (inst, c)
        return best
    misses = 0
    for i in range(g["n"] - o["delay"]):
        if not in_window(g, i, o["window"]): continue
        (a, ca), (b, cb) = pick(o["legA"], 0, i), pick(o["legB"], 1, i)
        if not a or not b or not (100 - ca - cb >= o["minEdge"]): continue
        t = fill_pair(g, o, i, [dict(inst=a, side=0), dict(inst=b, side=1)], 100 - ca - cb)
        if t["kind"] != "missed":
            t["misses"] = misses
            return t
        misses += 1
    return None


def fill_pair(g, o, i, legs, edge_seen):
    e = i + o["delay"]
    seen = [buy_price(g, l["inst"], l["side"], i, o) for l in legs]
    now = [buy_price(g, l["inst"], l["side"], e, o) for l in legs]
    fills = [not isnan(now[k]) and (o["exec"] == "market" or now[k] <= seen[k] + 1e-9) for k in range(len(legs))]
    fee = lambda l, c: fee_cents(venue_of(l["inst"]), c, o["contracts"], o, g["polyRate"])
    out = dict(i=i, e=e, edgeSeen=edge_seen, legs=[dict(l, seen=seen[k], buy=now[k] if fills[k] else None) for k, l in enumerate(legs)])
    if all(fills):
        fees = sum(fee(l, now[k]) for k, l in enumerate(legs))
        return dict(out, kind="locked", net=100 - sum(now) - fees, fees=fees)
    if not any(fills):
        return dict(out, kind="missed", net=0, fees=0)
    k = fills.index(True); l = legs[k]; back = sell_price(g, l["inst"], l["side"], e, o)
    f = fee(l, now[k]) + (0 if isnan(back) else fee(l, back))
    net = ((100 if g["won"] == l["side"] else 0) - now[k] - f) if isnan(back) else back - now[k] - f
    return dict(out, kind="legged", net=net, fees=f)


def gap(g, o):
    """Buy on the venue that's cheaper than the other venue's fair price by `gap` cents."""
    ref = "poly" if o["buyOn"] == "kalshi" else "kalshi"
    insts = ("kalshi_yes", "kalshi_no") if o["buyOn"] == "kalshi" else ("poly",)
    for i in range(g["n"] - o["delay"]):
        if not in_window(g, i, o["window"]): continue
        for s in (0, 1):
            fair = mid(g, ref, s, i, o)
            best = cheapest(g, insts, s, i, o)
            if not (fair - best[1] >= o["gap"]): continue
            return open_and_close(g, o, i, dict(inst=best[0], side=s), dict(ref=ref, fair=fair, gapSeen=fair - best[1]))
    return None


def lag(g, o):
    """Follow the venue that moved first: buy on the lagging venue in the direction of the leader's move."""
    follower = "kalshi" if o["leader"] == "poly" else "poly"
    w = max(1, js_round(o["minutes"] * 60 / g["step"]))
    insts = ("kalshi_yes", "kalshi_no") if follower == "kalshi" else ("poly",)
    for i in range(w, g["n"] - o["delay"]):
        if not in_window(g, i, o["window"]): continue
        dL = mid(g, o["leader"], 0, i, o) - mid(g, o["leader"], 0, i - w, o)
        dF = mid(g, follower, 0, i, o) - mid(g, follower, 0, i - w, o)
        if not (abs(dL) >= o["move"]) or not (abs(dL - dF) >= o["lag"]) or sign(dL - dF) != sign(dL) or isnan(sign(dL)):
            continue
        s = 0 if dL > 0 else 1
        best = cheapest(g, insts, s, i, o)
        if isnan(best[1]): continue
        return open_and_close(g, o, i, dict(inst=best[0], side=s), dict(ref=o["leader"], leaderMove=dL, followerMove=dF))
    return None


def open_and_close(g, o, i, leg, info):
    e = i + o["delay"]
    buy = buy_price(g, leg["inst"], leg["side"], e, o)
    if isnan(buy) or buy < 1 or buy > 99: return None
    v = venue_of(leg["inst"])
    fee = lambda c: fee_cents(v, c, o["contracts"], o, g["polyRate"])
    t = dict(i=i, e=e, **info, legs=[dict(leg, seen=buy_price(g, leg["inst"], leg["side"], i, o), buy=buy)], kind="held")
    if o["exit"] != "hold":
        h = max(1, js_round(o["hold"] * 60 / g["step"]))
        for j in range(e + 1, g["n"]):
            sell = sell_price(g, leg["inst"], leg["side"], j, o)
            if isnan(sell): continue
            converged = o["exit"] == "converge" and mid(g, info["ref"], leg["side"], j, o) - sell <= o["close"]
            if converged or j - e >= h:
                return dict(t, kind="converged" if converged else "timed out", exitAt=j, sell=sell,
                            net=sell - buy - fee(buy) - fee(sell), fees=fee(buy) + fee(sell))
    return dict(t, net=(100 if g["won"] == leg["side"] else 0) - buy - fee(buy), fees=fee(buy), held=True)


STRATS = {"lock": lock, "gap": gap, "lag": lag}


def options(strat: str, **o) -> dict:
    return {**DEFAULTS, **PARAMS[strat], **o}


def run(games, strat: str, **o) -> list:
    opt = options(strat, **o)
    out = []
    for g in games:
        t = STRATS[strat](g, opt)
        if t:
            t["game"] = g
            out.append(t)
    return sorted(out, key=lambda t: t["game"]["start"])


def summary(trades, contracts: int = 10) -> dict:
    """Per-contract results in cents (one trade per game, so the 95% range is a game-level range)."""
    n = len(trades)
    if not n: return dict(n=0)
    nets = [t["net"] for t in trades]
    mean = sum(nets) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in nets) / max(1, n - 1))
    half = n // 2
    avg = lambda a: sum(a) / len(a) if a else NAN
    staked = sum(l["buy"] or 0 for t in trades for l in t["legs"])
    kinds = {}
    for t in trades: kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
    return dict(n=n, mean=mean, lo=mean - 1.96 * sd / math.sqrt(n), hi=mean + 1.96 * sd / math.sqrt(n),
                won=sum(x > 0 for x in nets) / n, total=mean * n * contracts / 100, roi=mean * n / staked if staked else NAN,
                fees=sum(t["fees"] for t in trades) / n, h1=avg(nets[:half]), h2=avg(nets[half:]), kinds=kinds)
