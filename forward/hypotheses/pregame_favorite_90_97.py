"""The favorite-long-shot bias, at the heavy end: long shots are overpriced in every sport in the backtests (backing
the team behind lost 16% on held-back games), so a heavy favorite five minutes before the start may be a little
underpriced. Kalshi's fee is smallest near 90-97c. The 70-90c version is already failing, so this checks whether the
bias only pays at the extreme, as the literature (Snowberg & Wolfers 2010) finds for racetrack betting."""
TITLE = "Before the start, buy the favorite priced 90-97c"
DOMAIN = "games"
LEAGUES = "all"

def decide(g):
    q = g.get("pre")
    if not q: return []
    s = 0 if sum(q[0]) >= sum(q[1]) else 1
    return [dict(i="pre", side=s)] if 90 <= q[s][1] <= 97 else []
