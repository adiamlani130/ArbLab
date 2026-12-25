"""Which pairs of a game's Kalshi markets are logically linked.

For one game, given its winner ("ml"), spread and total markets, yields
(type, ticker_a, ticker_b):
  pair       the two winner markets (exactly one pays)
  nested     a pays whenever b pays (e.g. "PHI wins" contains "PHI wins by 5+";
             "over 210" contains "over 220"), so P(a) >= P(b)
  exclusive  a and b can't both pay ("PHI by 5+" and "BOS wins"), so P(a) + P(b) <= 1
A price that breaks one of these is a contradiction; it's an arbitrage only if it
survives both legs' fees.
"""
from __future__ import annotations

from itertools import combinations


def game_relations(g):
    """g: a pandas DataFrame of one game's markets with columns kind, team, floor_strike, ticker."""
    ml = g[g.kind == "ml"].set_index("team")["ticker"].to_dict()
    sp = g[g.kind == "spread"][["team", "floor_strike", "ticker"]].values.tolist()
    to = sorted(g[g.kind == "total"][["floor_strike", "ticker"]].values.tolist())
    teams = list(ml)
    if len(teams) == 2:
        yield ("pair", ml[teams[0]], ml[teams[1]])
    for team, _k, tk in sp:
        if team in ml:
            yield ("nested", ml[team], tk)
        for other in teams:
            if other != team:
                yield ("exclusive", tk, ml[other])
    for (t1, k1, a), (t2, k2, b) in combinations(sp, 2):
        if t1 == t2:
            yield ("nested", a, b) if k1 < k2 else ("nested", b, a)
        else:
            yield ("exclusive", a, b)
    for (k1, a), (k2, b) in combinations(to, 2):
        if k1 != k2:
            yield ("nested", a, b) if k1 < k2 else ("nested", b, a)
