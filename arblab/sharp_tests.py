"""Does Kalshi (or Polymarket US) lag the sportsbooks? A test of "sharp-consensus value" on 2026 game winners.

The idea: sportsbooks set a line, bettors with an edge move it, and the closing line is the best public forecast of a
game. If Kalshi's price drifts away from the book's line, buying the side Kalshi has too cheap should win more than it
costs. Hypothesis, information, fill, split:

* Information. The book line comes from ESPN's game page (scripts/pull_espn_odds.py): the opening and the closing
  moneyline of its lead book, DraftKings in 2026, with the bookmaker's margin taken out (each side's implied chance
  divided by their sum). ESPN's "close" is the line when the game started, so at one minute before the scheduled
  start it is at most a few minutes ahead of what a bettor could see. That is the only decision moment treated as a
  strategy. Earlier moments are shown as a "look-ahead upper bound": if even peeking at the close 30 minutes early
  can't beat the fees, no real-time version can.
* Fill. Taker at the minute's ask (Kalshi: the YES ask or the other team's NO, whichever is cheaper), with the fee
  rounded up per order, hold to the result. There are no sizes in the minute data, so nothing here says how many
  contracts sat at that ask.
* Split. Find on October to December 2026 (the market as it is now: cross-site gaps nearly vanished from October),
  confirm on January to September 2026, never the other way round. Every variant tried is in the Holm correction.

    python -m arblab.sharp_tests              # match report, who forecasts better, every variant, the lag check
    python -m arblab.sharp_tests --contracts 1
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import math
import re
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from . import arb
from .hedge_tests import K_TAKER, P_TAKER, _prepare, fee, holm, kalshi_take, poly_take, stats

ROOT = Path(__file__).resolve().parents[1]
ODDS = ROOT / "data" / "espn_odds"
LEAGUES = ("nba", "nhl", "nfl", "ncaaf", "ncaab")
SPLIT = "2026-10-01"
BEFORE = 60                       # minute data starts an hour before the scheduled start (index 60 = start)


# ---------------------------------------------------------------------------------------------- book lines
def implied(ml: float) -> float:
    return 100 / (ml + 100) if ml > 0 else -ml / (-ml + 100)


def fair(ml_a: float, ml_b: float) -> tuple[float, float]:
    """Margin-free chances (cents) for two American moneylines, by proportional normalisation."""
    a, b = implied(ml_a), implied(ml_b)
    return 100 * a / (a + b), 100 * b / (a + b)


def norm(s: str) -> str:
    s = s.lower().replace("st.", "state").replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", s)


def team_sim(name: str, code: str, loc: str, abbr: str) -> float:
    if code and abbr and code.upper() == abbr.upper():
        return 1.0
    a, b = norm(name), norm(loc)
    if a and b and (a.startswith(b) or b.startswith(a)):
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def load_odds(league: str) -> list[dict]:
    path = ODDS / f"{league}.csv"
    if not path.exists():
        return []
    rows = []
    for r in csv.DictReader(path.open()):
        if not r["provider"]:
            continue
        r["ts"] = int(dt.datetime.strptime(r["start"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc).timestamp())
        for k in ("ml_home_open", "ml_away_open", "ml_home_close", "ml_away_close"):
            r[k] = float(r[k]) if r[k] else math.nan
        rows.append(r)
    return rows


def match(raw: dict, odds: list[dict]):
    """The ESPN game for one Kalshi/Polymarket US game: start within 4 hours and both teams alike.
    Returns (row, a_is_home) or None."""
    best, best_s = None, 1.3
    for r in odds:
        if abs(r["ts"] - raw["start"]) > 4 * 3600:
            continue
        for a_home in (True, False):
            la, aa = (r["home"], r["home_abbr"]) if a_home else (r["away"], r["away_abbr"])
            lb, ab = (r["away"], r["away_abbr"]) if a_home else (r["home"], r["home_abbr"])
            s1 = team_sim(raw["names"][0], raw["codes"][0], la, aa)
            s2 = team_sim(raw["names"][1], raw["codes"][1], lb, ab)
            if min(s1, s2) >= 0.6 and s1 + s2 > best_s:
                best, best_s = (r, a_home), s1 + s2
    return best


def load(leagues=LEAGUES):
    """Minute games joined to their book line. Each item: dict(game, league, fair_close[2], fair_open[2]).
    Games whose ESPN winner disagrees with the Kalshi result are dropped (a wrong match)."""
    out, report = [], {}
    raws = arb.load(list(leagues), step=60, source="us")
    odds = {lg: load_odds(lg) for lg in leagues}
    for raw in raws:
        if "pa" not in raw:
            continue
        lg = raw["league"]
        rep = report.setdefault(lg, dict(games=0, matched=0, bad_winner=0))
        rep["games"] += 1
        m = match(raw, odds[lg])
        if not m:
            continue
        r, a_home = m
        h, aw = ("home", "away") if a_home else ("away", "home")
        fc = fair(r[f"ml_{h}_close"], r[f"ml_{aw}_close"])
        fo = fair(r[f"ml_{h}_open"], r[f"ml_{aw}_open"]) if r[f"ml_{h}_open"] == r[f"ml_{h}_open"] else (math.nan,) * 2
        espn_a_won = int(r["home_won"]) == (1 if a_home else 0)
        if espn_a_won != (raw["won"] == 0):
            rep["bad_winner"] += 1
            continue
        rep["matched"] += 1
        out.append(dict(g=_prepare(raw, 0), league=lg, fc=fc, fo=fo, a_home=a_home))
    return out, report


# ---------------------------------------------------------------------------------------------- forecasts
def kalshi_mid(g, s: int, i: int) -> float:
    m = (g.kb[s, i] + g.ka[s, i]) / 2
    if m == m:
        return m
    o = (g.kb[1 - s, i] + g.ka[1 - s, i]) / 2
    return 100 - o


def poly_mid(g, s: int, i: int) -> float:
    return (g.pb[s, i] + g.pa[s, i]) / 2


def forecast_check(items, minute: int = BEFORE - 1, since: str | None = None, until: str | None = None) -> dict:
    """Who forecast the winner better at `minute` (index; 59 = one minute before the start): Kalshi's mid, Polymarket
    US's mid, or the book's margin-free close? Brier score (lower is better) on side A, plus a logistic fit of the
    result on both forecasts: if the book's weight is clearly above 0 with Kalshi in the model, the book knew more."""
    ys, k, b, p = [], [], [], []
    for it in items:
        g = it["g"]
        if (since and g.date < since) or (until and g.date >= until):
            continue
        km, pm = kalshi_mid(g, 0, minute), poly_mid(g, 0, minute)
        if not (km == km and 0 < km < 100):
            continue
        ys.append(1.0 if g.won == 0 else 0.0)
        k.append(km / 100)
        b.append(it["fc"][0] / 100)
        p.append(pm / 100 if pm == pm and 0 < pm < 100 else math.nan)
    y, k, b, p = map(np.array, (ys, k, b, p))
    if len(y) < 30:
        return dict(n=len(y))
    hasp = ~np.isnan(p)
    out = dict(n=len(y), brier_kalshi=float(np.mean((k - y) ** 2)), brier_book=float(np.mean((b - y) ** 2)),
               mean_abs_gap=float(np.mean(np.abs(k - b)) * 100), n_poly=int(hasp.sum()),
               brier_poly=float(np.mean((p[hasp] - y[hasp]) ** 2)) if hasp.any() else math.nan,
               brier_kalshi_on_poly=float(np.mean((k[hasp] - y[hasp]) ** 2)) if hasp.any() else math.nan)
    lg = lambda q: np.log(np.clip(q, 0.01, 0.99) / (1 - np.clip(q, 0.01, 0.99)))
    X = np.column_stack([np.ones_like(y), lg(k), lg(b)])
    beta, se = logit_fit(X, y)
    out.update(w_kalshi=beta[1], w_book=beta[2], se_kalshi=se[1], se_book=se[2])
    # paired bootstrap of the Brier difference (book minus Kalshi); one row per game, so no clustering needed
    rng = np.random.default_rng(0)
    d = (b - y) ** 2 - (k - y) ** 2
    boots = [d[rng.integers(0, len(d), len(d))].mean() for _ in range(2000)]
    out.update(brier_diff=float(d.mean()), brier_diff_lo=float(np.percentile(boots, 2.5)),
               brier_diff_hi=float(np.percentile(boots, 97.5)))
    return out


def logit_fit(X, y, iters: int = 50):
    beta = np.zeros(X.shape[1])
    for _ in range(iters):
        p = 1 / (1 + np.exp(-X @ beta))
        W = p * (1 - p)
        H = X.T @ (X * W[:, None]) + 1e-9 * np.eye(X.shape[1])
        step = np.linalg.solve(H, X.T @ (y - p))
        beta += step
        if np.abs(step).max() < 1e-8:
            break
    p = 1 / (1 + np.exp(-X @ beta))
    cov = np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]))
    return beta, np.sqrt(np.diag(cov))


# ---------------------------------------------------------------------------------------------- the trade
def value_bets(items, venue: str, minute: int, buffer: float, n: int, since=None, until=None):
    """At `minute`, buy the side whose all-in taker cost is at least `buffer` cents under the book's fair close
    (the larger gap if both qualify). Rows: (game key, net cents per contract, gap)."""
    rows = []
    for it in items:
        g = it["g"]
        if (since and g.date < since) or (until and g.date >= until):
            continue
        best = None
        for s in (0, 1):
            cost = kalshi_take(g, s, minute, n) if venue == "kalshi" else poly_take(g, s, minute, n)
            if not (cost == cost and cost < 100):
                continue
            gap = it["fc"][s] - cost
            if gap >= buffer and (best is None or gap > best[1]):
                best = (s, gap, cost)
        if best:
            s, gap, cost = best
            rows.append((f"{g.date}|{g.name}", (100 if g.won == s else 0) - cost, gap))
    return rows


VENUES = ("kalshi", "poly_us")
MINUTES = {"T-1": BEFORE - 1, "T-5": BEFORE - 5, "T-15": BEFORE - 15}
BUFFERS = (0, 1, 2, 3, 5)


def run_variants(items, n: int, since=None, until=None):
    out = []
    for v in VENUES:
        for mk, mi in MINUTES.items():
            for b in BUFFERS:
                rows = value_bets(items, v, mi, b, n, since, until)
                st = stats([(k, x) for k, x, _ in rows])
                st.update(venue=v, minute=mk, buffer=b, avg_gap=float(np.mean([gp for *_, gp in rows])) if rows else math.nan)
                out.append(st)
    adj = holm([r["p"] for r in out])
    for r, a in zip(out, adj):
        r["holm"] = a
    return out


# ---------------------------------------------------------------------------------------------- lag check
def lag_check(items, move: float = 5.0, since=None, until=None) -> dict:
    """For games where the book's line moved `move`+ points from open to close: how far was Kalshi from the book's
    close an hour before the start versus one minute before? If Kalshi is already at the close an hour out, the
    move happened earlier and Kalshi had caught up; if the gap shrinks in the last hour, Kalshi was still lagging."""
    g60, g1, n_follow = [], [], 0
    for it in items:
        g = it["g"]
        if (since and g.date < since) or (until and g.date >= until):
            continue
        if not it["fo"][0] == it["fo"][0] or abs(it["fc"][0] - it["fo"][0]) < move:
            continue
        a, b = kalshi_mid(g, 0, 0), kalshi_mid(g, 0, BEFORE - 1)
        if not (a == a and b == b):
            continue
        sign = 1 if it["fc"][0] > it["fo"][0] else -1
        g60.append(sign * (it["fc"][0] - a))      # > 0: Kalshi still short of the book's move an hour out
        g1.append(sign * (it["fc"][0] - b))
    if not g60:
        return dict(n=0)
    return dict(n=len(g60), gap_t60=float(np.mean(g60)), gap_t1=float(np.mean(g1)),
                abs_t60=float(np.mean(np.abs(g60))), abs_t1=float(np.mean(np.abs(g1))))


# ---------------------------------------------------------------------------------------------- report
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--contracts", type=int, default=10)
    ap.add_argument("--leagues", default=",".join(LEAGUES))
    a = ap.parse_args(argv)
    items, rep = load(a.leagues.split(","))
    print("Matched games (Kalshi/Polymarket US minute data joined to ESPN's book line):")
    for lg, r in rep.items():
        print(f"  {lg:6} {r['matched']:5} of {r['games']:5}  (dropped {r['bad_winner']} with a different winner)")
    halves = (("FIND  Oct-Dec 2026", SPLIT, None), ("CONFIRM Jan-Sep 2026", None, SPLIT))
    print("\nWho forecast better at T-1 (Brier, lower is better; diff = book minus Kalshi, 95% bootstrap):")
    for label, s, u in halves:
        for lg in ("all",) + tuple(a.leagues.split(",")):
            sub = items if lg == "all" else [x for x in items if x["league"] == lg]
            f = forecast_check(sub, since=s, until=u)
            if f.get("n", 0) < 30:
                continue
            print(f"  {label:20} {lg:6} n={f['n']:5} Kalshi {f['brier_kalshi']:.4f} book {f['brier_book']:.4f} "
                  f"diff {f['brier_diff']:+.4f} [{f['brier_diff_lo']:+.4f},{f['brier_diff_hi']:+.4f}]  "
                  f"|gap| {f['mean_abs_gap']:.1f}c  weights K {f['w_kalshi']:.2f}±{f['se_kalshi']:.2f} "
                  f"book {f['w_book']:.2f}±{f['se_book']:.2f}  | PolyUS n={f['n_poly']} {f['brier_poly']:.4f} "
                  f"vs K {f['brier_kalshi_on_poly']:.4f}")
    for label, s, u in halves:
        res = run_variants(items, a.contracts, s, u)
        print(f"\n{label}: buy when all-in cost <= book fair - buffer, {a.contracts} contracts, hold to the result "
              f"({len(res)} variants, Holm)")
        print(f"  {'venue':8} {'when':5} {'buf':>3} {'bets':>5} {'gap':>5} {'net c':>7} {'win%':>5} {'p':>6} {'holm':>5}")
        for r in res:
            if r["n"]:
                print(f"  {r['venue']:8} {r['minute']:5} {r['buffer']:3} {r['n']:5} {r['avg_gap']:5.1f} "
                      f"{r['mean']:+7.2f} {100 * r['won']:5.1f} {r['p']:6.3f} {r['holm']:5.2f}")
    print("\nLag check (games where the book moved 5+ points open to close; gap = book close minus Kalshi mid, "
          "in the direction of the move):")
    for label, s, u in halves:
        print(f"  {label:20}", lag_check(items, since=s, until=u))


if __name__ == "__main__":
    main()
