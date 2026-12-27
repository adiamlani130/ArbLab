# ArbLab Trading

**An event-driven trading system for Kalshi and Polymarket US.** It runs the strategies you
build and backtest in ArbLab against live order books, paper trades them by default, and
trades them for real once you add your API keys and open every safety gate yourself.

```
                     ┌──────────────── ArbLab (research) ────────────────┐
                     │  strategy builder · arbitrage lab · 16.8K games   │
                     └───────────────────────┬───────────────────────────┘
                                             │  export  *.arblab.json
                                             ▼
 Kalshi ws/REST ─┐   ┌────────────┐   ┌────────────┐   ┌──────────────┐   ┌───────────────┐
                 ├──▶│ L2 books   │──▶│ strategies │──▶│ multi-leg    │──▶│ order manager │──▶ Kalshi
 Polymarket US ──┘   │ (both      │   │ (pure      │   │ executor     │   │ + pre-trade   │──▶ Polymarket US
     ws/REST         │  venues)   │   │  intents)  │   │ hedge/unwind │   │   risk        │    (or paper)
                     └────────────┘   └────────────┘   └──────────────┘   └───────┬───────┘
                                                                                  ▼
                                          hash-chained journal · accounts · kill switch · dashboard
```

```
$ arb run strategies/kalshi-two-team.arblab.json        # paper, live Kalshi books, Dec 25 2026
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃  ARBTRADE  PAPER   07:50:36  up 00:00:07   KAL poll ● 70    KILL off    books 70  intents 0  errors 0                                              ┃
┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
╭─ OPPORTUNITIES  10 sets · edge after fees, walked through the book ────────────────────╮╭─ ACCOUNTS & RISK ────────────────────────────────────────╮
│                                                                                        ││                                                          │
│  set                         ask sum   edge 1   best   size    age   note              ││            cash   at risk    2% cap   day P&L     limit  │
│  ────────────────────────────────────────────────────────────────────────────────────  ││  ──────────────────────────────────────────────────────  │
│  SAS/NYK both YES             101.0¢    -5.0¢      -      -   0.0s                     ││  KAL    $100.00     $0.00     $2.00     $0.00     unset  │
│  SAS/NYK both NO              101.0¢    -5.0¢      -      -   0.0s                     ││  PMUS   $100.00     $0.00     $2.00     $0.00     unset  │
│  MIA/BOS both YES             101.0¢    -5.0¢      -      -   0.0s                     ││                                                          │
│  MIA/BOS both NO              101.0¢    -5.0¢      -      -   0.0s                     ││ POSITIONS                                                │
│  PHI/LAL both YES             101.0¢    -5.0¢      -      -   0.0s                     ││ flat                                                     │
╰────────────────────────────────────────────────────────────────────────────────────────╯│                                                          │
```

## What it does

* **Arbitrage across both venues.** A *complete set* is a group of contracts that pays exactly
  $1 whatever happens (Kalshi "Knicks win" + Polymarket US "Spurs win"). The system prices
  every set by walking the real order books level by level, subtracts every fee as the
  exchanges charge it (rounded up, per level), and trades only when the locked profit clears
  your threshold.
* **Two execution styles.** *Taker*: buy all legs now with immediate-or-cancel orders.
  *Maker* (cross-exchange market making): rest a post-only bid on one leg at the highest
  price that still locks the edge, re-price it as the other venue moves, and buy the other
  leg the instant it fills.
* **Legging risk handled like a desk would.** Legs go least-liquid first, so a miss costs
  nothing. If a later leg misses, the executor tries to complete it within a hedge budget
  you set, then unwinds what it can't complete, then trips the kill switch if anything is
  still unbalanced. It never leaves a position quietly.
* **ArbLab strategies run exactly as backtested.** Exports from the strategy builder and the
  Arbitrage lab (lock, gap, lag) are decided live by ArbLab's own code, fed from live books
  on the same sampling grid. This program only sizes, risk-checks and executes them.
* **One risk layer for every order, in every mode.** The 2% rule, a daily loss limit,
  fresh-book and fat-finger checks, an allow-list of markets, a rate limit, covered-sell
  checks and a kill switch. Paper trading goes through the same checks as live.
* **Everything is recorded.** A hash-chained journal of every decision, order and fill
  (`arb journal verify` proves nothing was edited), tape recording of order books, and
  replay of any tape through any strategy in seconds.

## Quick start

```bash
cd trading
pip install -e .                 # Python 3.11+
arb init                         # creates ~/.arbtrade with config, secrets and pairs files
arb doctor                       # checks setup and connectivity (no keys needed yet)

arb book kalshi:KXNBAGAME-26DEC25SASNYK-NYK        # look at a live order book
arb pairs discover --league nba nhl                 # match today's games across the two venues
arb pairs verify <pair id>                          # read both venues' rules, confirm at the keyboard

arb scan strategies/cross-venue-taker.arblab.json   # watch live edges; sends nothing
arb run  strategies/cross-venue-taker.arblab.json   # paper trade with a simple live screen (--detail: the full one)
```

Paper trading needs no keys: books come from public endpoints, fills are simulated against
the real books (taker orders walk the book; resting orders fill only when the market trades
through them, the conservative back-of-queue assumption), and the paper ledger persists in
`~/.arbtrade/paper.json`.

## Putting your keys in

1. Put the keys in `~/.arbtrade/secrets.toml` (template made by `arb init`; must be `chmod 600`).
   Kalshi: key id + path to your private key file. Polymarket US: key id + secret.
2. `arb doctor` checks each key with a read-only balance call.
3. With keys present, market data switches to the exchanges' websockets automatically.

The keys never leave your computer, never appear in logs, the journal or the dashboard,
and the code has no deposit, withdrawal or transfer function anywhere (a test enforces it).
See [docs/RUNBOOK.md](docs/RUNBOOK.md) for step-by-step key setup and going live.

## Going live

Live trading starts only when **every** gate is open:

| Gate | Where |
|---|---|
| `mode = "live"` | `~/.arbtrade/config.toml` |
| a daily loss limit for each venue | `[risk.daily_loss_limit_usd]` |
| an allow-list of markets for each venue | `[risk.allowed_markets]` |
| keys for each venue | `~/.arbtrade/secrets.toml` |
| every pair the strategy trades is verified | `arb pairs verify` |
| you start it with `--live` and type `yes` at the keyboard | `arb run … --live` |

If any is missing, `arb run --live` lists what's missing and stops.

## Commands

| | |
|---|---|
| `arb init` / `arb doctor` | set up and check |
| `arb book VENUE:MARKET` | print a live order book |
| `arb pairs discover / list / verify` | build and confirm cross-venue pairs |
| `arb scan FILE…` | live opportunity monitor; never trades |
| `arb run FILE… [--live] [--headless] [--minutes N] [--record TAPE]` | trade (paper unless `--live`) |
| `arb record FILE… --minutes N` | save order books to a tape (only books that changed, 10 levels a side; `--depth 25` keeps more) |
| `arb replay TAPE FILE…` | rerun strategies on a tape with paper fills, instantly |
| `arb status` / `arb positions` | ledger, journal, live venue positions |
| `arb kill on "reason"` / `arb kill off` | stop everything at once / resume (keyboard only) |
| `arb cancel-all` | cancel every resting order on every venue |
| `arb journal tail` / `arb journal verify` | read / prove the audit trail |

## Layout

```
trading/
  src/arbtrade/
    core/        money (exact decimals), domain types, clock, keyboard confirm
    marketdata/  L2 order books, websocket + polling feeds, tape record/replay
    venues/      gateways: paper simulator, Kalshi, Polymarket US (place/cancel only)
    risk/        pre-trade checks, kill switch
    oms/         order manager (lifecycle, fills, reconciliation), accounts
    execution/   complete-set edge math, multi-leg executor
    strategy/    complete-set taker/maker, ArbLab game rules, Arbitrage lab rules, loader
    engine.py    wires it all together;  cli.py  the `arb` command;  ui/  the dashboard
  strategies/    example strategy files
  docs/          ARCHITECTURE, STRATEGY_FILES, RUNBOOK
  tests/         python -m unittest   (from trading/)
```

## Honest limits

* Cross-venue arbitrage on sports is rare and small after fees: ArbLab's own studies found
  the two venues usually agree to within about a cent. This system is built to catch the
  moments they don't, size them correctly and execute them safely; it does not make edges
  appear. Watch it in paper mode before trusting it with money.
* Order placement has been tested against the exchanges' documented formats and SDKs, not
  yet against live accounts. Start live with one contract.
* Polymarket US settles some games differently from Kalshi (postponements, ties). That is
  why pairs must be verified by a person who has read both venues' rules.
