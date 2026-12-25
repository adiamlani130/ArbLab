"""Live, fee-aware arbitrage scan across every open Kalshi event and every open
Polymarket (international) event.

One pass:
  1. Pull all open Kalshi events with nested markets (~16k events, ~140k markets,
     about 75 s) and the per-series fee table (fee_type, fee_multiplier).
  2. Pull all open Polymarket events (~13k events, ~200k markets, about 60 s);
     each market carries its own feeSchedule.
  3. Run every scanner in catalog.scanned() on that snapshot.

Each opportunity is priced at top-of-book asks (taker fills), with each leg's
fee computed per order at the real size and rounded the way the venue rounds.
Sizing follows the playbook arb rule: every leg must fit 2% of that venue's
bankroll, and the whole set must fit the bankroll. `net_total` is dollars at
that size. Gross > 0 but net <= 0 rows are kept as "near misses".

Quotes from one pass are not simultaneous to the second (the sweep takes about
two minutes), so a hit is a lead to re-check, not a fill. Several passes a few
minutes apart measure whether a hit lasts long enough for a person to act.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from itertools import combinations

from .config import KALSHI_API, POLY_CLOB, POLY_GAMMA, SPORTS
from .fees import kalshi_series_fee, poly_intl_fee
from .http import RateLimitedSession

from .bankroll import BANKROLL, RISK

_K = RateLimitedSession(rate_per_s=3.0)
CHECKED: dict[str, int] = defaultdict(int)   # candidates examined per strategy, last pass
_P = RateLimitedSession(rate_per_s=5.0)


def _f(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00").replace(" ", "T")).timestamp()
    except ValueError:
        return None


# ------------------------------------------------------------------ snapshots
def kalshi_snapshot() -> tuple[list[dict], dict]:
    """All open events (with markets) and {series_ticker: (fee_type, multiplier)}."""
    events, cur = [], None
    while True:
        p = {"status": "open", "with_nested_markets": "true", "limit": 200}
        if cur:
            p["cursor"] = cur
        d = _K.get_json(f"{KALSHI_API}/events", p, tries=12)
        events += d.get("events") or []
        cur = d.get("cursor")
        if not cur or not d.get("events"):
            break
    series = _K.get_json(f"{KALSHI_API}/series").get("series", [])
    fees = {s["ticker"]: (s.get("fee_type") or "quadratic", _f(s.get("fee_multiplier"), 1.0)) for s in series}
    return events, fees


def poly_snapshot() -> list[dict]:
    events, cur = [], None
    while True:
        p = {"closed": "false", "limit": 500}
        if cur:
            p["after_cursor"] = cur
        d = _P.get_json(f"{POLY_GAMMA}/events/keyset", p, tries=12)
        events += d.get("events") or []
        cur = d.get("next_cursor")
        if not cur or not d.get("events"):
            break
    return events


# ------------------------------------------------------------------ Kalshi quotes
def _kq(m: dict) -> dict:
    """Executable top of book for one Kalshi market (None where no offer)."""
    ya, ya_sz = _f(m.get("yes_ask_dollars")), _f(m.get("yes_ask_size_fp"), 0.0)
    yb, yb_sz = _f(m.get("yes_bid_dollars")), _f(m.get("yes_bid_size_fp"), 0.0)
    na = _f(m.get("no_ask_dollars"))
    return {
        "ticker": m["ticker"],
        "yes_ask": ya if ya and 0 < ya < 1 and ya_sz > 0 else None, "yes_ask_size": ya_sz,
        "no_ask": na if na and 0 < na < 1 and yb_sz > 0 else None, "no_ask_size": yb_sz,
        "close": _ts(m.get("expected_expiration_time")) or _ts(m.get("close_time")),
        "title": m.get("yes_sub_title") or m.get("title"),
    }


def _size_legs(legs: list[dict], payoff_per_set: float, venue: str, fee_fn) -> dict:
    """Pick the set count k under the 2% rule and compute net dollars.
    legs: [{price, depth, ...}]; fee_fn(leg, k) -> fee dollars for k contracts."""
    budget = BANKROLL[venue] * RISK
    depth = min((l["depth"] for l in legs if l.get("depth") is not None), default=1.0)
    k_cap = max(1, int(depth)) if depth and depth >= 1 else 1
    k = 1
    for cand in range(1, min(k_cap, 500) + 1):
        if all(cand * l["price"] + fee_fn(l, cand) <= budget + 1e-9 for l in legs) and \
                cand * sum(l["price"] for l in legs) <= BANKROLL[venue]:
            k = cand
        else:
            break
    cost = sum(l["price"] for l in legs)
    fees = sum(fee_fn(l, k) for l in legs)
    fees1 = sum(fee_fn(l, 1) for l in legs)
    net_total = k * (payoff_per_set - cost) - fees
    return {"cost": round(cost, 4), "payoff": payoff_per_set, "gross": round(payoff_per_set - cost, 4),
            "fees_1": round(fees1, 4), "net_1": round(payoff_per_set - cost - fees1, 4),
            "sets": k, "fees": round(fees, 4), "net_total": round(net_total, 4),
            "capital": round(k * cost + fees, 2), "depth": depth,
            "fits_2pct": all(l["price"] + fee_fn(l, 1) <= budget + 1e-9 for l in legs)}


def _finish(row: dict, close_ts: float | None, now: float) -> dict:
    days = max((close_ts - now) / 86400, 1 / 24) if close_ts else None
    row["days_to_close"] = round(days, 2) if days else None
    if days and row["capital"] > 0:
        row["ann_return"] = round(row["net_total"] / row["capital"] * 365 / days, 3)
    else:
        row["ann_return"] = None
    return row


def _kfee(fees: dict):
    def fn(leg, k):
        ft, mult = fees.get(leg["series"], ("quadratic", 1.0))
        return kalshi_series_fee(leg["price"], k, ft, mult)
    return fn


def _ladder_key(ticker: str) -> str:
    """Ticker with its strike removed, so one player's / team's / city's ladder
    groups together: KXNBA3PT-..-LALLDONCIC77-5 -> KXNBA3PT-..-LALLDONCIC77,
    KXNBASPREAD-..-GSW26 -> KXNBASPREAD-..-GSW, KXNBATOTAL-..-208 -> KXNBATOTAL-.."""
    parts = ticker.split("-")
    if re.fullmatch(r"[\d.]+", parts[-1]):
        return "-".join(parts[:-1])
    return "-".join(parts[:-1] + [re.sub(r"[\d.]+$", "", parts[-1])])


def _strike_in(x: float, label: str | None) -> bool:
    """True if the strike number shows in the contract label (guards against
    events that reuse strikes for unrelated targets)."""
    if not label:
        return False
    nums = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", label.replace(",", ""))}
    return any(abs(n - x) <= 1.0 for n in nums)


def _exhaustive(event: dict, mkts: list[dict]) -> str:
    st = [m.get("strike_type") for m in mkts]
    if event["series_ticker"] in {v["game"] for v in SPORTS.values()}:
        return "yes" if event["series_ticker"] not in ("KXNFLGAME",) else "likely (NFL ties)"
    if any(s in ("less", "less_or_equal") for s in st) and any(s in ("greater", "greater_or_equal") for s in st) \
            and all(s in ("less", "less_or_equal", "greater", "greater_or_equal", "between") for s in st):
        return "yes (bucket partition)"
    return "unverified"


def scan_kalshi(events: list[dict], fees: dict, now: float) -> list[dict]:
    out = []
    fee_fn = _kfee(fees)
    for e in events:
        mk = [m for m in e.get("markets", [])]
        if not mk:
            continue
        active = [m for m in mk if m.get("status") == "active"]
        all_active = len(active) == len(mk)
        qs = [dict(_kq(m), series=e["series_ticker"]) for m in active]
        base = {"venue": "kalshi", "event": e["event_ticker"], "title": e.get("title"), "tradable": True}

        # --- exclusive NO basket: gross = sum over chosen legs of (1 - no_ask) - 1
        if e.get("mutually_exclusive") and all_active and len(qs) >= 2:
            CHECKED["k_excl_no"] += 1
            CHECKED["k_excl_yes"] += 1
            legs = []
            for q in qs:
                if q["no_ask"] is None:
                    continue
                leg = {"ticker": q["ticker"], "side": "no", "price": q["no_ask"], "depth": q["no_ask_size"],
                       "series": q["series"], "close": q["close"]}
                if 1 - q["no_ask"] - fee_fn(leg, 1) > 0:
                    legs.append(leg)
            if len(legs) >= 2 and sum(1 - l["price"] for l in legs) > 1:
                r = _size_legs(legs, len(legs) - 1, "kalshi", fee_fn)
                out.append(_finish(dict(base, strategy="k_excl_no", legs=_legstr(legs), n_legs=len(legs),
                                        locked=True, note=f"{len(qs)} outcomes, bought NO on {len(legs)}", **r),
                                   max(l["close"] or 0 for l in legs) or None, now))

        # --- exhaustive YES basket
        if e.get("mutually_exclusive") and all_active and len(qs) >= 2 and all(q["yes_ask"] for q in qs):
            if sum(q["yes_ask"] for q in qs) < 1:
                legs = [{"ticker": q["ticker"], "side": "yes", "price": q["yes_ask"], "depth": q["yes_ask_size"],
                         "series": q["series"], "close": q["close"]} for q in qs]
                ex = _exhaustive(e, active)
                r = _size_legs(legs, 1.0, "kalshi", fee_fn)
                out.append(_finish(dict(base, strategy="k_excl_yes", legs=_legstr(legs), n_legs=len(legs),
                                        locked=ex.startswith("yes"), note=f"exhaustive: {ex}", **r),
                                   max(l["close"] or 0 for l in legs) or None, now))

        # --- threshold ladders: P(>x) non-increasing in x
        groups = defaultdict(list)
        for m, q in zip(active, qs):
            stt = m.get("strike_type")
            # one-sided strikes only (some series mislabel exact buckets as 'less')
            if stt in ("greater", "greater_or_equal") and _f(m.get("floor_strike")) is not None \
                    and m.get("cap_strike") is None:
                x, sign = _f(m["floor_strike"]), 1
            elif stt in ("less", "less_or_equal") and _f(m.get("cap_strike")) is not None \
                    and m.get("floor_strike") is None:
                x, sign = _f(m["cap_strike"]), -1
            else:
                continue
            # same settlement time too, so 'by 2025' vs 'by 2030' targets are not mixed
            groups[(_ladder_key(m["ticker"]), sign, stt, q["close"])].append((x, q))
        for (_, sign, _, _), g in groups.items():
            if len(g) < 2:
                continue
            g.sort(key=lambda t: t[0] * sign)           # first = more likely (lower 'greater' strike)
            for (x1, q1), (x2, q2) in combinations(g, 2):
                CHECKED["k_ladder"] += 1
                if x1 == x2 or q1["yes_ask"] is None or q2["no_ask"] is None:
                    continue
                if q1["yes_ask"] + q2["no_ask"] >= 1:
                    continue
                legs = [{"ticker": q1["ticker"], "side": "yes", "price": q1["yes_ask"], "depth": q1["yes_ask_size"],
                         "series": q1["series"], "close": q1["close"]},
                        {"ticker": q2["ticker"], "side": "no", "price": q2["no_ask"], "depth": q2["no_ask_size"],
                         "series": q2["series"], "close": q2["close"]}]
                r = _size_legs(legs, 1.0, "kalshi", fee_fn)
                ok = _strike_in(x1, q1["title"]) and _strike_in(x2, q2["title"])
                out.append(_finish(dict(base, strategy="k_ladder", legs=_legstr(legs), n_legs=2, locked=ok,
                                        note=f"{q1['title']} vs {q2['title']}"
                                        + ("" if ok else " (strike not in the label: check it is one ladder)"), **r),
                                   max(q1["close"] or 0, q2["close"] or 0) or None, now))
    return out


def scan_kalshi_game_lines(events: list[dict], fees: dict, now: float) -> list[dict]:
    """Winner <-> spread <-> total relations across a game's events (reuses
    studies.linked._relations). Pairs inside one event are left to k_ladder."""
    import pandas as pd
    from .relations import game_relations as _relations
    fee_fn = _kfee(fees)
    kind_of = {}
    for sp, v in SPORTS.items():
        for kind, s in (("ml", v.get("game")), ("spread", v.get("spread")), ("total", v.get("total"))):
            if s:
                kind_of[s] = kind
    rows, q = [], {}
    for e in events:
        kind = kind_of.get(e["series_ticker"])
        if not kind:
            continue
        for m in e.get("markets", []):
            if m.get("status") != "active":
                continue
            qq = dict(_kq(m), series=e["series_ticker"], event=e["event_ticker"])
            q[m["ticker"]] = qq
            suffix = m["ticker"].rsplit("-", 1)[-1]
            rows.append({"ticker": m["ticker"], "event_ticker": e["event_ticker"], "kind": kind,
                         "key": e["event_ticker"].split("-", 1)[1], "floor_strike": _f(m.get("floor_strike")),
                         "team": "" if kind == "total" else re.sub(r"\d+$", "", suffix)})
    if not rows:
        return []
    df = pd.DataFrame(rows)
    out = []
    for key, g in df.groupby("key"):
        for typ, a, b in _relations(g):
            CHECKED["k_game_lines"] += 1
            qa, qb = q[a], q[b]
            if qa["event"] == qb["event"] and typ == "nested":
                continue
            if typ == "nested":
                la, lb = ("yes", qa["yes_ask"], qa["yes_ask_size"]), ("no", qb["no_ask"], qb["no_ask_size"])
            elif typ == "exclusive":
                la, lb = ("no", qa["no_ask"], qa["no_ask_size"]), ("no", qb["no_ask"], qb["no_ask_size"])
            else:
                continue  # 'pair' is the exclusive basket on the game event
            if la[1] is None or lb[1] is None or la[1] + lb[1] >= 1:
                continue
            legs = [{"ticker": a, "side": la[0], "price": la[1], "depth": la[2], "series": qa["series"], "close": qa["close"]},
                    {"ticker": b, "side": lb[0], "price": lb[1], "depth": lb[2], "series": qb["series"], "close": qb["close"]}]
            r = _size_legs(legs, 1.0, "kalshi", fee_fn)
            out.append(_finish(dict(venue="kalshi", event=key, title=f"{qa['title']} / {qb['title']}", tradable=True,
                                    strategy="k_game_lines", legs=_legstr(legs), n_legs=2, locked=True, note=typ, **r),
                               max(qa["close"] or 0, qb["close"] or 0) or None, now))
    return out


# ------------------------------------------------------------------ Polymarket
def _pm_live(m: dict) -> bool:
    return bool(m.get("active")) and not m.get("closed") and m.get("acceptingOrders", True) and m.get("enableOrderBook", True)


def _pfee(leg, k):
    return poly_intl_fee(leg["price"], k, leg.get("rate"), leg.get("exp", 1.0))


def _pleg(m: dict, side: str, price: float) -> dict:
    fs = m.get("feeSchedule") or {}
    toks = m.get("clobTokenIds")
    toks = json.loads(toks) if isinstance(toks, str) else (toks or [])
    return {"ticker": m.get("slug") or m.get("conditionId"), "side": side, "price": price, "depth": None,
            "rate": _f(fs.get("rate"), 0.0) if m.get("feesEnabled") else 0.0, "exp": _f(fs.get("exponent"), 1.0),
            "token": (toks[0] if side == "yes" else toks[1]) if len(toks) == 2 else None,
            "close": _ts(m.get("endDate")), "label": m.get("groupItemTitle") or m.get("question")}


def _pure_date(label: str | None) -> float | None:
    """'January 31, 2027' -> timestamp; anything with extra text -> None."""
    if not label:
        return None
    from dateutil import parser
    if not re.fullmatch(r"[A-Za-z]{3,9}\.? \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9} \d{4}", label.strip()):
        return None
    try:
        return parser.parse(label.strip(), default=datetime(2000, 12, 31)).timestamp()
    except (ValueError, OverflowError):
        return None


def scan_poly(events: list[dict], now: float) -> list[dict]:
    out = []
    for e in events:
        mk = [m for m in e.get("markets", []) if _pm_live(m)]
        if len(mk) < 2 or e.get("ended"):
            continue
        base = {"venue": "polymarket-intl", "event": e.get("slug"), "title": e.get("title"), "tradable": False}
        if e.get("negRisk"):
            CHECKED["pm_negrisk_yes"] += 1
            CHECKED["pm_negrisk_no"] += 1
            # YES basket: every live outcome must have an ask
            asks = [_f(m.get("bestAsk")) for m in mk]
            if all(a and 0 < a < 1 for a in asks) and sum(asks) < 1:
                legs = [_pleg(m, "yes", a) for m, a in zip(mk, asks)]
                r = _size_legs(legs, 1.0, "poly", _pfee)
                idle = [m.get("groupItemTitle") or "?" for m in e.get("markets", []) if not m.get("closed") and not _pm_live(m)]
                note = (f"not exhaustive: {len(idle)} outcome(s) not trading (e.g. {idle[-1]})" if idle else
                        "augmented event (outcomes can be added)" if e.get("negRiskAugmented") else "")
                out.append(_finish(dict(base, strategy="pm_negrisk_yes", legs=_legstr(legs), n_legs=len(legs),
                                        locked=not idle, note=note, **r),
                                   max(l["close"] or 0 for l in legs) or None, now))
            # NO basket over legs with a bid
            legs = []
            for m in mk:
                b = _f(m.get("bestBid"))
                if b and 0 < b < 1:
                    leg = _pleg(m, "no", round(1 - b, 4))
                    if b - _pfee(leg, 1) > 0:
                        legs.append(leg)
            if len(legs) >= 2 and sum(1 - l["price"] for l in legs) > 1:
                r = _size_legs(legs, len(legs) - 1, "poly", _pfee)
                out.append(_finish(dict(base, strategy="pm_negrisk_no", legs=_legstr(legs), n_legs=len(legs),
                                        locked=True, note=f"{len(mk)} outcomes", **r),
                                   max(l["close"] or 0 for l in legs) or None, now))
        else:
            # 'by <date>' nesting: same question, different deadlines
            qs = [m.get("question") or "" for m in mk]
            if not all(re.search(r"\b(by|before)\b", s, re.I) for s in qs):
                continue
            # each outcome label must be a bare date (endDate is not reliable for ordering)
            dated = [(_pure_date(m.get("groupItemTitle")), m) for m in mk]
            if any(d is None for d, _ in dated):
                continue
            dated.sort(key=lambda t: t[0])
            for (d1, m1), (d2, m2) in combinations(dated, 2):
                CHECKED["pm_date_ladder"] += 1
                if d1 == d2:
                    continue
                bid_early, ask_late = _f(m1.get("bestBid")), _f(m2.get("bestAsk"))
                if not bid_early or not ask_late or not (0 < ask_late < 1):
                    continue
                no_early = round(1 - bid_early, 4)
                if ask_late + no_early >= 1:
                    continue
                legs = [_pleg(m2, "yes", ask_late), _pleg(m1, "no", no_early)]
                r = _size_legs(legs, 1.0, "poly", _pfee)
                out.append(_finish(dict(base, strategy="pm_date_ladder", legs=_legstr(legs), n_legs=2, locked=True,
                                        note=f"YES '{legs[0]['label']}' + NO '{legs[1]['label']}'", **r),
                                   _ts(m2.get("endDate")), now))
    return out


POLY_PREFIX = {"nba": "nba", "nfl": "nfl", "nhl": "nhl", "ncaaf": "cfb", "ncaamb": "cbb", "mlb": "mlb"}
MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def scan_cross(k_events: list[dict], fees: dict, p_events: list[dict], now: float) -> list[dict]:
    """Kalshi game winner vs Polymarket moneyline on the same game (2-way sports)."""
    by_slug = {e.get("slug"): e for e in p_events}
    fee_fn_k = _kfee(fees)
    out = []
    game_series = {v["game"]: sp for sp, v in SPORTS.items() if sp in POLY_PREFIX}
    for e in k_events:
        sp = game_series.get(e["series_ticker"])
        if not sp:
            continue
        mk = [m for m in e.get("markets", []) if m.get("status") == "active"]
        if len(mk) != 2:
            continue
        mt = re.match(r"(\d{2})([A-Z]{3})(\d{2})(\d{4})?([A-Z]+)$", e["event_ticker"].split("-", 1)[1])
        if not mt:
            continue
        yy, mon, dd, _, _teams = mt.groups()
        date = f"20{yy}-{MON[mon]:02d}-{dd}"
        codes = [m["ticker"].rsplit("-", 1)[1] for m in mk]
        pe = None
        for a, b in ((codes[0], codes[1]), (codes[1], codes[0])):
            pe = by_slug.get(f"{POLY_PREFIX[sp]}-{a.lower()}-{b.lower()}-{date}")
            if pe:
                order = (a, b)
                break
        if not pe or pe.get("ended"):
            continue
        ml = [m for m in pe.get("markets", []) if m.get("sportsMarketType") == "moneyline" and _pm_live(m)]
        if not ml:
            continue
        pm = ml[0]
        CHECKED["x_venue_game"] += 1
        bid0, ask0 = _f(pm.get("bestBid")), _f(pm.get("bestAsk"))   # outcome 0 = order[0]
        if not bid0 or not ask0:
            continue
        kq = {m["ticker"].rsplit("-", 1)[1]: dict(_kq(m), series=e["series_ticker"]) for m in mk}
        for i, team in enumerate(order):
            other = order[1 - i]
            # Kalshi: buy 'team wins' as YES team or NO other, whichever is cheaper
            opts = [(kq[team]["yes_ask"], kq[team]["yes_ask_size"], kq[team]["ticker"], "yes"),
                    (kq[other]["no_ask"], kq[other]["no_ask_size"], kq[other]["ticker"], "no")]
            opts = [o for o in opts if o[0]]
            if not opts:
                continue
            kp, kd, kt, ks = min(opts)
            # Polymarket: buy 'other wins'
            pprice = ask0 if i == 1 else round(1 - bid0, 4)
            pleg = _pleg(pm, "yes" if i == 1 else "no", pprice)
            if kp + pprice >= 1:
                continue
            kleg = {"ticker": kt, "side": ks, "price": kp, "depth": kd, "series": e["series_ticker"], "close": kq[team]["close"]}
            fk1 = fee_fn_k(kleg, 1); fp1 = _pfee(pleg, 1)
            net = 1 - kp - pprice - fk1 - fp1
            row = {"venue": "kalshi+polymarket-intl", "event": e["event_ticker"], "title": pe.get("title"),
                   "tradable": False, "strategy": "x_venue_game", "n_legs": 2, "locked": True,
                   "legs": f"KALSHI {ks.upper()} {kt} @{kp:.2f} | POLY {pleg['side'].upper()} {pm.get('slug')} @{pprice:.2f}",
                   "note": ("IN-GAME, quotes not simultaneous; " if pe.get("live") else "")
                           + "rules differ on ties/postponement; Polymarket intl is a proxy for Polymarket US",
                   "cost": round(kp + pprice, 4), "payoff": 1.0, "gross": round(1 - kp - pprice, 4),
                   "fees_1": round(fk1 + fp1, 4), "net_1": round(net, 4), "sets": 1, "fees": round(fk1 + fp1, 4),
                   "net_total": round(net, 4), "capital": round(kp + pprice + fk1 + fp1, 2), "depth": kd,
                   "fits_2pct": True}
            out.append(_finish(row, kq[team]["close"], now))
    return out


def poly_depth(rows: list[dict], p_events: list[dict]) -> None:
    """For Polymarket hits with net > 0, read the real order book for size at the ask."""
    tok_of = {}
    for e in p_events:
        for m in e.get("markets", []):
            toks = m.get("clobTokenIds")
            toks = json.loads(toks) if isinstance(toks, str) else (toks or [])
            if len(toks) == 2:
                tok_of[(m.get("slug") or m.get("conditionId"), "yes")] = toks[0]
                tok_of[(m.get("slug") or m.get("conditionId"), "no")] = toks[1]
    for r in rows:
        if not r["venue"].startswith("polymarket") or r["net_1"] <= 0:
            continue
        depths = []
        for part in r["legs"].split(" | "):
            mt = re.match(r"(YES|NO) (\S+) @", part)
            if not mt:
                continue
            tok = tok_of.get((mt.group(2), mt.group(1).lower()))
            if not tok:
                continue
            try:
                b = _P.get_json(f"{POLY_CLOB}/book", {"token_id": tok})
                asks = sorted(((float(a["price"]), float(a["size"])) for a in b.get("asks", [])))
                depths.append(asks[0][1] if asks else 0.0)
            except Exception:
                pass
        if depths:
            r["depth"] = min(depths)


def _legstr(legs: list[dict]) -> str:
    return " | ".join(f"{l['side'].upper()} {l['ticker']} @{l['price']:.2f}" for l in legs)


def run_pass(do_poly: bool = True) -> tuple[list[dict], dict]:
    CHECKED.clear()
    t0 = time.time()
    k_events, fees = kalshi_snapshot()
    t1 = time.time()
    p_events = poly_snapshot() if do_poly else []
    t2 = time.time()
    now = time.time()
    rows = scan_kalshi(k_events, fees, now) + scan_kalshi_game_lines(k_events, fees, now)
    if do_poly:
        rows += scan_poly(p_events, now) + scan_cross(k_events, fees, p_events, now)
        poly_depth(rows, p_events)
    stats = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "kalshi_events": len(k_events), "kalshi_markets": sum(len(e.get("markets", [])) for e in k_events),
             "poly_events": len(p_events), "poly_markets": sum(len(e.get("markets", [])) for e in p_events),
             "kalshi_s": round(t1 - t0), "poly_s": round(t2 - t1), "checked": dict(CHECKED)}
    for r in rows:
        r["pass_ts"] = stats["ts"]
    return rows, stats
