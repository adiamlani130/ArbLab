"""Catalog of arbitrage strategies the daily scan walks through.

Every entry needs a *reason it must hold* (a logical identity between contracts,
or the law of one price across venues) and a source. Nothing here is a mined
pattern. `scanned=True` means `arblab scan` checks it live; the others are
documented so the daily review keeps them in view and says why they are not
scanned yet.
"""
from __future__ import annotations

STRATEGIES = [
    # ------------------------------------------------------------ scanned
    {
        "id": "k_excl_no", "venue": "Kalshi", "scanned": True,
        "name": "Exclusive-event NO basket",
        "mechanism": "In an event whose outcomes are mutually exclusive (at most one YES), buying NO on all N "
                     "markets pays at least N-1 dollars. If the NO asks sum to less than N-1 minus fees, the "
                     "profit is locked.",
        "source": "Saguillo, Ghafouri, Kiffer & Suarez-Tangil (2025), 'Unravelling the Probabilistic Forest: "
                  "Arbitrage in Prediction Markets', AFT 2025 / arXiv 2508.03474 ('market rebalancing arbitrage').",
    },
    {
        "id": "k_excl_yes", "venue": "Kalshi", "scanned": True,
        "name": "Exhaustive-event YES basket",
        "mechanism": "If exactly one outcome must happen (game winner, a full set of temperature buckets), "
                     "buying YES on every outcome pays exactly $1. YES asks summing below $1 minus fees is "
                     "locked profit. Only counted as locked when the set is provably exhaustive.",
        "source": "Saguillo et al. (2025), market rebalancing; classic Dutch book (de Finetti 1937).",
    },
    {
        "id": "k_ladder", "venue": "Kalshi", "scanned": True,
        "name": "Threshold ladder monotonicity",
        "mechanism": "'Above x' contracts must get cheaper as x rises: P(>x1) >= P(>x2) for x1 < x2. If "
                     "ask(YES >x1) + ask(NO >x2) < $1, buying both pays at least $1 in every state. Covers "
                     "spreads, totals, weather highs, crypto and index ladders.",
        "source": "No-arbitrage bounds on digital options (Breeden & Litzenberger 1978: implied density must "
                  "be non-negative); Saguillo et al. (2025) combinatorial arbitrage.",
    },
    {
        "id": "k_game_lines", "venue": "Kalshi", "scanned": True,
        "name": "Winner vs spread vs total (linked game lines)",
        "mechanism": "'Team wins by more than k' implies 'team wins'; a team's spread excludes the other team "
                     "winning. Prices that break these orderings lock a profit with two legs.",
        "source": "Saguillo et al. (2025); Cheng, Yang & Zou (2026), 'Arbitrage Analysis in Polymarket NBA "
                  "Markets', arXiv 2605.00864 (290 combinatorial episodes in 173 games, median 101 bp, "
                  "mostly in the final minutes, average fillable size 14.8 shares).",
    },
    {
        "id": "pm_negrisk_yes", "venue": "Polymarket (intl, research proxy)", "scanned": True,
        "name": "Neg-risk event YES basket",
        "mechanism": "Polymarket 'neg-risk' events are one-winner sets. YES asks summing below $1 minus "
                     "fees is locked (if no new outcomes can be added).",
        "source": "Saguillo et al. (2025): most of the ~$40M realised arbitrage was in multi-condition markets.",
    },
    {
        "id": "pm_negrisk_no", "venue": "Polymarket (intl, research proxy)", "scanned": True,
        "name": "Neg-risk event NO basket",
        "mechanism": "Same as the Kalshi NO basket: N NOs pay at least N-1.",
        "source": "Saguillo et al. (2025).",
    },
    {
        "id": "pm_date_ladder", "venue": "Polymarket (intl, research proxy)", "scanned": True,
        "name": "'By date' nesting",
        "mechanism": "'X happens by March' implies 'X happens by June', so P(by Mar) <= P(by Jun). If "
                     "ask(YES by Jun) + ask(NO by Mar) < $1, both legs together pay at least $1.",
        "source": "Saguillo et al. (2025) combinatorial arbitrage (dependent conditions across markets).",
    },
    {
        "id": "x_venue_game", "venue": "Kalshi + Polymarket", "scanned": True,
        "name": "Cross-venue game winner",
        "mechanism": "The same game trades on two venues with separate order books. Buying team A on one "
                     "and team B on the other pays $1 if the rules settle the same way. Law of one price.",
        "source": "Law of one price and limits to arbitrage (Shleifer & Vishny 1997; Lamont & Thaler 2003). "
                  "Polymarket international is the public proxy; US traders use Polymarket US, which needs a key "
                  "to read.",
    },
    # ------------------------------------------------------------ documented, not scanned
    {
        "id": "settle_lag", "venue": "Kalshi / Polymarket", "scanned": False,
        "name": "Settlement lag after the final whistle",
        "mechanism": "Once a game is final (ESPN status), the winner's contract is worth $1 but can trade at "
                     "97-99c until settlement. Not locked (scoring changes, rule edge cases), but close.",
        "source": "Resolution-lag trading is widely documented on Polymarket (Saguillo et al. 2025 sec. 7.4 "
                  "describe late-stage buyers).",
        "why_not": "Needs a live loop during games; a once-a-day snapshot will not see it. Candidate for the "
                   "trade bridge, not this scan.",
    },
    {
        "id": "book_vs_pm", "venue": "Sportsbooks vs Kalshi", "scanned": False,
        "name": "Sharp sportsbook consensus vs prediction-market price",
        "mechanism": "De-vigged sharp book prices are the best public forecast (Levitt 2004; Pinnacle closing "
                     "line studies). A Kalshi ask below that, after fees, is value but not a locked arb.",
        "source": "Levitt (2004) 'Why are gambling markets organised so differently from financial markets?'",
        "why_not": "No free odds feed in this environment. Covered by playbook strategy S1 via the "
                   "PredictionMarketPicks best_price tool.",
    },
    {
        "id": "maker_leg", "venue": "Kalshi", "scanned": False,
        "name": "Rest one leg as a maker, take the other when filled",
        "mechanism": "Turns a near-arb (gross 0-2c) into a real one by saving the taker fee on one leg.",
        "source": "Standard market-making practice; Kalshi charges makers 0 on most non-sports series.",
        "why_not": "Has leg risk (the other side moves while you wait). The scan reports near-misses so this "
                   "can be judged; the 90c+ favorite paper trade shows queue position is the binding limit.",
    },
    {
        "id": "combo_vs_legs", "venue": "Kalshi combos", "scanned": False,
        "name": "Parlay/combo price vs its legs",
        "mechanism": "A combo of independent legs should cost about the product of the leg prices. Not "
                     "locked when legs are correlated (same game).",
        "source": "Correlated-parlay pricing literature; Kalshi charges combo makers 50% of taker fee.",
        "why_not": "Not a locked arb; correlation has to be modelled. Revisit if combos get liquid.",
    },
]


def scanned() -> list[dict]:
    return [s for s in STRATEGIES if s["scanned"]]


def by_id(sid: str) -> dict:
    return next(s for s in STRATEGIES if s["id"] == sid)
