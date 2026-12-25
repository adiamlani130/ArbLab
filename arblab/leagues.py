"""The leagues ArbLab covers and how each one's Kalshi game-winner market behaves. One table for the data pull,
the browser data, the strategy loader and the live path builder."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    id: str
    series: str          # Kalshi series of the game-winner markets
    label: str
    sport: str
    minutes: int         # typical minutes from start to finish
    step: int            # minutes between samples of the in-game price path
    three: bool          # three outcomes (a draw is possible): team B has its own book
    second_home: bool    # in the event ticker the second team listed is the home team
    rough: bool          # the start is only a rough schedule; it is detected from trading instead


LEAGUES = {lg.id: lg for lg in (
    League("nfl",    "KXNFLGAME",    "NFL",                    "Football",   190, 2, False, True,  False),
    League("ncaaf",  "KXNCAAFGAME",  "College football",       "Football",   205, 2, False, True,  False),
    League("nba",    "KXNBAGAME",    "NBA",                    "Basketball", 150, 2, False, True,  False),
    League("wnba",   "KXWNBAGAME",   "WNBA",                   "Basketball", 125, 2, False, True,  False),
    League("ncaab",  "KXNCAAMBGAME", "College basketball (M)", "Basketball", 125, 2, False, True,  False),
    League("mlb",    "KXMLBGAME",    "MLB",                    "Baseball",   170, 2, False, True,  False),
    League("nhl",    "KXNHLGAME",    "NHL",                    "Hockey",     155, 2, False, True,  False),
    League("epl",    "KXEPLGAME",    "Premier League",         "Soccer",     115, 2, True,  False, False),
    League("ucl",    "KXUCLGAME",    "Champions League",       "Soccer",     115, 2, True,  False, False),
    League("laliga", "KXLALIGAGAME", "La Liga",                "Soccer",     115, 2, True,  False, False),
    League("mls",    "KXMLSGAME",    "MLS",                    "Soccer",     115, 2, True,  False, False),
    League("ufc",    "KXUFCFIGHT",   "UFC",                    "MMA",         20, 1, False, False, True),
    League("atp",    "KXATPMATCH",   "Tennis · ATP",           "Tennis",     110, 2, False, False, True),
    League("wta",    "KXWTAMATCH",   "Tennis · WTA",           "Tennis",     100, 2, False, False, True),
)}


def league_for_series(series: str) -> str | None:
    """'KXNBAGAME' -> 'nba' (None for a series ArbLab doesn't cover)."""
    s = (series or "").upper()
    return next((lg.id for lg in LEAGUES.values() if lg.series == s), None)
