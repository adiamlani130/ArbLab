# Close-game swings and "buy one side, lock the other" (2026-12-31)

Code: `arblab/swing_tests.py` (`python -m arblab.swing_tests`, about 1 minute). Results: `results/swings/summary_all.json`.
Tests: `tests/test_swing_tests.py` (the strategy can't see quotes after its last fill; on fair prices with no costs
it averages zero).

Data: **18,896 games**.
- Kalshi minute bid/ask for both teams plus the Polymarket US minute book: NBA, NHL, NFL, college football, college
  basketball, 9,984 games, Dec 2025 to Dec 2026.
- Kalshi 2-minute paths: WNBA, MLB, Premier League, Champions League, La Liga, MLS, UFC, ATP, WTA, 8,912 games,
  Aug 2025 to Nov 2026.

## The idea

Buy team A before a close game. Close games swing a lot, so at some point team B should get cheap enough that buying
it locks in a profit whatever happens (A + B + fees under $1). If that never happens, you hold A (or use an exit rule).

Locking with team B is the same trade as selling A back, because a YES on A plus a NO on A always pays $1. So the
strategy is really "buy A, sell it once the bid clears fees plus m cents, otherwise exit".

## Verdict

**It loses in all 312 versions, by 3c to 20c per contract, in both halves of the data and in Oct-Dec 2026.** Not one
version was above zero, so there was nothing to confirm on fresh games.

The reason is simple. Swings are big, but they are exactly as big as fair prices say they should be. With no fees and no
spread, the strategy averages **-0.3c per contract (±0.3c)** on 6,158 toss-up sides: it locks 87% of the time for
+7.3c and loses about 50c in the other 13%, and those cancel out. Real trading adds two fees and a spread, about 4-7c
on a 1-contract Kalshi order at 50c, so the real result is about -5c to -7c.

## Part 1: how prices move during games

Toss-ups (favourite at 55c or less before the start), seen from the favourite's side:

| League | Toss-up games | Median swing (high minus low) | Lead changes (avg) | Loser was ever 70c+ | 80c+ | 90c+ |
|---|---|---|---|---|---|---|
| NBA | 146 | 58c | 4.7 | 27% | 14% | 4% |
| WNBA | 61 | 57c | 4.3 | 34% | 13% | 7% |
| College basketball | 605 | 60c | 4.8 | 34% | 17% | 5% |
| NFL | 32 | 65c | 6.3 | 50% | 28% | 22% |
| College football | 108 | 61c | 5.7 | 31% | 19% | 11% |
| NHL | 371 | 52c | 3.7 | 30% | 17% | 8% |
| MLB | 857 | 57c | 4.7 | 31% | 19% | 7% |
| Premier League | 293 | 56c | 1.6 | 18% | 8% | 3% |
| Champions League | 152 | 59c | 1.9 | 16% | 7% | 3% |
| La Liga | 334 | 60c | 1.7 | 19% | 11% | 5% |
| MLS | 440 | 57c | 2.1 | 18% | 11% | 5% |
| ATP | 260 | 56c | 4.7 | 34% | 17% | 5% |
| WTA | 266 | 57c | 4.9 | 31% | 18% | 8% |
| UFC | 80 | 47c | 1.8 | 26% | 9% | 1% |
| **All** | **4,005** | **57c** | **3.8** | **28%** | **15%** | **6%** |

Fair prices predict that, in a 50/50 two-team game, the eventual loser is at some point priced 70c+ in 43% of games,
80c+ in 25% and 90c+ in 11% (if a team is at 80c, it loses 20% of the time). The real numbers are *lower*, partly
because minute snapshots miss brief peaks. Comebacks are not more common than prices say.

**Shape of the move (the "growth and decay").** Average price change per minute, by tenth of the game:

| League | 1st tenth | 5th | 8th | 9th | 10th | overtime / after |
|---|---|---|---|---|---|---|
| NBA | 0.40c | 1.18c | 2.17c | 2.72c | 3.96c | 5.09c |
| College basketball | 1.16c | 0.65c | 2.39c | 2.93c | 3.89c | 4.54c |
| NFL | 1.22c | 0.89c | 1.67c | 2.15c | 3.62c | 5.13c |
| NHL | 0.35c | 0.97c | 0.36c | 1.19c | 1.59c | 2.59c |
| MLB | 1.22c | 1.36c | 1.36c | 1.59c | 1.87c | 2.31c |
| Premier League | 0.87c | 0.41c | 1.33c | 1.67c | 2.59c | 4.21c |
| ATP | 1.50c | 1.65c | 1.87c | 2.08c | 2.32c | 2.32c |
| UFC | 0.78c | 2.08c | 4.29c | 4.42c | 5.15c | - |

Prices move slowly early, then faster and faster as the end nears, because each score matters more when there is less
time left to answer it. That is the "exponential" look: the price accelerates toward 0 or 100 at the end.

**Do swings fade back?** After a move of 8c or more in one minute (price between 15c and 85c before it), the average
*further* move in the same direction (negative = it fades back), with game-clustered standard errors:

| League | +1 min | +5 min | +20 min | to the final result | moves |
|---|---|---|---|---|---|
| NBA | +0.12 | -0.08 | +0.64 | +0.92 (±0.43) | 7,111 |
| College basketball | -0.03 | +0.07 | -0.06 | -0.20 (±0.21) | 30,874 |
| NFL | +0.07 | +0.06 | -0.92 | -0.00 (±1.02) | 1,812 |
| College football | +0.01 | -0.83 | -1.03 | -0.66 (±0.43) | 8,042 |
| NHL | +0.64 | +1.18 | +1.54 | +1.73 (±0.38) | 6,423 |
| MLB | +0.13 | +0.11 | +0.14 | +0.32 (±0.32) | 12,559 |
| Soccer (4 leagues) | -0.4 to +0.3 | | | -0.7 to -0.2 | 5,368 |
| ATP / WTA | +0.13 / +0.12 | | | +0.29 / -0.27 | 25,087 |
| UFC | +1.53 | +0.14 | +1.58 | +1.83 (±0.89) | 1,788 |

Big swings neither fade nor run on by more than about 1-2c, which is less than one taker fee. NHL (goals) runs on a
little; the Dec 28 NHL test (`MIX-AND-EVOLVE`, pmlab) already found that to be gone after fees.

*An error that was caught:* the first version of this table showed swings fading 1-2c in many sports. That was fake:
when a team reaches 99c the book empties, so those minutes were dropped and only the swings that came back were kept.
The table now treats an empty book at the end as the final result.

## Part 2: do prices reach a level more often than fair prices allow?

If prices are fair, a team at p ever reaches u with probability at most p/u (start at 50c: reaches 55c 91%, 60c 83%,
70c 71%). Minute snapshots and sudden jumps make the true number lower, so seeing *more* than p/u is the evidence this
idea needs.

| Toss-ups (35-65c at the start) | Reached +5c | +10c | +20c |
|---|---|---|---|
| Fair-price limit | 90.7% | 82.9% | 70.9% |
| Observed, all 14 leagues | 82.0% | 75.3% | 65.5% |

No league is above the limit (ratio 0.73 to 0.99 everywhere). Soccer, hockey and UFC are lowest because a goal or a
knockdown jumps the price past a level instead of passing through it.

## Part 3: the strategy, every version

Fixed before running (pre-registration in project files `research/swings/PREREGISTRATION.md`): 216 versions on the
minute data and 96 on the 2-minute data, 312 in total. 1 contract per order (Adi's 2% size), Kalshi fees rounded up per
order (taker 0.07 p(1-p), maker 0.0175 p(1-p)), Polymarket US maker free. Taker trades fill one minute after the signal
and only if the price is still there. Resting orders fill only if the price trades at least 1c *through* them.
Explore = games before Jul 2026, confirm = from Jul 2026.

Toss-ups, buying the **favourite** before the start, Kalshi (minute data):

| Version | Games | Locked | Never locked | Avg in never-locked games | Avg when locked | Net per contract | Explore | Confirm | Oct-Dec |
|---|---|---|---|---|---|---|---|---|---|
| Plain: lock at +3c with market orders, else hold | 1,090 | 73% | 27% | -48c | +8.0c | **-7.2c** | -7.2c | -7.1c | -7.4c |
| Lock target +10c instead | 1,090 | 66% | 34% | -48c | +13.7c | **-7.5c** | -7.9c | -7.1c | -7.2c |
| Resting order for the lock side | 1,090 | 78% | 22% | -52c | +3.0c | **-8.9c** | -9.2c | -8.6c | -8.9c |
| Resting orders for both sides | 43 | 65% | 35% | -53c | +3.0c | **-16.5c** | -14.4c | -20.7c | -20.7c |
| Sell at halftime if not locked | 1,090 | 56% | 44% | -25c | +6.8c | **-7.2c** | -7.1c | -7.3c | -7.5c |
| Stop-loss: sell if 20c down | 1,090 | 56% | 44% | -24c | +7.1c | **-6.7c** | -7.6c | -5.8c | -5.9c |
| Lock half at +3c, the other half at +6c | 1,090 | 73% | 27% | -48c | +8.0c | **-7.1c** | -7.2c | -7.1c | -7.2c |
| Resting both sides + toss-ups + halftime exit | 43 | 49% | 51% | -29c | +3.0c | **-13.1c** | -12.8c | -13.9c | -13.9c |
| Same, lock resting on Polymarket US (no fee) | 43 | 51% | 49% | -30c | +3.0c | **-13.3c** | -13.8c | -12.4c | -12.4c |
| All games, not just toss-ups | 6,940 | 73% | 27% | -37c | +5.9c | **-5.6c** | -5.8c | -5.4c | -5.5c |

Buying the **underdog** instead:

| Version | Games | Locked | Never locked | Avg in never-locked games | Avg when locked | Net per contract | Explore | Confirm | Oct-Dec |
|---|---|---|---|---|---|---|---|---|---|
| Plain: lock at +3c with market orders, else hold | 1,088 | 74% | 26% | -45c | +8.1c | **-5.9c** | -7.6c | -4.3c | -4.1c |
| Lock target +10c instead | 1,088 | 67% | 33% | -45c | +13.9c | **-5.3c** | -6.4c | -4.2c | -3.9c |
| Resting order for the lock side | 1,088 | 78% | 22% | -48c | +3.0c | **-8.3c** | -9.9c | -6.8c | -6.7c |
| Resting orders for both sides | 51 | 80% | 20% | -49c | +3.0c | **-7.2c** | -4.2c | -11.1c | -10.5c |
| Sell at halftime if not locked | 1,088 | 58% | 42% | -22c | +6.9c | **-5.4c** | -7.0c | -3.9c | -3.5c |
| Stop-loss: sell if 20c down | 1,088 | 59% | 41% | -23c | +7.3c | **-5.2c** | -6.0c | -4.5c | -4.2c |
| Lock half at +3c, the other half at +6c | 1,088 | 74% | 26% | -45c | +8.5c | **-5.7c** | -7.3c | -4.1c | -3.8c |
| Resting both sides + toss-ups + halftime exit | 51 | 61% | 39% | -20c | +3.0c | **-5.9c** | -2.6c | -10.2c | -10.8c |
| Same, lock resting on Polymarket US (no fee) | 51 | 67% | 33% | -19c | +3.0c | **-4.2c** | -2.6c | -6.3c | -6.4c |
| All games, not just toss-ups | 6,938 | 64% | 36% | -26c | +7.1c | **-5.0c** | -5.9c | -4.3c | -4.1c |

Other sports (2-minute data, toss-ups, plain version): favourite -7.2c, underdog -7.6c; best of all 96 versions
-5.1c (favourite, all games, lock +10c, stop-loss, split). "Buy the dip" (no pre-game buy; buy whichever team first
drops 5c or 10c below its pre-game price in the first half, then lock): -7.5c to -9.8c in all 16 versions.

Best of all 312 versions: -3.2c (51 games); best with 300+ games: -4.0c. Holm correction is moot: nothing is above zero.
Also run after the 312, and counted here: 16 versions with both legs resting on Polymarket US and 16 fill-rule
sensitivity runs (a touch counts as a fill). All negative.

### What each fix for the never-locked games really does

- **Halftime exit and stop-loss** turn a rare big loss into a common small one. Never-locked games go from about 27%
  losing 48c to about 44% losing 24c. The average doesn't move, because the price you sell at is a fair price too.
- **Resting (maker) orders** save fees but fill at the worst moments. A resting bid before the game fills when the price
  drops through it, usually on news (an injury, a lineup), so the team you just bought is worse than it was. Even with
  no maker fee on Polymarket US, the lock leg resting there lost 4c to 13c per contract, and 16 extra (exploratory, not
  pre-registered) versions with *both* legs resting on Polymarket US at zero fees lost 5c to 12c. Strict fills (the price must trade
  1c through the order) also mean fewer locks; counting a touch as a fill still loses 5c to 8c.
- **Partial locks** average the two targets; same result.
- **Toss-ups only** lock no more often than other games once fees are in, and lose a bit more, because both fees are
  largest at 50c.
- **Injury and lineup news** can't be tested here: there is no timestamped news feed in the data. Resting-order fills
  are a stand-in: they happen mostly on news, and they are the worst trades in the table.

## A simple example (why the 7% eats the 93%)

Buy Team A at 50c. You want to lock 4c, so you wait for A to reach 54c (team B at 46c).

- Fair prices: A reaches 54c in 50/54 = **92.6%** of games. You make 4c each time: 92.6 x 4c = **+370c** per 100 games.
- In the other **7.4%** A never gets there, which means A lost. You lose 50c each time: 7.4 x 50c = **-370c**.
- Total before fees: **0**. That is not luck; it is what "fair price" means.
- Fees on Kalshi for 1 contract at 50c: 2c to buy, 2c to lock (1.75c rounded up), plus about 1c of spread.
  To still make 4c after that you need A to reach about 59c, which happens about 85% of the time, and the misses
  still lose 52c. Result: about **-5c per game**, which is what the data shows.

Selling at halftime instead of holding (no fees): you lose about 22c in 23% of games instead of about 50c in 13%. Same total, about 0.

## What could change the answer

Only something that makes one of the two legs cheaper than fair:
- a real reason a price is wrong (none found here: prices hit levels no more often than fair, swings don't fade);
- a free stake: a sportsbook bonus bet used as the first leg costs nothing if it loses, which is the one positive
  result in this project (Dec 30, `books-and-dfs`, pmlab PR 14: bonus-bet hedges keep 66-78% of the bonus);
- much lower costs: at 10+ contracts per order the Kalshi fee rounding falls from 2c to 1.75c per contract at 50c,
  which is still more than the 0 the strategy makes before costs.

## Limits

- Minute (or 2-minute) snapshots, top of book only, no queue position. Brief touches inside a minute are missed, which
  lowers lock rates a little; the no-fee version shows this costs well under 1c.
- Start times: Kalshi publishes no game start; data A uses the scheduled start, data B Kalshi's schedule (tennis and
  UFC detected from trading, see LEAKAGE.md #1).
- Polymarket US books exist only for data A, and are thin before games, which is why resting-order versions have
  only 43-51 games.

# Round 2: other ways to trade swings (2026-12-31)

Code: `arblab/swing_more.py` (`python -m arblab.swing_more`, about 40 seconds). Results: `results/swings/round2.json`.
Each idea needed a reason someone is on the wrong side. Reasons and rules were written down before running
(project files `research/swings/PREREGISTRATION-2.md`): **97 versions**, Holm across all of them. Same costs as
above: Kalshi taker fee on a 1-contract order, bought at the ask of the minute *after* the signal.

## Verdict

**Nothing survives.** The best version made +1.7c (following a 10-0 NBA run and holding, p 0.21, Holm 1.0). Its
neighbours, 8-0 and 12-0 runs, lose. Every version that clears Holm is a loss.

| Test | Reason it might pay | Versions | Best | Typical |
|---|---|---|---|---|
| T1 Follow a big jump (8c/12c in one minute), hold or sell 10 min later | Slow resting orders get picked off, so moves finish late (NHL ran on +1.7c in round 1) | 16 | -2.1c | -2.4c to -5.4c |
| T2 Buy a team the first time it crosses 80/85/90/95c in-game | Fans and lottery buyers overpay the trailing team (favourite-longshot bias) | 64 | +1.5c (163 games, p 0.38) | -0.5c to -2.5c |
| T3 NBA scoring run of 8/10/12 unanswered points: fade it or follow it | Hot-hand fallacy: bettors over-react to streaks | 12 | +1.7c (p 0.21) | -1.6c to -6.2c |
| T5 Live tennis: set-1 winner by price; first cross of 70c/75c | Thin in-play books (the copy-trading lead) | 5 | -1.1c | -1.6c to -3.0c |

### What each test found

- **The level-hit gap (T0) is just snapshots.** Read the same minute data every 2 or 5 minutes and the gap grows (hit
  rate vs fair limit 0.92 at 1 minute, 0.90 at 2, 0.87 at 5). Real prices would reach the levels about as often as
  fair prices allow if we could see every trade. Following moves (T1) loses 2c to 5c.
- **In-game favourites are priced right (T2).** The first time a team crosses a price, it then wins this much more
  often than the price says (before costs): 80c -0.05 points, 85c -0.15, 90c +0.14, 95c +0.42 (±0.2 to 0.3).
  Buying costs 1.6c to 2.2c (half the spread plus the fee), so even the 95c case loses about 1.2c.
- **NBA runs (T3):** the price already moves the right amount when a run happens. Fading a run loses 3c to 6c.
  Selling 10 minutes later loses 4c to 5c in every version (two fees).
- **Halftime (T4, NBA, 1,261 games):** spread 1.17c at halftime vs 1.27c in play, so no wider. The price moves 0.15c a
  minute at halftime vs 1.8c in play, and drifts +0.02c on average across the break. Nothing to trade.
- **Live tennis on Kalshi (T5):** set-1 winners at <70c -1.1c, 70-85c -2.9c, 85c+ -1.6c; first cross of 70c -2.6c,
  75c -3.0c. The copy-trading wallet's edge looks like that trader's own skill (watching the match), not a soft
  market that anyone could trade.

### Dropped as already tested

Same-game winner vs spread vs total lags (pmlab round 1 Dutch books; ArbLab PR 15 linked tests); stale prices after the
final whistle (pmlab PR 9); hockey sweep after play-by-play (pmlab PR 12). Pulled goalie, star foul trouble and tennis
break points need play-by-play we don't have here (NBA scoring only), so they are not tested.

# Round 3: specific game moments and esports (2026-12-31)

Code: `scripts/pull_espn_pbp.py` (ESPN play-by-play with wallclock times; `data/pbp/`, git-ignored, ~290 MB) and
`arblab/swing_moments.py` (`python -m arblab.swing_moments`). Results: `results/swings/round3.json`.
Reasons and rules fixed before running (project files `research/swings/PREREGISTRATION-3.md`): 26 versions, Holm
across them. Entry at the first Kalshi quote stamped 60+ seconds after the play, at the ask, 1-contract taker fee.
Games matched to Kalshi by start time and team names, keeping only games where both sources agree on the winner:
NHL 1,382, NFL 293, NBA 1,175 (minute books), MLB 1,845 (2-minute paths).

## Verdict

**Nothing pays.** Best: buying the defence when a team first reaches the red zone, held to the end, +1.3c
(256 games, p 0.66; explore half -1.7c, confirm half +4.0c). That is noise. Every version that clears Holm is a loss.

| Moment | Reason it might pay | Best version | Others |
|---|---|---|---|
| NHL last 3:00, trailing by 1 or 2 (goalie-pull window) | Fans overpay the comeback | Buy the trailer when down 2: -1.1c | -1.4c to -3.7c |
| NHL first power play | Market under-reacts to a 2-minute advantage | Buy the penalised team: -0.2c | Buying the power-play team -5.1c |
| NFL first turnover (quarters 1-3) | Over-reaction to dramatic events | Fade it, hold: -0.2c | -3.6c to -5.5c |
| NFL first red-zone trip | People expect a touchdown; ~40% end without one | Buy the defence, hold: +1.3c (p 0.66) | -3.4c to -6.0c |
| MLB 7th inning+, tying run in scoring position | Fans overpay the rally | Buy the trailer: -2.2c | Buy the leader -2.5c |
| NBA star foul trouble (3 fouls in the first half, 4 in the 3rd) | Over-reaction to the star sitting | Buy the opponent, hold: -0.1c | -3.6c to -5.0c |

Every "sell 10 minutes later" version loses 3.4c to 5.9c: two fees and two half-spreads on a price that hasn't moved
wrong. The hold versions sit within about ±2c of zero before luck, which is what fair prices plus one fee look like.

## Related markets in the same game

Not re-tested here, because earlier work settled it: pmlab round 1 checked every winner / spread / total pair minute by
minute during NBA (66) and NFL (26) games and found 8 minutes that cleared both fees, gone by the next minute; the
daily arb scan has checked 47k winner/spread/total relations with 0 real locks; ArbLab PR 15 (linked markets, baskets,
wording, calendars) made 6c in total after fees.
