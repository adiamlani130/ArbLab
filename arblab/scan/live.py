"""LIVE in-game arbitrage watcher (paper only: it never places an order).

Question it answers: if you had bots on Kalshi and Polymarket during today's
games, how much locked arbitrage would they have caught after fees, at the
order size the 2% rule allows?

Each cycle (about every 3-4 s, limited by Kalshi's ~4 requests/s public limit):
  * Kalshi: top-of-book YES bid/ask and size for every open game-winner market
    (and spread / total ladders for NBA, NHL and college football) of today's games.
  * Polymarket international: full order books of the matched moneyline market
    (one POST /books call). Polymarket US needs an API key even to
    read, so the international book is a proxy and is labelled that way.

Locked trades checked (each pays at least $1 whatever happens):
  k_pair    Kalshi, both team markets: YES+YES < $1, or NO+NO < $1
  p_pair    Polymarket, both outcome tokens of the moneyline < $1
  cross     team A on Kalshi (YES A, or NO on B) + team B on Polymarket < $1
  k_nested / k_exclusive   Kalshi winner vs spread vs total contradictions
            (relations in arblab.scan.relations)

Every opportunity within 2c of breaking even is logged with gross edge, fees,
size on the book, and the profit at (a) 1 contract, (b) the 2%-rule size for your bankroll,
(c) all the size shown at the top of the book. `report()` stitches polls into
episodes (consecutive polls where the trade stayed profitable) and totals them.

What it cannot see: anything that opens and closes between polls; whether an
order sent after the poll would still find the price (the NBA paper by Cheng,
Yang & Zou 2026 found a median 3.6 s life); queue position; Polymarket US
prices (proxied by the international book); and Kalshi quotes of different
series are fetched up to ~3 s apart within one cycle.
"""
from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from .config import KALSHI_API, POLY_CLOB, POLY_GAMMA, SPORTS
from .fees import POLY_US_TAKER_API, kalshi_fee, poly_intl_fee, poly_us_fee
from .http import RateLimitedSession
from .relations import game_relations as _relations

from .bankroll import BANKROLL, RISK
NEAR = 0.02           # log anything within 2c (gross after fees at 1 contract) of profit

# sport -> Polymarket gamma tag; which Kalshi series to poll each cycle
POLY_TAG = {"nba": "nba", "nhl": "nhl", "ncaamb": "ncaa-basketball", "ncaaf": "cfb", "nfl": "nfl"}
LADDER_SPORTS = {"nba", "nhl", "nfl"}   # college ladders have 500-1000+ markets: too slow per cycle
MAX_FETCH_S = 8.0     # polls slower than this are left out of the report
NEAR_LOG_S = 30.0     # a near-miss (not profitable) trade is logged at most every 30 s
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

_K = RateLimitedSession(rate_per_s=2.5, timeout=10)
_P = RateLimitedSession(rate_per_s=5.0, timeout=10)


def _f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _norm(s: str) -> str:
    s = (s or "").lower().replace("&", "and").replace("st.", "state").replace("saint", "st")
    return re.sub(r"[^a-z0-9 ]", "", s).strip()


# ---------------------------------------------------------------- discovery
@dataclass
class Game:
    key: str                      # e.g. 26DEC22DALGSW
    sport: str
    teams: dict                   # kalshi team code -> name
    ml: dict                      # team code -> kalshi winner ticker
    start_ts: float | None = None
    poly_slug: str | None = None
    poly_tokens: dict = field(default_factory=dict)   # team code -> token id
    poly_fee_rate: float = 0.0
    poly_min_size: float = 0.0


def _kalshi_open(series: str, attempts: int = 4) -> list[dict]:
    """Every open market of a series. Kalshi 429s come in bursts at game time, so a
    failed pull is retried after a pause instead of killing the watcher."""
    for i in range(attempts):
        try:
            return _kalshi_open_once(series)
        except RuntimeError:
            if i == attempts - 1:
                raise
            time.sleep(10 * (i + 1))
    return []


def _kalshi_open_once(series: str, tries: int = 6) -> list[dict]:
    out, cur = [], None
    while True:
        p = {"series_ticker": series, "status": "open", "limit": 1000}
        if cur:
            p["cursor"] = cur
        d = _K.get_json(f"{KALSHI_API}/markets", p, tries=tries)
        out += d.get("markets") or []
        cur = d.get("cursor")
        if not cur or not d.get("markets"):
            return out


def _day_keys(now: datetime) -> set[str]:
    """Kalshi date stamps (YYMONDD) for 'today' in US time: games after midnight
    ET still carry the previous day's stamp."""
    et = now - timedelta(hours=5)
    return {f"{d:%y}{MON[d.month - 1]}{d:%d}" for d in (et, et - timedelta(hours=8))}


def _poly_events(sport: str, now: datetime) -> list[dict]:
    tag = POLY_TAG.get(sport)
    if not tag:
        return []
    return _P.get_json(f"{POLY_GAMMA}/events", {
        "tag_slug": tag, "closed": "false", "limit": 200,
        "end_date_min": (now - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_date_max": (now + timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")})


def _match_score(kcode: str, kname: str, pname: str, slug_code: str | None) -> float:
    a, b = _norm(kname), _norm(pname)
    s = difflib.SequenceMatcher(None, a, b).ratio()
    if a and (b.startswith(a) or a in b):
        s += 1.0
    if slug_code and slug_code.lower() == kcode.lower():
        s += 1.0
    return s


def _attach_poly(g: Game, events: list[dict], date: str) -> None:
    best = (0.0, None, None)
    for e in events:
        slug = e.get("slug", "")
        if not slug.endswith(date):
            continue
        ml = [m for m in e.get("markets", []) if m.get("sportsMarketType") == "moneyline" and not m.get("closed")]
        if not ml:
            continue
        m = ml[0]
        outs = json.loads(m["outcomes"]) if isinstance(m.get("outcomes"), str) else m.get("outcomes")
        toks = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds")
        if not outs or len(outs) != 2 or not toks:
            continue
        parts = slug.split("-")
        slug_codes = parts[1:3] if len(parts) == 6 else [None, None]
        codes = list(g.teams)
        if len(codes) != 2:
            return
        for perm in (codes, codes[::-1]):
            sc = sum(_match_score(perm[i], g.teams[perm[i]], outs[i], slug_codes[i]) for i in range(2))
            if slug_codes[0] and [c.lower() for c in perm] == slug_codes:
                sc += 1.0       # both Kalshi codes are the slug's codes (NBA: "Dallas" vs "Mavericks")
            if sc > best[0]:
                fs = m.get("feeSchedule") or {}
                best = (sc, e, {"slug": slug, "tokens": {perm[0]: toks[0], perm[1]: toks[1]},
                                "rate": _f(fs.get("rate"), 0.0), "min": _f(m.get("orderMinSize"), 0.0),
                                "start": e.get("startTime") or m.get("gameStartTime")})
    sc, e, info = best
    if info and sc >= 2.6:   # both names clearly matched (or codes + names)
        g.poly_slug, g.poly_tokens = info["slug"], info["tokens"]
        g.poly_fee_rate, g.poly_min_size = info["rate"], info["min"]
        if info["start"]:
            try:
                g.start_ts = datetime.fromisoformat(str(info["start"]).replace("Z", "+00:00").replace(" ", "T")).timestamp()
            except ValueError:
                pass


def discover(sports: list[str], log=print, ladders: bool = True, fast: bool = False) -> tuple[list[Game], dict]:
    """Today's games on Kalshi, matched to Polymarket. fast=True (used for the
    periodic refresh) fails at the first rate-limit instead of backing off."""
    now = datetime.now(timezone.utc)
    days = _day_keys(now)
    games: list[Game] = []
    series_by_sport: dict[str, list[str]] = {}
    for sp in sports:
        cfg = SPORTS[sp]
        ser = [cfg["game"]] + ([cfg[k] for k in ("spread", "total") if k in cfg] if ladders and sp in LADDER_SPORTS else [])
        series_by_sport[sp] = ser
        raw = _kalshi_open_once(cfg["game"], tries=1) if fast else _kalshi_open(cfg["game"])
        mk = [m for m in raw if m["event_ticker"].split("-", 1)[1][:7] in days]
        by_ev: dict[str, list[dict]] = {}
        for m in mk:
            by_ev.setdefault(m["event_ticker"], []).append(m)
        evs = _poly_events(sp, now)
        for ev, ms in by_ev.items():
            if len(ms) != 2:      # skip anything with a tie outcome
                continue
            key = ev.split("-", 1)[1]
            teams = {m["ticker"].rsplit("-", 1)[1]: m.get("yes_sub_title") or "" for m in ms}
            g = Game(key=key, sport=sp, teams=teams, ml={m["ticker"].rsplit("-", 1)[1]: m["ticker"] for m in ms})
            occ = ms[0].get("occurrence_datetime")
            if occ:
                g.start_ts = datetime.fromisoformat(occ.replace("Z", "+00:00")).timestamp() - 3 * 3600
            yy, mon, dd = key[:2], key[2:5], key[5:7]
            _attach_poly(g, evs, f"20{yy}-{MON.index(mon) + 1:02d}-{dd}")
            games.append(g)
        n_p = sum(1 for g in games if g.sport == sp and g.poly_slug)
        log(f"{sp}: {sum(1 for g in games if g.sport == sp)} Kalshi games today, {n_p} matched on Polymarket")
    return games, series_by_sport


# ---------------------------------------------------------------- quotes
def kalshi_quotes(series: list[str], keys: set[str], failed: list | None = None) -> tuple[dict, pd.DataFrame]:
    """{ticker: (bid, bid_size, ask, ask_size)} and a leg table for ladders.
    A series that gets rate-limited is skipped for this cycle (its markets are
    simply missing, so no trade is built on an old quote); names go in `failed`."""
    q, rows = {}, []
    for s in series:
        try:
            ms = _kalshi_open_once(s, tries=1)
        except Exception:
            if failed is not None:
                failed.append(s)
            time.sleep(1.0)
            continue
        for m in ms:
            key = m["event_ticker"].split("-", 1)[1]
            if key not in keys or m.get("status") not in ("active", "open", None):
                continue
            bid, ask = _f(m.get("yes_bid_dollars"), 0.0), _f(m.get("yes_ask_dollars"), 1.0)
            q[m["ticker"]] = (bid, _f(m.get("yes_bid_size_fp"), 0.0), ask, _f(m.get("yes_ask_size_fp"), 0.0))
            suffix = m["ticker"].rsplit("-", 1)[1]
            kind = "ml" if s.endswith("GAME") else ("spread" if s.endswith("SPREAD") else "total")
            rows.append({"ticker": m["ticker"], "key": key, "kind": kind, "floor_strike": _f(m.get("floor_strike")),
                         "team": "" if kind == "total" else re.sub(r"\d+$", "", suffix)})
    return q, pd.DataFrame(rows)


def poly_books(tokens: list[str]) -> dict:
    """{token: (best_bid, bid_size, best_ask, ask_size, book_ts)} from one POST /books."""
    out = {}
    for i in range(0, len(tokens), 100):
        chunk = tokens[i:i + 100]
        try:
            r = _P.s.post(f"{POLY_CLOB}/books", json=[{"token_id": t} for t in chunk], timeout=10)
            r.raise_for_status()
        except requests.RequestException:
            continue
        for b in r.json():
            bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids", [])]
            asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks", [])]
            bb = max(bids) if bids else (0.0, 0.0)
            ba = min(asks) if asks else (1.0, 0.0)
            out[b["asset_id"]] = (bb[0], bb[1], ba[0], ba[1], _f(b.get("timestamp"), 0) / 1000)
    return out


# ---------------------------------------------------------------- sizing + fees
def _leg_fee(leg: dict, n: int, poly_basis: str) -> float:
    if leg["venue"] == "kalshi":
        return kalshi_fee(leg["price"], n)
    if poly_basis == "us":
        return poly_us_fee(leg["price"], n)
    return poly_intl_fee(leg["price"], n, leg.get("rate") or 0.05)


def _profit(legs: list[dict], n: int, poly_basis: str) -> float:
    return n * (1 - sum(l["price"] for l in legs)) - sum(_leg_fee(l, n, poly_basis) for l in legs)


def _rule_size(legs: list[dict]) -> int:
    """Largest n where, on each venue, cost + fees of that venue's legs fits 2% of
    its bankroll (a leg can fill without the other, so each venue's outlay is at risk)
    and the top of book has n on every leg."""
    n = int(min(l["size"] for l in legs))
    while n > 0:
        ok = True
        for v in ("kalshi", "poly"):
            vl = [l for l in legs if l["venue"] == v]
            if vl and sum(n * l["price"] + _leg_fee(l, n, "us") for l in vl) > BANKROLL[v] * RISK + 1e-9:
                ok = False
        if ok:
            return n
        n -= 1
    return 0


def _book_size(legs: list[dict], poly_basis: str) -> int:
    n = int(min(l["size"] for l in legs))
    # fees are ~linear, so if 1 contract is profitable the whole top of book is too
    # (except rounding); search down a little for the rounding case
    while n > 0 and _profit(legs, n, poly_basis) <= 0:
        n -= 1 if n < 50 else n // 10
    return max(n, 0)


def evaluate(kind: str, game: Game, legs: list[dict], now: float) -> dict | None:
    if any(not (0 < l["price"] < 1) or l["size"] <= 0 for l in legs):
        return None
    cost = sum(l["price"] for l in legs)
    has_poly = any(l["venue"] == "poly" for l in legs)
    p1_us = _profit(legs, 1, "us")
    p1_intl = _profit(legs, 1, "intl")
    if max(p1_us, p1_intl) < -NEAR:
        return None
    n_rule = _rule_size(legs)
    n_book_us = _book_size(legs, "us")
    n_book_intl = _book_size(legs, "intl") if has_poly else n_book_us
    phase = "pre" if (game.start_ts and now < game.start_ts) else "in"
    return {
        "ts": round(now, 2), "sport": game.sport, "game": game.key, "phase": phase, "kind": kind,
        "legs": [{k: l[k] for k in ("venue", "id", "side", "price", "size")} for l in legs],
        "key": f"{game.key}|{kind}|" + "+".join(f"{l['venue']}:{l['id']}:{l['side']}" for l in legs),
        "cost": round(cost, 4), "gross": round(1 - cost, 4),
        "net1_us": round(p1_us, 4), "net1_intl": round(p1_intl, 4),
        "n_rule": n_rule, "profit_rule": round(_profit(legs, n_rule, "us"), 4) if n_rule else 0.0,
        "n_book_us": n_book_us, "profit_book_us": round(_profit(legs, n_book_us, "us"), 4) if n_book_us else 0.0,
        "n_book_intl": n_book_intl,
        "profit_book_intl": round(_profit(legs, n_book_intl, "intl"), 4) if n_book_intl else 0.0,
        "poly_min_size_intl": game.poly_min_size if has_poly else None,
    }


def opportunities(games: list[Game], kq: dict, legs_df: pd.DataFrame, pb: dict, now: float) -> list[dict]:
    out = []

    def kleg(ticker, side):
        b, bs, a, as_ = kq[ticker]
        return {"venue": "kalshi", "id": ticker, "side": side,
                "price": a if side == "yes" else round(1 - b, 4), "size": as_ if side == "yes" else bs}

    for g in games:
        codes = list(g.ml)
        if len(codes) != 2 or not all(g.ml[c] in kq for c in codes):
            continue
        A, B = codes
        for side in ("yes", "no"):
            r = evaluate("k_pair", g, [kleg(g.ml[A], side), kleg(g.ml[B], side)], now)
            if r: out.append(r)
        if g.poly_tokens and all(g.poly_tokens.get(c) in pb for c in codes):
            pl = {}
            for c in codes:
                bb, bs, ba, as_, _ = pb[g.poly_tokens[c]]
                pl[c] = {"venue": "poly", "id": g.poly_tokens[c][-8:], "side": c, "price": ba, "size": as_,
                         "rate": g.poly_fee_rate}
            r = evaluate("p_pair", g, [pl[A], pl[B]], now)
            if r: out.append(r)
            for x, y in ((A, B), (B, A)):
                # cheapest way to own "x wins" on Kalshi: YES x, or NO y
                # (both are the same bet; take the cheaper, then the deeper, so it is counted once)
                ky, kn = kleg(g.ml[x], "yes"), kleg(g.ml[y], "no")
                kl = min((ky, kn), key=lambda l: (l["price"], -l["size"]))
                r = evaluate("cross", g, [kl, pl[y]], now)
                if r:
                    r["key"] = f"{g.key}|cross|kalshi:{x}+poly:{y}"   # stable even if the cheaper Kalshi leg flips
                    out.append(r)
    if not legs_df.empty:
        for key, gg in legs_df.groupby("key"):
            game = next((g for g in games if g.key == key), None)
            if game is None or set(gg.kind) == {"ml"}:
                continue
            for typ, a, b in _relations(gg):
                if typ == "pair" or a not in kq or b not in kq:
                    continue
                legs = [kleg(a, "yes"), kleg(b, "no")] if typ == "nested" else [kleg(a, "no"), kleg(b, "no")]
                r = evaluate(f"k_{typ}", game, legs, now)
                if r: out.append(r)
    return out


# ---------------------------------------------------------------- re-check
CHECK_NET = 0.01      # re-check the Kalshi leg of every profitable cross trade against its order book
CHECK_EVERY_S = 5.0


def recheck_kalshi(o: dict) -> None:
    """The series list endpoint can lag during fast moves. Re-read the Kalshi leg
    from the market's own order book right away and store what it says, so the
    report can count only trades whose Kalshi price was still there."""
    leg = next(l for l in o["legs"] if l["venue"] == "kalshi")
    t0 = time.time()
    try:
        ob = _K.get_json(f"{KALSHI_API}/markets/{leg['id']}/orderbook", {"depth": 1}, tries=1).get("orderbook_fp") or {}
    except Exception:
        o["check"] = {"ok": None}
        return
    other = ob.get("no_dollars") if leg["side"] == "yes" else ob.get("yes_dollars")
    if not other:
        o["check"] = {"ok": False, "price": None, "size": 0, "lag_s": round(time.time() - o["ts"], 2)}
        return
    px, sz = float(other[-1][0]), float(other[-1][1])
    price = round(1 - px, 4)
    poly = next(l for l in o["legs"] if l["venue"] == "poly")
    legs2 = [dict(leg, price=price, size=sz), dict(poly, rate=0.05)]
    net = _profit(legs2, 1, "us")
    o["check"] = {"ok": net > 0, "price": price, "size": sz, "net1_us": round(net, 4),
                  "lag_s": round(t0 - o["ts"], 2)}


# ---------------------------------------------------------------- loop
def watch(out_dir: Path, minutes: float, sports: list[str], pre_min: float = 30, rediscover_min: float = 30,
          log=print, ladders: bool = True) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    opp_f = (out_dir / "opps.jsonl").open("a")
    poll_f = (out_dir / "polls.jsonl").open("a")
    games, series_by_sport = discover(sports, log, ladders)
    (out_dir / f"games_{int(time.time())}.json").write_text(json.dumps([g.__dict__ for g in games], indent=1))
    t_end = time.time() + minutes * 60
    near_last: dict[str, float] = {}
    checked: dict[str, float] = {}
    last_disc = time.time()
    n = 0
    while time.time() < t_end:
        t0 = time.time()
        if t0 - last_disc > rediscover_min * 60:
            try:
                games, series_by_sport = discover(sports, log, ladders, fast=True)
            except Exception as ex:  # keep watching the old list
                log(f"rediscover failed: {ex}")
            last_disc = t0
        live = [g for g in games if g.start_ts is None or g.start_ts - pre_min * 60 <= t0 <= g.start_ts + 5 * 3600]
        if not live:
            time.sleep(min(60, max(1, t_end - time.time())))
            continue
        sp_live = sorted({g.sport for g in live})
        ser = [s for sp in sp_live for s in series_by_sport[sp]]
        try:
            failed: list[str] = []
            kq, legs_df = kalshi_quotes(ser, {g.key for g in live}, failed)
            t1 = time.time()
            toks = [t for g in live for t in g.poly_tokens.values()]
            pb = poly_books(toks) if toks else {}
            t2 = time.time()
        except Exception as ex:
            log(f"poll failed: {ex}")
            time.sleep(2)
            continue
        opps = opportunities(live, kq, legs_df, pb, t2)
        for o in opps:
            if o["kind"] == "cross" and o["net1_us"] >= CHECK_NET and t2 - checked.get(o["key"], 0) >= CHECK_EVERY_S:
                checked[o["key"]] = t2
                recheck_kalshi(o)
            if o["net1_us"] <= 0 and o["net1_intl"] <= 0:
                if t2 - near_last.get(o["key"], 0) < NEAR_LOG_S:
                    continue
                near_last[o["key"]] = t2
            o["poll"] = n
            opp_f.write(json.dumps(o) + "\n")
        n_in = sum(1 for g in live if g.start_ts and g.start_ts <= t2)
        poll_f.write(json.dumps({"poll": n, "ts": round(t2, 2), "kalshi_s": round(t1 - t0, 2),
                                 "poly_s": round(t2 - t1, 2), "games": len(live), "in_play": n_in,
                                 "kalshi_markets": len(kq), "poly_books": len(pb), "kalshi_failed": len(failed),
                                 "hits_us": sum(1 for o in opps if o["net1_us"] > 0)}) + "\n")
        opp_f.flush(); poll_f.flush()
        if n % 20 == 0:
            log(f"{datetime.now():%H:%M:%S} poll {n}: {len(live)} games ({n_in} in play), {len(kq)} Kalshi mkts, "
                f"{len(pb)} Poly books, cycle {t2 - t0:.1f}s, profitable now: {sum(1 for o in opps if o['net1_us'] > 0)}")
        n += 1
    opp_f.close(); poll_f.close()


# ---------------------------------------------------------------- report
def episodes(out_dir: Path, basis: str = "us") -> pd.DataFrame:
    """One row per run of consecutive polls in which a trade stayed profitable at 1 contract."""
    p = out_dir / "opps.jsonl"
    if not p.exists():
        return pd.DataFrame()
    o = pd.read_json(p, lines=True)
    col = f"net1_{basis}"
    o = o[o[col] > 0]
    if o.empty:
        return pd.DataFrame()
    polls = pd.read_json(out_dir / "polls.jsonl", lines=True)
    # polls restart at 0 each run; build a global sequence from timestamps
    polls = polls.sort_values("ts").reset_index(drop=True)
    # a poll whose fetch took long (Kalshi rate-limit backoff) pairs an old Kalshi
    # quote with a fresh Polymarket book: drop it, and treat it as a break in any run
    slow = polls[(polls.kalshi_s + polls.poly_s) > MAX_FETCH_S].ts.round(2)
    polls["seq"] = range(len(polls))
    seq = dict(zip(polls.ts.round(2), polls.seq))
    o["seq"] = o.ts.round(2).map(seq)
    o = o[~o.ts.round(2).isin(set(slow))]
    o = o.dropna(subset=["seq"]).sort_values(["key", "seq"])
    o["new"] = (o.groupby("key").seq.diff() != 1)
    o["ep"] = o.new.cumsum()
    ag = o.groupby("ep").agg(
        key=("key", "first"), sport=("sport", "first"), game=("game", "first"), kind=("kind", "first"),
        phase=("phase", "first"), start=("ts", "min"), end=("ts", "max"), polls=("seq", "count"),
        best_net1=(col, "max"), first_net1=(col, "first"), n_rule=("n_rule", "first"),
        profit_rule=("profit_rule", "first"), profit_book=(f"profit_book_{basis}", "first"),
        n_book=(f"n_book_{basis}", "first"))
    ag["seen_s"] = ag.end - ag.start
    return ag.reset_index(drop=True)


def report(out_dir: Path) -> str:
    polls = pd.read_json(out_dir / "polls.jsonl", lines=True) if (out_dir / "polls.jsonl").exists() else pd.DataFrame()
    if polls.empty:
        return "no polls logged"
    lines = []
    span_h = (polls.ts.max() - polls.ts.min()) / 3600
    cyc = polls.ts.sort_values().diff()
    cyc = cyc[cyc < 60]
    lines.append(f"Watched {len(polls)} polls over {span_h:.1f} h (median cycle {cyc.median():.1f} s), "
                 f"up to {polls.games.max()} games at once, {polls.in_play.max()} in play.")
    for basis, label in (("us", "Polymarket legs at Polymarket US fees (prices from the international book)"),
                         ("intl", "Polymarket legs at international fees (not tradable from the US)")):
        ep = episodes(out_dir, basis)
        lines.append(f"\n## {label}")
        if ep.empty:
            lines.append("No trade was profitable after fees at 1 contract in any poll.")
            continue
        for kind, g in ep.groupby("kind"):
            two = g[g.polls >= 2]
            lines.append(f"- {kind}: {len(g)} episodes ({len(two)} lasted 2+ polls). "
                         f"1-contract profit if every episode caught once: ${g.first_net1.sum():.2f} "
                         f"(2+ polls only: ${two.first_net1.sum():.2f}); "
                         f"at the 2% size: ${g.profit_rule.sum():.2f} (2+ polls: ${two.profit_rule.sum():.2f}); "
                         f"all top-of-book size: ${g.profit_book.sum():.2f}.")
        lines.append(f"- total at the 2% size: ${ep.profit_rule.sum():.2f} all episodes, "
                     f"${ep[ep.polls >= 2].profit_rule.sum():.2f} counting only ones that lasted 2+ polls.")
    o = pd.read_json(out_dir / "opps.jsonl", lines=True)
    if "check" in o:
        ch = o.dropna(subset=["check"])
        ch = ch[ch.check.map(lambda c: isinstance(c, dict) and c.get("ok") is not None)]
        if len(ch):
            ok = ch[ch.check.map(lambda c: c["ok"])]
            lines.append(f"\n## Re-checked against Kalshi's own order book (same second)\n"
                         f"- {len(ch)} profitable cross trades re-checked; the Kalshi price was still there for {len(ok)}. "
                         f"Median re-check delay {ch.check.map(lambda c: c['lag_s']).median():.2f} s.\n"
                         f"- Confirmed profit at 1 contract: ${sum(c['net1_us'] for c in ok.check):.2f} "
                         f"(Polymarket US fees). Everything else was a stale Kalshi list quote.")
    return "\n".join(lines)
