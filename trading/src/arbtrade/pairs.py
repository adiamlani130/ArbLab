"""Cross-venue pairs: which Kalshi market and which Polymarket US market are the same game.

An arb is only an arb if the legs really pay exactly $1 together. Matching two venues'
markets by name is the step most likely to go wrong (a different team order, a doubleheader,
different rules for a postponed game), so a pair is **unverified until a person reads both
venues' rules and confirms it at the keyboard** (``arb pairs verify``). Live trading refuses
sets built from unverified pairs; paper trading allows them so you can watch first.

pairs.toml::

    [[pair]]
    id = "nba-2026-12-25-sas-nyk"
    title = "San Antonio at New York"
    league = "nba"
    kalshi_event = "KXNBAGAME-26DEC25SASNYK"
    kalshi_a = "KXNBAGAME-26DEC25SASNYK-NYK"     # team A's Kalshi market (YES = A wins)
    kalshi_b = "KXNBAGAME-26DEC25SASNYK-SAS"
    team_a = "New York"
    team_b = "San Antonio"
    polymarket_us = "aec-nba-sas-nyk-2026-12-25"
    polymarket_yes = "b"                          # YES on the Polymarket US market = team B wins
    verified = false

From one two-outcome game come four cross-venue complete sets and two on Kalshi alone:

    K A-yes + P B-wins    K B-yes + P A-wins    K A-no + P A-wins    K B-no + P B-wins
    K A-yes + K B-yes     K A-no  + K B-no
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path

from .core.types import Instrument, Outcome, Venue
from .strategy.complete_set import SetSpec

SET_FAMILIES = ("cross", "kalshi")

# Kalshi league id -> the code Polymarket US uses in its slugs ("aec-<code>-<away>-<home>-<date>").
POLY_LEAGUE = {"nba": "nba", "nfl": "nfl", "nhl": "nhl", "mlb": "mlb", "wnba": "wnba",
               "ncaab": "cbb", "ncaaf": "cfb"}
_MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


@dataclass(frozen=True)
class Pair:
    id: str
    kalshi_a: str
    kalshi_b: str
    polymarket_us: str
    polymarket_yes: str                 # "a" or "b": which team YES on Polymarket US backs
    title: str = ""
    league: str = ""
    kalshi_event: str = ""
    team_a: str = "A"
    team_b: str = "B"
    verified: bool = False
    notes: str = ""

    def __post_init__(self):
        if self.polymarket_yes not in ("a", "b"):
            raise ValueError(f"pair {self.id}: polymarket_yes must be 'a' or 'b'")

    def poly(self, team: str) -> Instrument:
        """The Polymarket US instrument that pays if ``team`` ("a" or "b") wins."""
        outcome = Outcome.YES if team == self.polymarket_yes else Outcome.NO
        return Instrument(Venue.POLYMARKET_US, self.polymarket_us, outcome)

    def kalshi(self, team: str, outcome: Outcome) -> Instrument:
        return Instrument(Venue.KALSHI, self.kalshi_a if team == "a" else self.kalshi_b, outcome)

    def sets(self, families: tuple[str, ...] = SET_FAMILIES) -> list[SetSpec]:
        Y, N = Outcome.YES, Outcome.NO
        out: list[tuple[str, tuple[Instrument, ...]]] = []
        if "cross" in families:
            out += [
                (f"{self.team_a} K-yes + {self.team_b} PM", (self.kalshi("a", Y), self.poly("b"))),
                (f"{self.team_b} K-yes + {self.team_a} PM", (self.kalshi("b", Y), self.poly("a"))),
                (f"{self.team_a} K-no + {self.team_a} PM", (self.kalshi("a", N), self.poly("a"))),
                (f"{self.team_b} K-no + {self.team_b} PM", (self.kalshi("b", N), self.poly("b"))),
            ]
        if "kalshi" in families:
            out += [
                ("both K-yes", (self.kalshi("a", Y), self.kalshi("b", Y))),
                ("both K-no", (self.kalshi("a", N), self.kalshi("b", N))),
            ]
        return [SetSpec(f"{self.id} | {name}", legs, verified=self.verified, note=self.notes) for name, legs in out]


# ---------------------------------------------------------------------- file I/O
def load_pairs(path: Path) -> list[Pair]:
    if not path.exists():
        return []
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    fields = Pair.__dataclass_fields__
    return [Pair(**{k: v for k, v in p.items() if k in fields}) for p in raw.get("pair", [])]


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def save_pairs(path: Path, pairs: list[Pair], header: str = "") -> None:
    lines = [header.rstrip(), ""] if header else []
    for p in pairs:
        lines.append("[[pair]]")
        lines += [f"{k} = {_toml_value(v)}" for k, v in asdict(p).items() if v != "" or k == "notes"]
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)


def merge_pairs(existing: list[Pair], found: list[Pair]) -> list[Pair]:
    """Add newly discovered pairs; never touch one already in the file (it may be verified)."""
    have = {p.id for p in existing}
    return existing + [p for p in found if p.id not in have]


def mark_verified(pairs: list[Pair], pair_id: str) -> list[Pair]:
    return [replace(p, verified=True) if p.id == pair_id else p for p in pairs]


# ---------------------------------------------------------------------- discovery (pure, testable)
def kalshi_event_date(event_ticker: str) -> date | None:
    """'KXNBAGAME-26DEC25SASNYK' -> 2026-12-25."""
    m = re.match(r"^[A-Z0-9]+-(\d{2})([A-Z]{3})(\d{2})", event_ticker or "")
    if not m or m.group(2) not in _MONTHS:
        return None
    return date(2000 + int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3)))


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(t) >= 3}


def match_game(league: str, event: dict, poly_markets: list[dict]) -> Pair | None:
    """Find the Polymarket US market for one Kalshi two-team game.

    ``event`` is a Kalshi event with nested ``markets``; ``poly_markets`` are Polymarket US
    market records (slug, title, team...). A slug must carry the same date, the league's code
    and both teams (by code or by name). Returns an *unverified* pair, or None.
    """
    ev = event.get("event_ticker", "")
    day = kalshi_event_date(ev)
    teams = sorted((m for m in event.get("markets", []) if not m["ticker"].endswith("-TIE")),
                   key=lambda m: m["ticker"])
    if day is None or len(teams) != 2:
        return None
    code = POLY_LEAGUE.get(league)
    a, b = teams
    ca, cb = (m["ticker"].rsplit("-", 1)[1].lower() for m in (a, b))
    na, nb = (m.get("yes_sub_title") or "" for m in (a, b))
    best, best_score = None, 0
    for pm in poly_markets:
        slug = pm.get("slug", "")
        parts = slug.split("-")
        when = re.search(r"\d{4}-\d{2}-\d{2}", slug)       # slugs may carry a suffix such as -v2
        if not when or when.group(0) != day.isoformat() or (code and code not in parts[:3]):
            continue
        body = slug[:when.start()].strip("-").split("-")
        sides = [s for s in pm.get("marketSides") or [] if isinstance(s.get("team"), dict)]
        if len(sides) == 2:
            # Team records name each side and which one is long (YES). Codes differ between the
            # venues (Kalshi GSW / Polymarket US gs), so match on codes or on team names.
            def fit(code_, name_, side):
                t = side["team"]
                codes = {str(t.get(k) or "").lower() for k in ("abbreviation", "displayAbbreviation")}
                names = _tokens(" ".join(str(t.get(k) or "") for k in ("name", "alias", "safeName")))
                return 2 * (code_ in codes) + bool(_tokens(name_) & names)
            straight = (fit(ca, na, sides[0]), fit(cb, nb, sides[1]))
            crossed = (fit(ca, na, sides[1]), fit(cb, nb, sides[0]))
            if min(straight) > 0 and (min(crossed) == 0 or sum(straight) >= sum(crossed)):
                order = sides                               # order[0] is team A's side
            elif min(crossed) > 0:
                order = sides[::-1]
            else:
                continue
            if order[0].get("long") == order[1].get("long"):
                continue                                    # can't tell which side is YES: leave it for a person
            score = 10 + max(sum(straight), sum(crossed))
            yes = "a" if order[0].get("long") else "b"
        else:
            text = " ".join([slug, pm.get("title", ""), str((pm.get("team") or {}).get("name", ""))]).lower()
            hit_a = ca in body or bool(_tokens(na) & _tokens(text))
            hit_b = cb in body or bool(_tokens(nb) & _tokens(text))
            if not (hit_a and hit_b):
                continue
            # Polymarket US: "the first team in the slug is always the long/YES side".
            try:
                first = next(t for t in body[2:] if t in (ca, cb))
            except StopIteration:
                continue                                    # names matched but codes don't: leave it for a person
            score = (ca in body) + (cb in body)
            yes = "a" if first == ca else "b"
        if score > best_score:
            best, best_score = (pm, yes), score
    if best is None:
        return None
    pm, yes = best
    return Pair(id=f"{league}-{day.isoformat()}-{ca}-{cb}", title=event.get("title", ""), league=league,
                kalshi_event=ev, kalshi_a=a["ticker"], kalshi_b=b["ticker"], team_a=na or ca.upper(),
                team_b=nb or cb.upper(), polymarket_us=pm["slug"], polymarket_yes=yes, verified=False,
                notes="found automatically: read both venues' rules before verifying")


@dataclass
class Discovery:
    pairs: list[Pair] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
