# Strategy files

A strategy file is JSON named `<name>.arblab.json` with `"format": "arblab.strategy/1"`.
ArbLab writes them (Export buttons in the builder and the Arbitrage lab); you can also write
them by hand. `arb scan`, `arb run` and `arb replay` take one or more of them.

There are three shapes. All of them are traded through the same risk checks and executor.

## 1. Arbitrage lab exports (`kind: "arb"` with a `rule`)

Exported by ArbLab's Arbitrage lab. The live decision is made by ArbLab's own
`arblab.arb_live.ArbDecider`, the same code the backtest runs, fed by live quotes from both
venues on the backtest's grid. This program sizes, risk-checks and executes what it decides.

```json
{
  "format": "arblab.strategy/1",
  "kind": "arb",
  "name": "NBA lock, 1c",
  "rule": {
    "strategy": "lock",
    "params": { "legA": "best", "legB": "best", "minEdge": 1 },
    "window": "all",
    "leagues": [{ "id": "nba", "series": "KXNBAGAME" }]
  },
  "execution": { "delay_samples": 1, "grid_seconds": 60, "exec": "market", "contracts": 1,
                 "poly_fee": "us", "poly_half_spread": 1 },
  "backtest": { "games": 0, "trades": 0, "mean_cents": 0 }
}
```

| `rule.strategy` | What it is | How it trades live |
|---|---|---|
| `lock` | Buy team A on one venue and team B on the other (or both on Kalshi) when the pair costs less than $1 minus `minEdge` after fees. `legA`/`legB`: `best` (cheapest all-in of Kalshi YES, Kalshi NO on the other team, or Polymarket), `kalshi_yes`, `kalshi_no`, `poly`. | One complete set through the multi-leg executor. |
| `gap` | Buy on one venue when it is `gap`¢ cheaper than the other, exit on convergence, after a time, or hold. | One IOC buy; later one IOC sell of what is held. |
| `lag` | When the leader venue moves `move`¢ and the follower hasn't, buy the follower. | Same as gap. |

Games come from `~/.arbtrade/pairs.toml` (see below) for the rule's leagues, starting in the
next 18 hours. Size per trade is `execution.contracts`, capped by the 2% rule.

Two deliberate differences from the backtest, both on the safe side:

* The backtest's "legged" lock (it knew one leg had no price, bought the other and sold it
  straight back) is not replayed. Live, the executor finds and handles real misses.
* Polymarket's history has only a price, so the backtest assumes price + half-spread. Live,
  that number is the order's limit and the order walks the real book up to it.

## 2. Hand-written complete sets (`kind: "arb"` with an `arb` block)

For trading specific sets, every verified pair, or as a maker.

```json
{
  "format": "arblab.strategy/1",
  "kind": "arb",
  "name": "Cross-venue lock (maker)",
  "arb": {
    "mode": "maker",
    "sets": [
      { "name": "NYK on Kalshi + SAS on Polymarket",
        "legs": ["kalshi:KXNBAGAME-26DEC25SASNYK-NYK:yes", "polymarket_us:aec-nba-sas-nyk-2026-12-25:yes"],
        "verified": false }
    ],
    "pairs": { "file": "pairs.toml", "families": ["cross", "kalshi"], "leagues": ["nba"] },
    "min_edge_cents": 1,
    "max_contracts": 5,
    "max_slippage_cents": 0,
    "cooldown_s": 5,
    "max_book_age_ms": 1500,
    "execution": {
      "sequencing": "sequential", "first_leg": "auto",
      "hedge_max_loss_cents": 2, "hedge_timeout_s": 3,
      "unwind_slippage_cents": 2, "unwind_attempts": 4
    },
    "maker": { "rest_on": "polymarket_us", "requote_cents": 1, "min_requote_s": 2 }
  }
}
```

| Field | Meaning | Default |
|---|---|---|
| `mode` | `taker` (buy every leg now) or `maker` (rest a post-only bid on one leg, complete on fill) | `taker` |
| `sets` | Explicit sets. Each leg is `venue:market:yes|no`; together the legs must pay exactly $1. `verified: true` only once you've read both venues' rules. | |
| `pairs` | Also trade every set derived from pairs in a pairs file. `families`: `cross` (4 cross-venue sets per game), `kalshi` (both YES, both NO on Kalshi). Optional `leagues`, `ids`. | |
| `min_edge_cents` | Locked profit per set after all fees, at the real book depth | 1 |
| `max_contracts` | Most sets per execution (the 2% rule may allow fewer) | 1 |
| `max_slippage_cents` | How far past the quoted price an entry may fill | 0 |
| `cooldown_s` | Minimum time between executions of one set | 5 |
| `max_book_age_ms` | Never act on a book older than this | 1500 |
| `execution.sequencing` | `sequential` (least-liquid leg first) or `concurrent` | `sequential` |
| `execution.first_leg` | `auto` or a venue name | `auto` |
| `execution.hedge_max_loss_cents` | What you'll pay per set past the plan to complete a missed leg instead of unwinding | 2 |
| `execution.hedge_timeout_s` | How long to try to complete | 3 |
| `execution.unwind_slippage_cents` | Step through the bid per unwind attempt | 2 |
| `maker.rest_on` | Leg to rest on: `auto` (Polymarket US: makers pay no fee), a venue name, or a leg index | `auto` |
| `maker.requote_cents` | Re-price when the break-even bid moves this much | 1 |

Every set from an unverified source blocks live trading for this strategy.

## 3. Strategy builder exports (`kind: "game"`)

A price rule on one Kalshi game (buy the favorite below 30¢, the pre-game favorite, ...).
Decided live by `arblab.live.Decider` on an `arblab.live.GameTape` fed from the live
Kalshi book. Buys and sells are IOC orders at the backtest's price plus 1¢ of slippage,
sized by the 2% rule (and `max_contracts`, default 1). Rules using a condition that live
quotes can't compute are refused (`arblab.rules.LIVE_FEEDABLE_KEYS`). Tennis and UFC
in-game rules are skipped (their start time is only rough).

## Pairs file (`~/.arbtrade/pairs.toml`)

Which Kalshi markets and which Polymarket US market are the same game.

```toml
[[pair]]
id = "nba-2026-12-25-nyk-sas"
title = "San Antonio at New York"
league = "nba"
kalshi_event = "KXNBAGAME-26DEC25SASNYK"
kalshi_a = "KXNBAGAME-26DEC25SASNYK-NYK"
kalshi_b = "KXNBAGAME-26DEC25SASNYK-SAS"
team_a = "New York"
team_b = "San Antonio"
polymarket_us = "aec-nba-sas-nyk-2026-12-25"
polymarket_yes = "b"            # YES on the Polymarket US market backs team B
verified = false
```

`arb pairs discover` fills it (dates, league codes and team codes or names must all match;
Polymarket US lists the YES team first in the slug). `arb pairs verify <id>` prints both
venues' rules and the sets the pair creates, and marks it verified only after you type
`yes`. Check: same game and date, the YES side, and that both venues settle a postponed,
cancelled or tied game the same way.
