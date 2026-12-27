# More hedge and arbitrage tests on Polymarket US (2026-12-27)

Code: `arblab/hedge_tests.py`. Run `python -m arblab.hedge_tests` (add `--contracts 1` for Adi's real order size).
Data: the 2026 Polymarket US minute bid and ask for 9,984 NBA, NHL, NFL and college games (`app/data/xvus1_*.js`),
lined up with Kalshi's minute bid and ask. Every idea holds both teams or sells back, so none is a one-sided bet.

## Verdict

**Nothing works if you trade even one minute late.** 36 variants, every one that waits a minute loses in October to
December 2026, which is the market as it is now. The ones that win only win if you trade at the same instant as the
signal, and the Dec 26 live recording says those chances last 0.07 seconds in the median case.

## First: the Polymarket US clock is one minute off

Polymarket US's price at minute *i* matches Kalshi's price at minute *i + 1* best (average gap 2.9c, against 3.6c at the
same minute, in fast-moving minutes). Its timestamps mark the start of each minute, and Kalshi's mark the end.
Without a fix, Polymarket looks a minute ahead of Kalshi, which fakes gaps:

| Oct-Dec 2026, 4,566 games | Games with a lock (both teams under $1 after fees) | Lock minutes |
|---|---|---|
| Clock as stored | 3,996 | 61,093 |
| Clock fixed (Polymarket moved one minute later) | **140** | **222** |

So the "gaps in about half of all games" from the first look at this data were mostly the clock. **Fixed:** the
Polymarket US data files are rebuilt with its prices one minute later, and `scripts/pull_crossvenue_us.py` does the same
on every rebuild (`POLY_US_CLOCK_S`), so the Arbitrage page and `arblab/arb.py` now read the right clock.

What the fix changes on the Arbitrage page (Lock, Polymarket US, 10 contracts a leg):

| | Old clock | Fixed |
|---|---|---|
| 1-minute grid, games with a lock, all of 2026 | 6,068 of 9,984 | 4,755 |
| 1-minute grid, games with a lock, Oct-Dec | 3,955 of 4,566 | **138** |
| 5-minute grid, games with a lock, Oct-Dec | 3,361 of 4,567 | **37** |
| 5-minute grid, filled instantly / 5 minutes later, all of 2026 | +3.97c / -3.60c | +3.83c / -4.08c |

The first-look numbers per league (NBA +2.66c in 665 games, NHL +7.26c in 885, ...) become NBA +2.37c in 674, NHL
+6.66c in 735, NFL +2.94c in 38, college football +3.00c in 170, college basketball +2.77c in 3,138 when filled at once,
and -0.6c to -5.3c one minute later. Most of the remaining games are from January to April.

## Second: the gaps closed in the autumn

Lock minutes per game, fixed clock: January 14.2, March 11.1, September 4.5, October 0.15, November 0.02, December 0.03.
Average distance between the two sites' prices fell from 2.0c to 0.2c. Someone is now arbitraging these markets all the time.

## What was tested

Cents per contract after both fees, 10 contracts a leg. "Now" = Oct-Dec 2026.

| Idea | Why it might work | Best version, now | Same, 1 minute later, now |
|---|---|---|---|
| **Lock**: buy team A on one site, team B on the other, under $1 total | Two sites, same game | +3.8c, but only 140 games in 3 months | **-2.7c** |
| **Rest a bid on Polymarket US**, hedge on Kalshi when it fills | Makers pay no fee on Polymarket US | -3.5c to -4.8c | -3.9c to -5.1c |
| **Rest a bid on Kalshi**, hedge on Polymarket US when it fills | Kalshi moves first, so Polymarket US should still be stale when your bid fills | -3.9c to -5.3c | -4.9c to -5.4c |
| **Follow Kalshi**: Kalshi jumps 5-10c, Polymarket US hasn't moved, buy there, sell or lock 1-5 minutes later | Kalshi leads (174 of 197 gaps in the recording) | +2.2c to +6.1c (88-246 trades) | **-2.6c to -4.9c** |

Splits: rules were fixed before the run, explored on January-June, confirmed on July-December, Holm-corrected across
all 36. A Kalshi bid hedged at once looked slightly positive in January-April (+0.3c to +1.6c a month) and lost about 5c a trade from July on.

## A simple example (Utah vs Indiana, 26 Dec)

You rest a bid for Utah at 36c on Kalshi, because Indiana costs 58.5c on Polymarket US: 36 + 58.5 + fees leaves about 3c.
A run by Indiana pushes Utah down and your bid fills at 36c. In that same minute Indiana on Polymarket US jumps to
65.5c. Buying it now costs 36 + 65.5 + fees = about 103.6c for a pair that pays 100c: **-3.6c**. Every resting bid
fills for the same reason, because the price just moved against you, and the other site moves at the same moment.
That is adverse selection, and it costs more than the free maker fee saves.

## What is left

Only speed, and the live recording says it is too little. The "follow Kalshi" trades at the same instant made +2c to
+6c on minute data, about 1-3 a day across all leagues. The Dec 26 recording (19 NBA and NHL games, tick by tick) shows
how long those chances really last:

- Kalshi's mid moved 5c or more within 10 seconds 538 times. In 238 of them, Polymarket US still had an ask at least 2c
  under Kalshi's new mid.
- That cheap ask lasted **0.07 seconds** in the median case (90% gone by 0.39 s). Only 6 lasted a second or more; the
  longest was 8.8 s.
- Size there: median 234 contracts, so size is not the limit; time is.

An order sent from a home computer takes roughly a tenth of a second or more to reach Polymarket US, so most of these are
gone before it arrives, and the few that last a second are about 6 a night. That is a race against bots sitting next to
the exchange, not a strategy for a $35 account. One night of data; the script is `~/.arbtrade/lag_after_kalshi_moves.py`
on Adi's Mac.

## Limits

- Minute snapshots, no sizes. A resting bid counts as filled only when the next minute's ask is at or below it (sure,
  but it misses touches inside the minute). A hedge is bought at the next minute's quote.
- Polymarket US taker fee 0.0695 x p x (1-p), rounded up per order; makers free. Kalshi taker 0.07, maker 0.0175.
- At 1 contract (Adi's 2% size) every number is 0.3-1.1c worse because of fee rounding; no verdict changes.
