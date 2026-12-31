"""Round 3 of the swing study: specific game moments (ESPN play-by-play) and esports.

    python scripts/pull_espn_pbp.py nhl nfl nba mlb      # play-by-play with wallclock times -> data/pbp/
    python -m arblab.swing_moments                       # 26 pre-registered versions -> results/swings/round3.json

Each test has a reason someone is on the wrong side (docs/SWINGS.md, Round 3). Entry: the first Kalshi quote stamped
at least 60 seconds after the play, at its ask, taker fee rounded up on 1 contract. Exit: hold, or the bid 10 minutes
later. Holm across all 26 versions.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import swing_more as s2
from . import swing_tests as w

ROOT = Path(__file__).resolve().parent.parent
PBP = ROOT / "data" / "pbp"
OUT = ROOT / "results" / "swings"


def ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _norm(x):
    return (x or "").lower().replace(".", "").replace("-", " ").strip()


def _keys(e, ha):
    loc, name, ab = _norm(e[ha + "_loc"]), _norm(e[ha + "_name"]), _norm(e[ha])
    nick = name[len(loc):].strip() if name.startswith(loc) else name.split(" ")[-1]
    return {loc, name, ab, nick, f"{loc} {nick[:1]}", f"{ab} {nick}"}


def _side_of(team, e):
    """'h' or 'a' if a Kalshi team label ("Seattle", "VGK Golden Knights", "Los Angeles R") names that ESPN team."""
    t = _norm(team)
    cands = {t, t.split(" ")[0], " ".join(t.split(" ")[1:])} - {""}
    h, a = _keys(e, "home"), _keys(e, "away")
    inh, ina = bool(cands & h), bool(cands & a)
    if inh and not ina:
        return "h"
    if ina and not inh:
        return "a"
    if t in h and t not in a:
        return "h"
    if t in a and t not in h:
        return "a"
    return None


def match(sides: list[w.Side], lg: str):
    """Pair each Kalshi game with its ESPN event: start within 3 hours and both team names matching ESPN's location
    or display name. Returns (home side, away side, event) triples."""
    evs = [json.loads(l) for l in open(PBP / f"{lg}.jsonl")]
    by_day = {}
    for e in evs:
        by_day.setdefault(e["start"][:10], []).append(e)
    out = []
    for a, b in zip(sides[::2], sides[1::2]):
        t_start = a.t0 + 60 * a.step * a.s0
        day = datetime.fromtimestamp(t_start, timezone.utc).strftime("%Y-%m-%d")
        nxt = datetime.fromtimestamp(t_start + 86400, timezone.utc).strftime("%Y-%m-%d")
        best = None
        for e in by_day.get(day, []) + by_day.get(nxt, []):
            if abs(ts(e["start"]) - t_start) > 3 * 3600:
                continue
            ka, kb = _side_of(a.team, e), _side_of(b.team, e)
            if ka and kb and ka != kb:
                home, away = (a, b) if ka == "h" else (b, a)
                if bool(home.won) == bool(e["home_won"]):         # drop pairs where the two sources disagree
                    best = (home, away, e)
                break
        if best:
            out.append(best)
    return out


def index_after(s: w.Side, t: int, wait: int = 60):
    """First sample stamped >= t + wait."""
    k = math.ceil((t + wait - s.t0) / (60 * s.step))
    return k if 0 <= k < s.ask.size else None


def trade(s: w.Side, t: int, exit_: str):
    """Buy s at the first quote >= 60 s after t; hold or sell 10 minutes later. Net cents or None."""
    k = index_after(s, t)
    if k is None or s.ask[k] != s.ask[k] or s.ask[k] >= 99:
        return None
    cost = s.ask[k] + s2.fee(s.ask[k])
    if exit_ == "hold":
        return 100.0 * s.won - cost
    return s2.sell(s, k + max(1, round(10 / s.step)), cost)


def clock_s(c):
    try:
        m, sec = c.split(":")
        return int(m) * 60 + float(sec)
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------- NHL
def nhl_late(games, down: int, buy: str):
    rows = []
    for home, away, e in games:
        for p in e["plays"]:
            c = clock_s(p["clk"])
            if p["per"] == 3 and c is not None and c <= 180 and p["h"] is not None:
                m = p["h"] - p["a"]
                if abs(m) == down:
                    lead = home if m > 0 else away
                    s = lead if buy == "leader" else lead.other
                    v = trade(s, ts(p["w"]), "hold")
                    if v is not None:
                        rows.append((home.date, v))
                break
    return rows


def nhl_powerplay(games, buy: str, exit_: str):
    rows = []
    for home, away, e in games:
        for p in e["plays"]:
            if p["per"] in (1, 2, 3) and p.get("st") in ("power-play", "short-handed") and p["tm"]:
                on_pp = (p["tm"] == e["home_id"]) == (p["st"] == "power-play")   # True if home has the advantage
                pp = home if on_pp else away
                s = pp if buy == "powerplay" else pp.other
                v = trade(s, ts(p["w"]), exit_)
                if v is not None:
                    rows.append((home.date, v))
                break
    return rows


# ---------------------------------------------------------------------------------------------- NFL
TURNOVER = ("Pass Interception Return", "Fumble Recovery (Opponent)", "Sack Opp Fumble Recovery",
            "Interception Return Touchdown", "Fumble Return Touchdown")


def nfl_turnover(games, mode: str, exit_: str):
    rows = []
    for home, away, e in games:
        for p in e["plays"]:
            if p["per"] in (1, 2, 3) and p["ty"] in TURNOVER and p.get("pos"):
                lost = home if p["pos"] == e["home_id"] else away      # the team that had the ball
                s = lost if mode == "fade" else lost.other
                v = trade(s, ts(p["w"]), exit_)
                if v is not None:
                    rows.append((home.date, v))
                break
    return rows


def nfl_redzone(games, buy: str, exit_: str):
    rows = []
    for home, away, e in games:
        for p in e["plays"]:
            y = p.get("yte")
            if p["per"] in (1, 2, 3) and y is not None and 0 < y <= 20 and p.get("pos") and p["ty"] not in (
                    "Kickoff", "Punt", "Penalty", "Timeout", "Official Timeout", "End Period"):
                off = home if p["pos"] == e["home_id"] else away
                s = off.other if buy == "defence" else off
                v = trade(s, ts(p["w"]), exit_)
                if v is not None:
                    rows.append((home.date, v))
                break
    return rows


# ---------------------------------------------------------------------------------------------- MLB
def mlb_rally(games, buy: str):
    rows = []
    for home, away, e in games:
        for p in e["plays"]:
            if not p.get("pr") or (p["per"] or 0) < 7 or p["h"] is None:
                continue
            batting_home = p.get("half") == "Bottom"
            m = (p["h"] - p["a"]) * (1 if batting_home else -1)          # batting team's margin
            if -2 <= m <= -1 and ("2" in p["on"] or "3" in p["on"]) and (p["outs"] or 0) < 3:
                bat = home if batting_home else away
                s = bat.other if buy == "leader" else bat
                v = trade(s, ts(p["w"]), "hold")
                if v is not None:
                    rows.append((home.date, v))
                break
    return rows


# ---------------------------------------------------------------------------------------------- NBA
def nba_fouls(games, buy: str, exit_: str):
    rows = []
    for home, away, e in games:
        pts, fouls = {}, {}
        team_of = {}
        for p in e["plays"]:
            pp = p.get("pp") or []
            if p["sc"] and pp and p.get("sv"):
                pts[pp[0]] = pts.get(pp[0], 0) + p["sv"]
                team_of[pp[0]] = p["tm"]
            if pp and "Foul" in (p["ty"] or "") and "Technical" not in p["ty"]:
                f = pp[0]
                fouls[f] = fouls.get(f, 0) + 1
                tm = p["tm"]
                mates = {k: v for k, v in pts.items() if team_of.get(k) == tm}
                top = max(mates, key=mates.get) if mates else None
                trouble = (p["per"] in (1, 2) and fouls[f] == 3) or (p["per"] == 3 and fouls[f] == 4)
                if trouble and top == f and mates[f] >= 8:
                    ft = home if tm == e["home_id"] else away
                    s = ft if buy == "foul_team" else ft.other
                    v = trade(s, ts(p["w"]), exit_)
                    if v is not None:
                        rows.append((home.date, v))
                    break
    return rows


# ---------------------------------------------------------------------------------------------- esports
def load_cs2(path=ROOT / "data" / "sports_cache" / "cs2.jsonl"):
    """Kalshi CS2 match paths pulled with scripts/pull_sports.py's machinery (start detected from trading)."""
    out, gid = [], 50_000_000
    if not path.exists():
        return out
    for line in open(path):
        r = json.loads(line)
        if "b" not in r or not r.get("pre") or r["pre"][1] is None:
            continue
        b = np.array([np.nan if x is None else x for x in r["b"]], float)
        a = np.array([np.nan if x is None else x for x in r["a"]], float)
        bad = ~((b > 0) & (a < 100) & (a - b <= 30) & (a > b))
        b[bad], a[bad] = np.nan, np.nan
        pb, pa = r["pre"]
        bid, ask = np.concatenate([[pb], b]), np.concatenate([[pa], a])
        date = datetime.fromtimestamp(r["start"], timezone.utc).strftime("%Y-%m-%d")
        sa = w.Side("cs2", date, gid, int(r["won"]), 2, bid, ask, 1, t0=r["start"] - 120, team=r["A"])
        sb = w.Side("cs2", date, gid, 1 - int(r["won"]), 2, 100 - ask, 100 - bid, 1, t0=r["start"] - 120, team=r["B"])
        sa.other, sb.other = sb, sa
        out += [sa, sb]
        gid += 1
    return out


# ---------------------------------------------------------------------------------------------- main
def main():
    w.DUR["cs2"] = 120
    s2.GROUP["cs2"] = "esports"
    A = w.load_a(("nhl", "nfl", "nba"))
    B = w.load_b(("mlb",))
    G = {lg: match([s for s in A if s.lg == lg], lg) for lg in ("nhl", "nfl", "nba")}
    G["mlb"] = match(B, "mlb")
    print({k: len(v) for k, v in G.items()})
    tests = []
    for down in (1, 2):
        for buy in ("leader", "trailer"):
            tests.append(("nhl", f"R1 NHL last 3:00, down {down}, buy {buy}", nhl_late(G["nhl"], down, buy)))
    for buy in ("powerplay", "penalised"):
        for ex in ("hold", "10min"):
            tests.append(("nhl", f"R2 NHL first power play, buy {buy}, {ex}", nhl_powerplay(G["nhl"], buy, ex)))
    for mode in ("fade", "follow"):
        for ex in ("hold", "10min"):
            tests.append(("nfl", f"R3 NFL first turnover, {mode}, {ex}", nfl_turnover(G["nfl"], mode, ex)))
    for buy in ("defence", "offence"):
        for ex in ("hold", "10min"):
            tests.append(("nfl", f"R4 NFL first red-zone trip, buy {buy}, {ex}", nfl_redzone(G["nfl"], buy, ex)))
    for buy in ("leader", "trailer"):
        tests.append(("mlb", f"R5 MLB 7th+ tying run in scoring position, buy {buy}", mlb_rally(G["mlb"], buy)))
    for buy in ("foul_team", "opponent"):
        for ex in ("hold", "10min"):
            tests.append(("nba", f"R6 NBA star foul trouble, buy {buy}, {ex}", nba_fouls(G["nba"], buy, ex)))
    C = load_cs2()
    pc = list(zip(C[::2], C[1::2]))
    print("cs2 matches", len(pc))
    for L in (70, 80, 90):
        tests.append(("cs2", f"R7 CS2 first cross {L}c, hold", [(d, v) for d, _, v in s2.cross_level(pc, L, None)]))
    tests.append(("cs2", "R7 CS2 follow first 8c+ jump, hold", [(d, v) for d, _, v in s2.follow_jump(pc, 8, "hold")]))

    S = []
    for lg, name, rows in tests:
        dates = sorted(d for d, _ in rows)
        med = dates[len(dates) // 2] if dates else ""
        S.append(s2.summarise(name, [(d, lg, v) for d, v in rows], lambda _lg, m=med: m))
    for s, a in zip(S, w.holm([s["p"] for s in S])):
        s["holm"] = a
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "round3.json", "w") as f:
        json.dump(dict(matched={k: len(v) for k, v in G.items()}, cs2=len(pc), tests=S), f, indent=1, default=float)
    for s in sorted(S, key=lambda s: -(s["net"] if s["net"] == s["net"] else -99)):
        print(f"{s['name']:52s} n{s['n']:5d} net{s['net']:+6.2f} ex{s['explore']:+6.2f} cf{s['confirm']:+6.2f} "
              f"win{s['win']:.2f} p{s['p']:.3f} holm{s['holm']:.2f}")


if __name__ == "__main__":
    main()
