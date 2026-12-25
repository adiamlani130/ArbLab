# Architecture

The system is one asyncio process built from small parts that each do one job. Data flows
one way: market data in, intents out, orders through one gate.

```
 feeds ─▶ MarketData ─▶ PaperVenue.on_book        (paper resting orders fill first)
                │
                └─────▶ Strategy.on_book ─▶ [Execute | Place | Cancel]
                                                 │
                         Execute ─▶ SetExecutor ─┤ Place / Cancel (in order)
                                                 ▼
                                       OrderManager.submit
                                         ├─ pre-trade risk (every order, every mode)
                                         ├─ journal (hash chain)
                                         └─ gateway: PaperVenue | KalshiVenue | PolymarketUSVenue
                                                 │
                     fills (ack, websocket, reconcile) ─▶ OrderManager ─▶ Accounts ─▶ Strategy.on_order
```

## Parts

| Module | Job |
|---|---|
| `core/money.py` | Exact `Decimal` money. Fees round **up** to the cent; sizes round **down**. Floats never touch prices. |
| `core/types.py` | `Instrument(venue, market, yes/no)`, `OrderRequest` (immutable), `OrderState` (OMS-owned), `Fill`. |
| `core/clock.py` | Wall clock live, `SimClock` in tests and replays, so a "wait 3 s for the hedge" runs instantly and deterministically. |
| `marketdata/book.py` | One L2 book per binary market. Stores bids for YES and NO; asks are derived (`YES ask = 1 − NO bid`), the way both venues actually work. `sweep()` walks levels for real fill prices. |
| `marketdata/feeds.py` | Kalshi websocket (`orderbook_delta` with sequence-gap resync) or REST polling (`/markets/orderbooks`, 100 per call); Polymarket US websocket or REST (`/v1/markets/{slug}/book`). `auto` picks websockets when keys exist. |
| `marketdata/tape.py` | Records every book update (gzip JSONL) and replays it on a `SimClock`. |
| `fees.py` | `rate × contracts × p × (1 − p)`, rounded up per fill level. Kalshi's per-series fee type (some series charge makers) is read from the exchange at start-up. |
| `risk/pretrade.py` | The checks below. A pure function of the order and a snapshot of state, so it is easy to test exhaustively. |
| `risk/killswitch.py` | A file (`~/.arbtrade/KILL`). Anyone can turn it on (`arb kill on`, any process, the executor itself); only a person at the keyboard can turn it off. |
| `oms/manager.py` | Order lifecycle, fills, accounts, reconciliation, daily P&L. The only code that calls a gateway's `place`. |
| `oms/portfolio.py` | Per-venue cash and positions. Positions are kept as signed YES contracts, because both venues net YES against NO. |
| `execution/edge.py` | Complete-set math: cost of *q* sets through the real books, fees, edge, best size, the maker's break-even bid. |
| `execution/multileg.py` | The executor: joint risk check, leg ordering, hedge repair, unwind, report. |
| `strategy/` | Pure decision logic. Strategies never call an exchange; they return intents. |
| `engine.py` | Wires everything, routes events, runs timers, account sync, paper settlement, shutdown. |
| `journal.py` | Append-only JSONL where each record carries the hash of the previous one. |

## Order lifecycle

```
PENDING_NEW ──ack──▶ OPEN ──fill──▶ PARTIALLY_FILLED ──fill──▶ FILLED
     │                 │                      │
     │                 └──cancel──▶ CANCELED ◀┘
     ├──risk / venue refusal──▶ REJECTED
     └──no answer in 5 s──▶ UNKNOWN ──reconcile──▶ (the venue's answer)
                                         └─ 5 failures ─▶ kill switch
```

* **A send that times out is never assumed to have failed.** It becomes `UNKNOWN`, and the OMS
  asks the venue: Kalshi by order id or by our `client_order_id`; Polymarket US by
  re-sending the same `Idempotency-Key`, which the exchange guarantees returns the original
  order instead of placing a second one.
* **Fills are booked exactly once**, keyed by the venue's trade id, whichever path reports
  them first (the order's ack, the websocket, or reconciliation).
* **The venue's fill count is authoritative.** Fill details (price, fee) can arrive later
  than the count; the OMS tracks both (`filled` vs `booked`).
* A fill for an order this session doesn't know (say, a trade you made in the app) is
  booked as `fill_external`, so the account stays true.
* In live mode the OMS re-reads balances and positions every 30 seconds and journals any
  drift between its view and the venue's.

## Pre-trade risk

Every order passes these, in paper and live alike. A refusal is journaled with its reasons.

| Check | Rule |
|---|---|
| `kill_switch` | Off, or the order is a closing sell (configurable). |
| `shape` | Venue enabled, price within 1–99¢, positive size, names its strategy, post-only only on resting orders. |
| `allowed_markets` | Live requires an allow-list per venue; the market must match it. |
| `covered_sell` | Never sell what isn't held (to bet against, buy the other outcome). |
| `fresh_book` | Book exists, is younger than `max_book_age_ms`, and isn't crossed. |
| `price_band` | Limit within `max_price_deviation_cents` of the touch (fat-finger guard). |
| `max_risk` | Worst-case loss (cost + taker fee) **plus** what is already at risk in that market (position + resting bids) ≤ 2% of the venue's bankroll. The refusal says the largest size that would pass. |
| `cash` | Enough cash not already promised to resting orders. |
| `daily_loss` | New entries only: today's loss on the venue plus this order's worst case stays under the limit. Hedges and exits are always allowed. |
| `open_risk` | Optional cap on everything at risk on a venue. |
| `rate_limit` | Orders per minute (hedges and exits exempt). |

2% is a ceiling written in code (`HARD_MAX_RISK_PCT`); config can lower it, never raise it.

## Multi-leg execution

`SetExecutor.execute(plan)` buys *q* complete sets or ends flat trying.

1. **Joint check.** Every leg is risk-checked, then legs on the same venue are checked
   *together* against the 2% cap and cash. A set is refused whole, before anything is sent,
   rather than having its second leg refused after the first filled.
2. **Leg order.** Sequentially, the leg with the least depth at its limit goes first: if it
   misses, nothing was bought. Its fill size sets the size of the other legs. (`concurrent`
   sends all legs at once: faster, but every leg can fill.)
3. **Hedge repair.** Any leg short of the most-filled leg is bought up, at most
   `hedge_max_loss_cents` past its original limit, until `hedge_timeout_s`.
4. **Unwind.** Whatever is still unbalanced is sold back with reduce-only IOC orders,
   stepping `unwind_slippage_cents` through the bid on each attempt.
5. **Kill switch.** If anything is still unbalanced, the executor trips the kill switch and
   reports `NAKED`. Every resting order is then cancelled and no new position opens until a
   person looks.

Outcomes: `COMPLETE`, `PARTIAL` (fewer sets than planned, all balanced), `MISSED` (first leg
didn't fill, no position), `UNWOUND` (bought and sold back; costs spread and fees),
`REJECTED` (risk), `NAKED` (see 5).

## Accounting

Positions are signed YES contracts per market (`+3` = 3 YES, `−2` = 2 NO). Buying NO against a
YES position closes it, because the pair pays exactly $1: realized P&L is
`1 − yes price − no price` per contract. Cash follows the netted position, which is how both
venues hold your money. The 2% rule's bankroll is a venue's equity at cost: cash plus the
cost of open positions (plus cash reserved by resting orders on venues that reserve it).

## Strategies

A strategy implements `markets()`, `on_book(book)`, and optionally `on_order`, `on_report`,
`on_timer`, `monitor()`. It returns intents:

* `Execute(plan)`: buy a complete set through the executor (one per key at a time).
* `Place(request)`: send one order (a resting quote, or a single-leg entry or exit).
* `Cancel(order)`.

Intents from one decision are carried out in order (a re-quote cancels the old bid before
placing the new one). Strategies see the world through a read-only `Context`:
`book(key)`, `fees`, `clock`, `held(instrument)`, `affordable(instrument, price)` (whole
contracts the 2% rule and cash allow right now).

| Strategy | Source | Execution |
|---|---|---|
| `CompleteSetTaker` | `"arb"` block, `mode: taker` | IOC all legs via the executor |
| `CompleteSetMaker` | `"arb"` block, `mode: maker` | post-only bid on one leg, executor completes on fill |
| `PairRuleStrategy` | Arbitrage lab export (lock / gap / lag) | `arblab.arb_live.ArbDecider` decides; lock → executor, gap/lag → single orders |
| `GameRuleStrategy` | strategy builder export (`kind: game`) | `arblab.live.Decider` decides; single orders |

## Failure modes

| What goes wrong | What happens |
|---|---|
| A feed stalls | Books age past `max_book_age_ms`; strategies and risk refuse to trade on them; makers pull quotes. |
| A Kalshi websocket sequence gap | The feed requests a fresh snapshot for that subscription. |
| An order send times out | `UNKNOWN` → reconcile with the venue → adopt its answer; 5 failures trip the kill switch. |
| The second leg misses | Hedge within budget, else unwind, else kill switch. |
| The process crashes mid-set | On restart in live mode, account sync adopts the venue's positions and journals them; nothing is assumed. |
| A strategy raises an exception | Logged and journaled; other strategies keep running. An exception inside an execution trips the kill switch. |
| Daily loss limit reached | New entries refused for the rest of the local day; hedges and exits still allowed. |
| Ctrl-C | In-flight executions finish their hedge/unwind (up to 15 s), resting orders are cancelled, then exit. |
