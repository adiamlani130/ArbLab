"""The price-rule engine: a line-for-line Python port of the strategy builder (app/paths.js).

The browser backtests a rule; the live runner must make the *same* decision on the same prices, or the
live results can't be compared with the backtest. So this module mirrors paths.js exactly, down to how a
missing quote behaves, and `tests/test_rules.py` runs both engines on every league's real data and checks
that they place identical bets.

Conventions (identical to paths.js):
  * Prices are in cents. A game has two sides: 0 is team A (the home team where Kalshi says who is home),
    1 is team B. In a two-outcome game B's quote is the mirror of A's (buying B = buying NO on A).
  * A missing price is NaN, not None, so comparisons behave exactly like JavaScript's (always False).
  * A sample is "live" only when the book has a two-sided quote at most 30 cents wide. Triggers may be seen
    on carried-forward quotes, but a bet fills only at a live quote.

A game is a dict built by `game_from_row` (published data) or `arblab.live.LivePath.game()` (live quotes).
"""
from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

NAN = float("nan")
STAKE = 10.0                          # the builder sizes every bet at $10
ET = ZoneInfo("America/New_York")
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
STAGE = {"REG": "Regular season", "POST": "Playoffs", "PRE": "Preseason"}


def js_round(x: float) -> int:
    """JavaScript's Math.round (halves round up), not Python's banker's rounding."""
    return math.floor(x + 0.5)


def num(v) -> float:
    """JavaScript's unary plus for the values a strategy can hold: '' / null -> 0, '12' -> 12."""
    if v is None or v == "":
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return NAN


def param(p: dict, key: str) -> float:
    """+p[key] in JavaScript: a missing key is NaN (so the rule never fires), null or '' is 0."""
    return num(p[key]) if key in p else NAN


def or0(v: float) -> float:
    """JavaScript's `v || 0` for a number: NaN and 0 both become 0."""
    return 0.0 if v != v else v


# ---------------------------------------------------------------------------------------------- fees and P&L
def fee(price: float, contracts: float) -> float:
    """Kalshi taker fee in dollars: 7% x contracts x price x (1 - price), rounded up to the cent."""
    return math.ceil(0.07 * contracts * price * (1 - price) * 100 - 1e-9) / 100


def pnl(price: float, won: bool, stake: float = STAKE) -> float:
    """Profit on `stake` dollars bought at `price` (0-1) and held to the result, after the fee."""
    c = stake / price
    return (c - stake if won else -stake) - fee(price, c)


def sell_pnl(price: float, sold: float, stake: float = STAKE) -> float:
    """Profit when the position is sold early at `sold`: the fee is paid on the way in and the way out."""
    c = stake / price
    return c * sold - stake - fee(price, c) - fee(sold, c)


# ---------------------------------------------------------------------------------------------- price paths
def clean(bid: list, ask: list) -> list:
    """Carry the last real quote over an empty or missing book (in place) and return which samples were live."""
    live = [False] * len(bid)
    for i in range(len(bid)):
        if ask[i] - bid[i] <= 30:          # NaN - NaN <= 30 is False, as in JS
            live[i] = True
        elif i:
            bid[i], ask[i] = bid[i - 1], ask[i - 1]
    return live


def mid_at(g: dict, s: int, i: int) -> float:
    return (g["bid"][s][i] + g["ask"][s][i]) / 2


def _mid(pair) -> float:
    return (pair[0] + pair[1]) / 2


def finish_game(g: dict) -> dict:
    """Add the fields every rule can read (favorite, pre-game prices and moves) to a game that has
    league metadata, names, schedule, pre-game snapshots and price paths. Shared by backtest and live."""
    pre = g["pre"]
    F = 0 if _mid(pre[0]) >= _mid(pre[1]) else 1
    g["fav"] = F
    g["fav_pre"] = _mid(pre[F]) / 100
    g["fav_name"], g["dog_name"] = g["names"][F], g["names"][1 - F]
    if g.get("home") == 0:
        g["home_pre"] = _mid(pre[0]) / 100
    for k, key in (("open", "move_open"), ("h24", "move_24h"), ("h1", "move_1h")):
        if g.get(k):
            g[key] = (_mid(pre[F]) - _mid(g[k][F])) / 100
    g["n"] = len(g["ask"][0])
    return g


def schedule_fields(ts: int) -> dict:
    """Date, weekday and start hour in New York for a scheduled start (unix seconds)."""
    t = datetime.fromtimestamp(ts, ET)
    return {"date": t.strftime("%Y-%m-%d"), "weekday": DAYS[t.weekday()], "hour": t.hour}


def match_name(names, home) -> str:
    return f"{names[1]} @ {names[0]}" if home == 0 else f"{names[0]} vs {names[1]}"


# ---------------------------------------------------------------------------------------------- the moment
WATCH = ("fav", "dog", "home", "away", "either")
PREGAME = {"pre": 300, "h1": 3600, "h24": 86400}            # seconds before the scheduled start
MOMENTS = ("pre", "h1", "h24", "t", "below", "above", "drop", "rise", "crash", "spike")
TRIGGERS = ("below", "above", "drop", "rise", "crash", "spike")


def watch_sides(g: dict, w) -> list:
    if w == "fav": return [g["fav"]]
    if w == "dog": return [1 - g["fav"]]
    if w == "home": return [0] if g.get("home") == 0 else []
    if w == "away": return [1] if g.get("home") == 0 else []
    return [0, 1]


def find(g: dict, moment: str, p: dict, upto: int | None = None):
    """First sample where the rule is seen, as (index, side that triggered it), or None.

    `upto` bounds the samples examined (exclusive). The backtest uses n - 1, because the last sample of a
    finished game can't be acted on; the live runner passes the number of samples recorded so far.
    Every trigger depends only on samples up to its own index, so the answer on a growing path never changes.
    """
    n = g["n"] if upto is None else upto + 1
    if moment == "t":
        t = param(p, "t")
        if t != t: return None
        i = js_round(t / g["step"])
        return (i, g["fav"]) if 0 <= i < n - 1 else None
    sides, x = watch_sides(g, p.get("w")), param(p, "x")
    k = max(1, js_round((or0(param(p, "m")) or 10) / g["step"]))
    hi, lo = [0.0, 0.0], [100.0, 100.0]
    for i in range(n - 1):
        for s in sides:
            m = mid_at(g, s, i)
            if not m >= 0:
                continue
            if m > hi[s]: hi[s] = m
            if m < lo[s]: lo[s] = m
            if i == 0:
                continue
            m0 = mid_at(g, s, 0)
            if moment == "below" and m0 > x and m <= x: return i, s
            if moment == "above" and m0 < x and m >= x: return i, s
            if moment == "drop" and hi[s] - m >= x: return i, s
            if moment == "rise" and m - lo[s] >= x: return i, s
            if moment in ("crash", "spike"):
                d = m - mid_at(g, s, max(0, i - k))
                if (d <= -x) if moment == "crash" else (d >= x): return i, s
    return None


# ---------------------------------------------------------------------------------------------- the side
SIDES_FIXED = ("fav", "dog", "home", "away")
SIDES_TRIG = ("trig", "other") + SIDES_FIXED
SIDES_T = ("leader", "trailer") + SIDES_FIXED


def sides_for(moment: str) -> tuple:
    if moment in TRIGGERS: return SIDES_TRIG
    if moment == "t": return SIDES_T
    return SIDES_FIXED


def pick_side(g: dict, side: str, hit, i: int):
    if side == "fav": return g["fav"]
    if side == "dog": return 1 - g["fav"]
    if side == "home": return 0 if g.get("home") == 0 else None
    if side == "away": return 1 if g.get("home") == 0 else None
    if side == "trig": return hit[1]
    if side == "other": return 1 - hit[1]
    a, b = mid_at(g, 0, i), mid_at(g, 1, i)
    if a == b: return None
    return 0 if (a > b) == (side == "leader") else 1


# ---------------------------------------------------------------------------------------------- the bet
def pregame_bet(g: dict, moment: str, side: str):
    """A bet placed before the start at that moment's ask, held to the result."""
    q = g.get(moment)
    if not q: return None
    fav_now = 0 if q[0][0] + q[0][1] >= q[1][0] + q[1][1] else 1   # the favorite THEN, not at the close
    if side == "fav": s = fav_now
    elif side == "dog": s = 1 - fav_now
    else: s = pick_side(g, side, None, 0)
    if s is None: return None
    return {"side": s, "i": None, "e": None, "p": q[s][1] / 100, "won": g.get("win") == s, "pick": g["names"][s],
            "x": {"pick_fav": s == fav_now, "pick_home": (s == 0) if g.get("home") == 0 else None,
                  "pick_pre": (g["pre"][s][0] + g["pre"][s][1]) / 200}}


def fill_index(g: dict, s: int, i: int, n: int | None = None):
    """The first live sample 1-3 samples after the trigger, or None. Never a stale or empty book."""
    n = g["n"] if n is None else n
    e = i + 1
    while e < n and e <= i + 3 and not g["live"][s][e]:
        e += 1
    return None if e >= n or e > i + 3 else e


def entry_at(g: dict, side: str, hit, e: int):
    """The entry for a trigger `hit` filled at sample `e`: price and everything known at the trigger."""
    i = hit[0]
    s = pick_side(g, side, hit, i)
    if s is None: return None
    price = g["ask"][s][e]
    if not (2 <= price <= 98): return None
    hi, lo, flips, sd = 0.0, 100.0, 0, 0
    for j in range(i + 1):
        m = mid_at(g, s, j)
        if m > hi: hi = m
        if m < lo: lo = m
        z = 1 if m > 52 else -1 if m < 48 else 0
        if z and sd and z != sd: flips += 1
        if z: sd = z
    now, pre = mid_at(g, s, i), (g["pre"][s][0] + g["pre"][s][1]) / 2
    back = max(0, i - js_round(10 / g["step"]))
    return {"side": s, "i": i, "e": e, "cents": price, "p": price / 100, "won": g.get("win") == s, "pick": g["names"][s], "x": {
        "elapsed": i * g["step"], "pick_fav": s == g["fav"], "pick_home": (s == 0) if g.get("home") == 0 else None,
        "pick_pre": pre / 100, "pick_chg": (now - pre) / 100, "pick_high": hi / 100, "pick_low": lo / 100,
        "off_high": (hi - now) / 100, "off_low": (now - lo) / 100, "chg10": (now - mid_at(g, s, back)) / 100,
        "flips_sofar": flips, "fav_now": mid_at(g, g["fav"], i) / 100}}


def exit_at(g: dict, entry: dict, exit: dict, j: int):
    """Sell price (0-1) if the early-exit rule fires at sample j, else None. Sells only into a live bid."""
    tp, sl, tm = (or0(param(exit, k)) for k in ("tp", "sl", "tm"))
    if not (tp or sl or tm) or not g["live"][entry["side"]][j]:
        return None
    price, b = entry["cents"], g["bid"][entry["side"]][j]
    if tp and b >= price + tp: return (price + tp) / 100          # a resting sell at the target
    if sl and b <= price - sl: return max(1, b) / 100             # a stop sells at whatever the bid is
    if tm and (j - entry["e"]) * g["step"] >= tm: return max(1, b) / 100
    return None


def bet(g: dict, moment: str, side: str, p: dict, exit: dict | None = None):
    """One bet on a finished game under a rule (the backtest), or None. Same result as paths.js bet()."""
    if moment in PREGAME:
        return pregame_bet(g, moment, side)
    hit = find(g, moment, p)
    if not hit: return None
    s = pick_side(g, side, hit, hit[0])
    if s is None: return None
    e = fill_index(g, s, hit[0])
    if e is None: return None
    out = entry_at(g, side, hit, e)
    if out is None: return None
    best, worst = 0.0, 100.0                                      # after the fact: Find a link only
    for j in range(e, g["n"]):
        b = g["bid"][s][j]
        if b > best: best = b
        if b < worst: worst = b
    price = out["cents"]
    out["x"]["best_after"], out["x"]["worst_after"] = (best - price) / 100, (worst - price) / 100
    for j in range(e + 1, g["n"] - 1):
        sold = exit_at(g, out, exit or {}, j)
        if sold is not None:
            out["sell"], out["sold_at"] = sold, j
            break
    return out


# ---------------------------------------------------------------------------------------------- conditions
# Every condition the builder offers. `at`: -1 known before the game, 0 known at the start, 1 known when an
# in-game bet is placed, 9 known only afterwards (never allowed in a strategy). `dyn`: read from the bet.
COLS = {
    "date":        dict(type="date", at=-1), "league": dict(type="cat", at=-1), "sport": dict(type="cat", at=-1),
    "stage":       dict(type="cat", at=-1), "weekday": dict(type="cat", at=-1), "hour": dict(type="num", at=-1),
    "match":       dict(type="text", at=-1), "fav_name": dict(type="text", at=0), "fav_pre": dict(type="num", at=0),
    "home_pre":    dict(type="num", at=0), "move_1h": dict(type="num", at=0), "move_24h": dict(type="num", at=0),
    "move_open":   dict(type="num", at=0), "pvol": dict(type="num", at=0),
    "pick_fav":    dict(type="bool", at=-1, dyn=True), "pick_home": dict(type="bool", at=-1, dyn=True),
    "pick_pre":    dict(type="num", at=0, dyn=True), "elapsed": dict(type="num", at=1, dyn=True),
    "pick_chg":    dict(type="num", at=1, dyn=True), "chg10": dict(type="num", at=1, dyn=True),
    "pick_high":   dict(type="num", at=1, dyn=True), "pick_low": dict(type="num", at=1, dyn=True),
    "off_high":    dict(type="num", at=1, dyn=True), "off_low": dict(type="num", at=1, dyn=True),
    "fav_now":     dict(type="num", at=1, dyn=True), "flips_sofar": dict(type="num", at=1, dyn=True),
    "best_after":  dict(type="num", at=9, dyn=True), "worst_after": dict(type="num", at=9, dyn=True),
    "mins":        dict(type="num", at=9), "flips": dict(type="num", at=9), "fav_low": dict(type="num", at=9),
    "dog_high":    dict(type="num", at=9), "vol": dict(type="num", at=9), "was_draw": dict(type="bool", at=9),
}
# Conditions a live runner can evaluate from Kalshi quotes and its schedule alone (no scores, no hindsight).
LIVE_FEEDABLE_KEYS = frozenset(k for k, c in COLS.items() if c["at"] <= 1)


def moment_at(moment: str) -> int:
    return -1 if moment in ("h1", "h24") else 0 if moment == "pre" else 1


def passes(v, f: dict) -> bool:
    """Does value v satisfy condition f? Same semantics as the builder's passes()."""
    c = COLS.get(f.get("key"))
    if not c: return True
    val = f.get("val")
    if c["type"] == "text":
        return not val or (v is not None and str(val).lower() in str(v).lower())
    if v is None: return False
    if c["type"] == "bool":
        return val == "" or val is None or v == (val is True or val == "true")
    if c["type"] == "cat":
        return not val or v == val
    lo_, hi_ = f.get("min"), f.get("max")
    if c["type"] == "date":
        return (not lo_ or v >= lo_) and (not hi_ or v <= hi_)
    lo = -math.inf if lo_ in ("", None) else num(lo_)
    hi = math.inf if hi_ in ("", None) else num(hi_)
    return lo <= v <= hi


def static_ok(g: dict, filters: list) -> bool:
    return all(passes(g.get(f["key"]), f) for f in filters if not COLS.get(f.get("key"), {}).get("dyn"))


def dynamic_ok(b: dict, filters: list, pmin=1, pmax=99) -> bool:
    if not (0.009 < b["p"] < 0.991): return False
    if b["p"] * 100 < num(pmin) - 1e-9 or b["p"] * 100 > num(pmax) + 1e-9: return False
    return all(passes(b["x"].get(f["key"]), f) for f in filters if COLS.get(f.get("key"), {}).get("dyn"))


def settle(b: dict) -> dict:
    """Attach the $10-stake profit, as the builder reports it."""
    if b.get("sell") is not None:
        b["net"] = sell_pnl(b["p"], b["sell"])
        b["held"], b["won"] = b["won"], b["net"] > 0
    else:
        b["net"] = pnl(b["p"], b["won"])
    return b


def bets(games: list, rule: dict) -> list:
    """Every bet a rule places on finished games, in date order (the builder's 'Test a bet')."""
    out, filters = [], rule.get("filters") or []
    for g in games:
        if not static_ok(g, filters): continue
        b = bet(g, rule["moment"], rule["side"], rule.get("params") or {}, rule.get("exit") or {})
        if not b or not dynamic_ok(b, filters, rule.get("pmin", 1), rule.get("pmax", 99)): continue
        b["game"] = g
        out.append(settle(b))
    return sorted(out, key=lambda b: b["game"]["date"])
