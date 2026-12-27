# ArbLab

**Test arbitrage and trading strategies across Kalshi and Polymarket on real prices, then run them live in paper mode.**

**Author:** Adi Amlani, University of Florida (Finance & Mathematics)

**[Open the lab](https://adiamlani130.github.io/ArbLab/app/arb.html)** (runs in the browser, nothing to install) · **[Run the original analysis in Colab](https://colab.research.google.com/github/adiamlani130/ArbLab/blob/main/colab/run_in_colab.ipynb)**

ArbLab is a strategy workbench for prediction markets, in the spirit of a charting platform's strategy editor but built for Kalshi and Polymarket. You write a rule, backtest it on real order-book prices with both venues' fees, a fill delay and game-by-game statistics, export it as a file, and hand it to the trading program, which runs the **same code** on live prices.

```
  build & backtest          export                run live (paper by default)
 ┌──────────────────┐   ┌──────────────────┐   ┌────────────────────────────────┐
 │ app/arb.html     │   │                  │   │ trading/ on your own computer  │
 │ app/sports.html  │──▶│ my-rule.arblab   │──▶│ live quotes → arblab.arb_live  │
 │ arblab backtest  │   │       .json      │   │ → risk checks → paper order    │
 └──────────────────┘   └──────────────────┘   └────────────────────────────────┘
```

Your API keys never touch this repository or the website: the trading program reads them from a private folder on your own computer.

## What's inside

| Part | What it does |
|---|---|
| [Arbitrage lab](https://adiamlani130.github.io/ArbLab/app/arb.html) | Kalshi and Polymarket prices for the same games on one clock (NBA, NFL, NHL, college football and basketball). Test **locks** (buy both sides for under $1 across venues or within Kalshi), **gaps** (buy the venue that's cheaper than the other's fair price) and **lead-lag** (follow the venue that moved first). Every result shows how it changes with the fill delay, per-game charts of both books, and how many variants you've tried |
| [Strategy builder](https://adiamlani130.github.io/ArbLab/app/sports.html) | Type a betting idea in plain words ("in the NBA, buy the favorite when it falls to 30 cents") and it is tested on 16,834 Kalshi games in 14 leagues, with a one-line verdict. Turn on "Let Claude read any idea" with your own Anthropic API key (kept in your browser, a few cents an idea) to have ideas like "buy the favorite, then buy the other side if it gets hit first" read the way you say them; without a key a built-in reader handles set phrases. The boxes underneath fine-tune it: price triggers, conditions, early exits, shareable links |
| [Hedging](https://adiamlani130.github.io/ArbLab/app/strategies.html) | Use a Kalshi contract to soften a stock's bad days, bet on Kalshi when the options market disagrees, and see whether Kalshi or a stock moves first. Each tab opens with how it works in three steps |
| [Results](https://adiamlani130.github.io/ArbLab/app/results.html) | Everything tested so far on one page: the daily forward test on new games, plus one-line summaries of the strategy search, the zoo and the case studies |
| `arblab` package | The same engines in Python (`arblab.rules`, `arblab.arb`), parity-tested against the browser bet for bet; the strategy file loader (`arblab.strategy`); live runners that replay the backtest's decisions on streaming quotes (`arblab.live`, `arblab.arb_live`) |
| `arblab scan` / `arblab watch` | Live, read-only scanners: sweep every open Kalshi and Polymarket market for locked arbitrage after fees, or watch tonight's games and log every cross-venue lock that would have cleared fees, re-checked against the order book |
| `trading/` | The trading program: paper trading by default, a hard 2% risk cap per trade, a kill switch and a tamper-evident audit log. See `trading/README.md`, and `trading/docs/STRATEGY_FILES.md` for the `.arblab.json` format |
| Research pages | The machine strategy search, the strategy zoo, the case studies and the forward test in full, reached from Results (details below) |

## Quick start

```bash
git clone https://github.com/adiamlani130/ArbLab && cd ArbLab
pip install -e .

python -m http.server            # then open http://localhost:8000/app/arb.html
arblab backtest my-rule.arblab.json   # re-run a strategy you exported from the site
arblab catalog                   # every arbitrage pattern the scanners check, why it must hold, and its source
arblab scan --passes 1           # sweep every open market once (about 10 minutes, no key needed)
arblab watch --minutes 60        # watch tonight's games for cross-venue locks (paper only)
```

The scanners size trades with the 2% rule: pass your bankroll with `--kalshi-bankroll` and `--poly-bankroll` (or set `ARBLAB_KALSHI_BANKROLL` / `ARBLAB_POLY_BANKROLL`).

## How a backtest is graded

- **Only the past.** A decision at a sample reads that sample and earlier ones. Orders fill `delay` samples later at the prices then. Delay 0 is shown, labelled as the optimistic ceiling. Tests scramble every price after the fill and check that no decision changes.
- **Real costs.** Kalshi fills at the real ask with its taker fee (7% × price × (1 − price), rounded up per order). Polymarket fills at its price plus a half-spread you set, with the US or international fee. Locks with limit orders can leg: if one side fills and the other doesn't, the filled side is sold back at the bid.
- **Game by game.** One trade per game, so the 95% range is a game-level range, and each result is split into halves.
- **Counting tries.** The page counts every variant you run, so you know how high to set the bar.
- **Polymarket's start blackout.** Polymarket clears resting orders at the start of a game, and the prints in the next minutes are stale. In 1-minute NBA data, about 10% of samples in the first 10 minutes sit more than 8¢ from Kalshi's mid, against about 1% at other times. The lab ignores Polymarket for a set number of minutes after the start (10 by default).

## What the arbitrage data says so far

3,494 games on both venues (NBA, NFL, NHL, college football and college basketball, Oct 29 to Dec 24, 2026; 422 of them also on the 1-minute grid), default settings, 6 rule variants × 2 fill delays × 2 grids = 24 tests:

| Rule | Filled on the same snapshot (impossible ceiling) | Filled one sample later |
|---|---|---|
| Lock, 5-minute grid | +7.1¢ per contract, 140 games, all winners | −2.7¢, 138 games, 7% winners |
| Lock, 1-minute grid | +4.4¢, 225 of 422 games, all winners | −3.7¢, 225 games, 1% winners |
| Gap and lead-lag (5 variants per grid) | no 95% range above zero | no 95% range above zero |

Apparent cross-venue locks are common and vanish within a minute: they come from Polymarket's last-trade price lagging a book that has already moved, so nothing is there to buy. The live watcher found the same thing from the other side: on a 3-hour NBA night, 121 apparent locks in Kalshi's market list were re-read from the order book within a tenth of a second, and none were still there. The lab is the place to check whether that changes for other leagues, quieter hours or faster fills.

## Tests

```bash
pip install -e . numpy
python -m unittest discover tests
```

The most important checks look for **leakage**, a strategy using information it couldn't have had yet. They change the future and confirm the past doesn't change:

- **Arbitrage engine:** every price after a trade's fill is scrambled and the result flipped; the signal, fill and legs must not change. The browser engine and the Python engine must give the same trades, fills and profit on the 5- and 1-minute grids.
- **Live runners:** stored games are replayed quote by quote through `arblab.arb_live` and `arblab.live`; the live buys and sells must be the backtest's, at the same sample and price.
- **Sports engine:** 500+ bets on random price paths; every price after the fill is rewritten and the result flipped, and no bet may change. The Python port must match the browser bet for bet on 13 rules across four leagues.
- **Machine search and markets pages:** scrambled futures must not change any decision; a deliberately leaky canary must change.

The trading program has its own offline suite (no keys, no orders): `cd trading && pip install -e . && PYTHONPATH=.. python -m unittest`. CI runs both.

[docs/LEAKAGE.md](docs/LEAKAGE.md) lists every leak found and fixed.

## Repo layout

- `app/` - the website. `arb.html` + `arb.js` + `arbengine.js` (arbitrage lab), `sports.html` + `lab.js` + `paths.js` (strategy builder), `idea.js` (turns a plain-English idea into a builder rule), `strategies.html` (hedging), `results.html` (everything tested), `index.html` (home), research pages, `nav.js` (the one navigation bar), `data/` (price data, loaded on demand)
- `arblab/` - the Python package: `rules.py` and `arb.py` (engines), `strategy.py` (the `.arblab.json` format), `live.py` and `arb_live.py` (live runners), `data.py`, `leagues.py`, `cli.py`, and `scan/` (live scanners: `scan.py`, `live.py`, `report.py`, `catalog.py`, `relations.py`, `fees.py`, `bankroll.py`)
- `trading/` - the trading program (its own README and tests)
- `scripts/` - data pulls: `pull_crossvenue.py` (Kalshi × international Polymarket), `pull_crossvenue_us.py` (Kalshi × Polymarket US, with its real bid and ask; run it on a computer that can reach gateway.polymarket.us), `pull_sports.py`, `pull_stocks.py`, and others
- `analysis/` - research engines and searches (`engine.py`, `discover.py`, `evolve.py`, `zoo.py`, ...)
- `forward/` - the daily forward test
- `tests/`, `docs/`, `data/`, `results/`, `colab/`

## Changing things

| To... | Edit |
|---|---|
| Add an arbitrage strategy | a function in `app/arbengine.js` (`STRATS`) and the same in `arblab/arb.py`, a parameter form in `app/arb.js`, and a case in `tests/test_arb.py` (the parity test makes sure the two engines agree) |
| Add a league to the arbitrage lab | `LEAGUES` in `scripts/pull_crossvenue.py`, then `python scripts/pull_crossvenue.py` (and `US_CODE` in `scripts/pull_crossvenue_us.py`, then `python scripts/pull_crossvenue_us.py`) |
| Add an arbitrage pattern to the live scan | a check in `arblab/scan/scan.py` and an entry in `arblab/scan/catalog.py` with its mechanism and source |
| Add or rename a page in the menu | `PAGES` at the top of `app/nav.js` |
| Add an example strategy to the builder | `window.PRESETS.push(...)` at the bottom of `app/paths.js` |
| Add a condition you can filter on | `cols` in `app/paths.js` and `COLS` in `arblab/rules.py`: `at: -1` is known before the game, `0` at the start, `1` in-game, `9` only afterwards (never usable as a condition) |
| Change colors or fonts | the variables at the top of `app/style.css` |

After any change, run `python -m unittest discover tests`.

# Earlier research: single-venue strategies on Kalshi

Before the arbitrage lab, ArbLab tested well-known sports "trends" against real Kalshi prices. Every strategy assumes **$10 per bet** at the real asking price, with Kalshi's fee subtracted. **Short answer:** no simple rule reliably beats the market after fees. The one pattern that shows up everywhere is the **favorite-longshot bias**: long shots are overpriced, heavy favorites are priced about right.

### Key results

Numbers below use the full data pull (`data/`). The first run in Colab pulled fewer matches because of a bug in reading Kalshi's archive; those original numbers are reproduced exactly from `data/original_run/` and compared side by side in [docs/VERIFICATION.md](docs/VERIFICATION.md).

#### Tennis (ATP, Jan–Sep 2026, best-of-3 matches)

A well-known stat says the ATP player who wins set 1 of a best-of-3 match wins about 88% of the time (1991–2020). On Kalshi in 2026, set-1 winners won **78.9%**, and the market had already priced that in.

| Strategy | Bets | Bets won | Typical odds | Net | Return |
|---|---:|---:|---:|---:|---:|
| Bet every set-1 winner | 2,145 | 78.9% | −488 | −$474 | −2.2% |
| Bet set-1 winner at −400 or shorter | 1,271 | 89.4% | −900 | −$92 | −0.7% |
| Bet set-1 winner at −900 or shorter | 636 | 94.0% | −1567 | −$15 | −0.2% |
| Bet against every set-1 winner | 2,145 | 21.1% | +456 | −$2,642 | −12.3% |
| Bet against set-1 winner at −233 to −900, **Jul–Sep** (where it was found) | 308 | 26.0% | +400 | +$689 | +22.4% |
| Same rule on **Jan–Jul** matches it was never fitted to | 706 | 18.1% | +426 | −$1,311 | −18.6% |
| Bet against set-1 winner at −233 to −400 | 379 | 29.3% | +270 | +$146 | +3.9% |

The "bet against the set-1 winner" edge is the main methods lesson. It made money only in the months where it was found, and lost 18.6% on the earlier months. On the first, smaller pull the narrower −233 to −400 version showed +15.3% on 240 bets. With the complete data it's +3.9% on 379 bets, which is well within luck.

#### NBA (2025–26 season, 1,316 games)

| Strategy | Bets | Bets won | Typical odds | Net | Return |
|---|---:|---:|---:|---:|---:|
| Bet team down 15+ | 975 | 11.5% | +1011 | −$3,791 | −38.9% |
| Bet team down 20+ | 624 | 3.7% | +2400 | −$2,991 | −47.9% |
| Down 20+, took 4+ threes in the last 10 min | 170 | 4.1% | +2400 | −$1,441 | −84.7% |
| Bet leader when trailer is +900 to +3200 | 293 | 98.3% | −1900 | +$100 | +3.4%* |
| Pre-game favorite down 10+ at halftime: bet favorite | 161 | 26.1% | +300 | +$153 | +9.5% |
| Favorite trailing at halftime: bet favorite | 465 | 43.4% | +122 | −$50 | −1.1% |
| Bet every pre-game favorite | 1,307 | 69.0% | −223 | −$554 | −4.2% |
| Playoffs: bet the underdog | 77 | 41.6% | +203 | +$183 | +23.8% |

\* The analysis script prices the leader at its bid. Buying at the real ask, as the ArbLab does, gives **+2.2%**.

The two positive NBA results have small samples: 161 and 77 bets. The ArbLab's "likely range" for each includes zero, so neither is proven.

Full tables (35+ strategies, including back-to-backs, runs and line movement) are in `results/`.

### What survived out of sample

Two searches hunted for betting strategies, and both judged every idea on games it was never fitted to. Neither found one that holds up. That is the headline result: after fees, Kalshi's sports prices are hard to beat with any rule built from prices alone.

**Machine search** (`analysis/evolve.py`). Every game becomes a set of decision points: an hour before the start, just before it, and every 10 minutes during it (5 for UFC), for each side. That gives 471,196 moments in 16,834 games, each carrying only what was known then and the price you'd actually pay. Games are split by date: the first 55% to search, the next 20% to choose ("validation"), and the last 25% held back and used once ("test").

| Method | What it tried | Result on games it never saw |
|---|---|---|
| Genetic algorithm | 113,916 readable rules, evolved over 6 islands × 80 generations | 5,734 were clearly profitable on the search games; 0 still were on validation; 0 confirmed on the test |
| NEAT neural networks | 20,000 evolved networks deciding moment by moment | Best on validation: +2.4% on search games, +1.3% on validation, +0.4% on the test (280 bets) |
| Gradient boosting | A model predicting who wins, betting when it disagrees with the price | Forecast error 0.1717 vs Kalshi's own price 0.1684 (lower is better); its bets returned −6.8% on the test |

**Grid search** (`analysis/discover.py`). A fixed grid of 1,626 rules, each found on the first 60% of a league's games and tested once on the last 40% with a 10% false-discovery rate.

| | Tried | Looked good in the search period | Held up on held-back data |
|---|---:|---:|---:|
| Sports betting rules | 1,626 | 8 (luck alone gives about 37) | 0 |
| Rules that lose in both periods | 1,626 | | 119 |
| Kalshi and a stock moving on the same day | 2,621 | 190 (luck: 7) | 136 |
| Kalshi leading the stock by a day | 2,621 | 15 | 0 |
| The stock leading Kalshi by a day | 2,606 | 13 | 0 |

- **Overfitting is easy to see.** Thousands of rules look profitable on the search games and none carry over. An earlier, smaller NEAT run's best network made +18.3% on the games it evolved on and −16.3% on the test; in the full run the best network broke even (+0.4% on 280 test bets).
- **The market forecasts better than the model.** Trained on the same information a bettor has, a gradient-boosted model was a worse forecaster of who wins than the Kalshi price.
- **Losing is repeatable.** Backing whoever is behind on price an hour into a game lost 12.9% in the search period and 16.1% on 5,936 held-back bets across all 14 leagues. Long shots are overpriced in every sport.
- **Prediction markets and stocks move together, and neither leads.** Same-day links replicate; next-day leads in either direction do not.
- **Two "edges" were leaks, and the tests caught them.** An earlier run showed tennis favorites bought an hour early earning 10–15% (the favorite was taken from the closing line), and a WTA rule that "held up" out of sample (+13.5% on 177 matches). The second came from tennis start times estimated with the whole match's trading volume. With both fixed and the tennis data re-pulled, both vanish. [docs/LEAKAGE.md](docs/LEAKAGE.md) has the full audit.

### Strategy zoo: SharkFin's strategies and prediction-market ideas

`analysis/zoo.py` takes the strategies tested for SharkFin (Dive Zone RSI(2) dips, IBS reversion, momentum, EMA crosses, Donchian and "new high after a fall" breakouts, Bollinger fades, MACD, buying fear) plus strategies built for prediction markets and runs them in four places. Settings are picked on an earlier period and graded once on a later one, with fills after every signal at the real ask or bid and Kalshi fees both ways.

| Where | What was tried | Held up out of sample |
|---|---|---|
| 3,787 settled Kalshi markets outside sports (15 categories), traded as assets | 9 families (the SharkFin set, plus favorite-near-expiry and long-shot fades) | 0. Round-trip spreads and fees eat every swing trade; the best, momentum, made +0.7% on 1,153 later trades |
| Kalshi odds as a stock signal (SPY, QQQ, IWM, TLT) | 18 rules on a recession-odds index and a Fed-cut-odds index | 1, weakly: hold SPY only while recession odds sit at or below their 10-day average (Sharpe 1.22 vs 1.03 for holding, in the market 55% of the time) |
| In-game sports prices, 16,834 games | 8 indicator families, in-game | 0. Every one loses on the test games |
| Dutch books on 189 mutually exclusive events (6,663 event-days) | Buy every NO for less than $(n−1) after fees | 0 locked-in. 54 "cheap YES basket" days exist, but each only pays if some listed outcome happens, so none is risk-free |

**Where the odds are off, and why it didn't survive.** The zoo first reported that Mentions markets ("will the CEO say X on the earnings call?") at 70-80c resolved YES only 49% of the time, and that buying NO returned +98%. Two flaws made it: the sample kept each series' busiest markets (they get busy when the result surprises), and "a day before the scheduled end" really meant "the last quote before the market closed", which nobody knows in advance because Kalshi's expiration fields are often the latest possible date, months after the event. With the event date from the ticker and a random 15,000 Mentions markets (`analysis/mentions.py`), 70-80c markets resolved YES 74% of the time and buying NO lost 15%. Mentions prices are close to right.

**Stats don't beat the live price (`analysis/nfl_trends.py`, `analysis/nba_trends.py`).** Kalshi's in-game prices were joined to play-by-play (nflverse for 416 NFL games; ESPN via sportsdataverse for 1,492 NBA games), using only plays at least a minute old. 4,284 rules on yards, turnovers, EPA, shooting, free throws, rebounds and fouls were picked on one season and graded on the next: fewer passed the search than luck alone would give, and none held up. Given the price, the stats make win forecasts worse (NFL log loss 0.547 vs 0.540; NBA 0.488 vs 0.479). Kalshi's NBA pregame price also tracks the sportsbook spread to within 2.4 points on average.

**Ladder arbitrage: none (`scripts/pull_ladders.py`, `analysis/ladders.py`).** On "above X" ladders, "above 100" can never be worth less than "above 110"; if its ask is below the other's bid, buying YES on one and NO on the other pays at least $1 for less than $1. 687 randomly chosen settled ladders (397 series: CPI, rates, gas, indexes, crypto, weather, ...) were checked hour by hour over their last 5 days, trading on the next hour's quotes. Of 2.1 million two-sided rung-pair hours, 57 were inverted by 1-3c before fees and none survived Kalshi's fee on both legs. The rungs are priced consistently.

**Fear and stocks (descriptive).** After the biggest 10-day rises in Kalshi recession odds, SPY rose 5.7% over the next 3 months (78% of the time) vs 2.3% after the biggest drops. Overlapping windows, so it isn't a backtest.

### Forward testing (`forward/`)

Backtests can be fooled; a test on data that did not exist yet cannot. Every idea is a small file in `forward/hypotheses/`. A GitHub Action (`.github/workflows/forward.yml`) runs daily with no AI: it registers new files at the moment it first sees them (so nothing can be backdated, and an edited file is disqualified), pulls the Kalshi games and markets that settled since yesterday, bets each idea only on decisions made after it was registered, leak-checks every bet by scrambling the future, and writes [`forward/REPORT.md`](forward/REPORT.md). A "breakthrough" needs 100+ events, a profit and a false-discovery-corrected p-value across every idea ever registered. New ideas arrive as pull requests and must come from a known reason markets misprice, not from a pattern found by searching. The live scoreboard is on the site's [Results page](https://adiamlani130.github.io/ArbLab/app/results.html).

### What you can test

#### Sports: strategy builder and case studies

The *strategy builder* uses the all-sports price paths; the *case studies* page holds the three original datasets with real scores.

| | Tennis · ATP | NBA · games | NBA · big deficits | All sports · price paths |
|---|---|---|---|---|
| Data | Set results + prices | ESPN scores + prices | ESPN scores + prices | Prices only, every 1–2 minutes |
| Leagues | ATP | NBA | NBA | 14 leagues |
| When you can bet | Before the match, after set 1 | Before tip-off, end of Q1, halftime, end of Q3 | First time down 10, 15 or 20 | Before the start (5 min, 1 hour, 24 hours), any minute of the game, or on a price trigger |

Price triggers in *All sports* are things like "the first time the favorite falls to 30¢", "the first time either team reaches 90¢", "a team drops 15¢ within 10 minutes" or "a team is 20¢ off its in-game high". You choose the team to watch, the threshold and who to bet on (the team that triggered it, or the other one).

You can then add conditions (league, day of week, start hour, pre-game price, how the line moved in the last hour or day, pre-game volume, minutes into the game, how far the pick is off its high, lead changes so far, and more) and optionally **get out early**: sell at a target, at a stop, or after a set time, instead of holding to the result.

Four tabs read the same bets:

- **Test a bet** - profit, win rate, a likely range, and whether it held in both halves of the sample. For trigger rules, one click reruns the strategy at every nearby threshold, so you can tell a smooth edge from a lucky spike.
- **Find a link** - win rate against the price-implied chance, split by any column.
- **Strongest links** - splits the bet by every condition you could have known in time, ranks the groups, and says how many would look that strong by luck.
- **My strategies** - save strategies in your browser and compare them side by side on the same games.

Every strategy lives in the page's link, so copying the address (or the *Copy link* button) shares exactly what you built.

#### Markets vs stocks

| Tab | Question it answers |
|---|---|
| Who moves first | Does Kalshi's daily change line up with the stock's move on the same day, on later days (Kalshi leads) or on earlier days (the stock leads)? |
| Lag trade | If Kalshi moves X points and the stock hasn't moved yet, does buying (or shorting) the stock at the next open make money after costs? |
| Hourly shocks | After Kalshi's biggest one-hour jumps, what had the stock already done, and what was left by the first price you could trade? |
| Announcements | For Fed, CPI, jobs, GDP and unemployment releases: how big was the surprise against Kalshi's price the evening before, and how did the stock react that day and after? |
| Strongest pairs | Ranks every market-stock pair by how strongly one leads the other, and says how many would pass by luck. |
| Paper trade | Turns the current lag-trade rule into a settings file for `scripts/alpaca_paper.py`, which places the trade in an Alpaca paper account. |

#### Strategies & hedging

| Tab | Idea | What the data said |
|---|---|---|
| Options vs Kalshi | A Kalshi price target is a binary option. Price it from the underlying and its volatility index (VIX, VXN, OVX), and bet against Kalshi when the two disagree. | Kalshi was the better forecaster on all five underlyings, so most gaps were the model's error, not an arbitrage. |
| Merger spread | A target's discount to the offer implies a chance the deal closes. Compare it with Kalshi's takeover market, buy the stock when Kalshi is more confident, hedge with "No". | Paramount / Warner Bros: Kalshi and the stock stayed within a few points of each other. One deal, so a case study only. |
| Second-order basket | When a market moves, trade the stocks *outside* the obvious list that have tracked it most closely so far. | Small samples, negative after costs on the markets tried. |
| Hedge a stock | Size a Kalshi position against a stock each day from past data only, and measure how much of the stock's swings it removes. Ranks every market as a hedge. | Works for close matches (S&P targets remove up to ~58% of SPY's daily variance); policy markets remove little. |
| Stock first, then Kalshi | Stocks lead Kalshi more often than the reverse, so buy the contract after the stock moves. | Loses after the fee and a 1¢ spread each way. |
| Bets before the news | Buy macro-release markets the evening before. | Long shots under 25¢ lost 48%; favorites lost 6%. The favorite-longshot bias again. |

`scripts/options_binary.py` does the real call-spread calculation on a live Alpaca options chain and compares it with a Kalshi market. It is read-only and has not been run against a live account here.

Kalshi probabilities are read at 4:00pm New York time, the stock close, so "trade at the next open" uses a price you could really have got.

### How it was done

1. **Data (`colab/`, `scripts/pull_data.py`).** Kalshi's free public API gave minute-by-minute prices for ATP match markets (`KXATPMATCH`), set-winner markets (`KXATPSETWINNER`) and NBA game markets (`KXNBAGAME`). ESPN's public API gave NBA play-by-play with real-world timestamps.
2. **Timing.** In tennis, the "set 1 winner" market closes when set 1 ends, which gives an exact timestamp. In the NBA, each play's timestamp was matched to the Kalshi price at that minute. Bets are placed at the ask 1–5 minutes after the event, to be realistic about reaction time.
3. **Testing.** Each strategy is reported for the full sample and for each half of the season separately. A pattern that only works in one half is treated as likely luck.
4. **Verification.** Every number from the original Colab + Claude research was re-run from its saved data and matches exactly. The data was then pulled again from scratch and re-run ([docs/VERIFICATION.md](docs/VERIFICATION.md)).

### Reproduce it

```bash
pip install -r requirements.txt
python analysis/tennis_analysis.py
python analysis/nba_build.py
python analysis/nba_analysis.py
```

Add `data/original_run results/original_run` to each command to reproduce the original Colab numbers instead. To pull fresh data (about 45 minutes, no API key needed), run `python scripts/pull_data.py`, then `python app/build_data.py` to rebuild the ArbLab's data.

To open the ArbLab locally, run `python -m http.server --directory app` and go to http://localhost:8000.

To refresh the newer data and rerun every search (no API keys needed), in this order:

```bash
pip install numpy scikit-learn neat-python
python scripts/pull_sports.py     # 14 leagues of in-game price paths from Kalshi (1-2 hours, resumable)
python scripts/pull_stocks.py     # Kalshi probabilities + Yahoo Finance prices (about 15 minutes)
python scripts/pull_targets.py    # price-target markets + volatility indexes for the Strategies page
python analysis/discover.py       # grid search with a held-back test (about 30 seconds)
python analysis/evolve.py         # genetic algorithm, NEAT and gradient boosting (about 15 minutes)
python scripts/pull_universe.py   # 3,787 settled non-sports Kalshi markets for the Strategy zoo (about 30 minutes)
python analysis/zoo.py            # Strategy zoo (about 2 minutes)
python scripts/build_home.py      # homepage data
```

#### Paper trading the lag trade

`scripts/alpaca_paper.py` runs one lag-trade rule on live prices with an [Alpaca](https://alpaca.markets) **paper** account (fake money). Build the rule in the lab's *Paper trade* tab, download `signal.json`, then:

```bash
export ALPACA_KEY=your_paper_key ALPACA_SECRET=your_paper_secret
python scripts/alpaca_paper.py signal.json            # dry run: shows what it would do
python scripts/alpaca_paper.py signal.json --trade    # places the paper order
```

It reads Kalshi's live probability, checks whether it moved enough while the stock hasn't, places the order, and closes the position after the holding period the next time you run it. It only talks to Alpaca's paper endpoint. It has been checked against live Kalshi data but not against an Alpaca account, so start with the dry run.

### Caveats

- Samples are one season (NBA) and about 9 months (tennis). Promising leads need future data to confirm.
- Pre-match and game-start times are estimated from trading-volume spikes, so they can be off by a few minutes. Set lengths in the ArbLab are estimates for the same reason.
- Grand Slam (best-of-5) matches are identified by tournament dates.
- "Before the match" tennis prices in the ArbLab are midpoints plus 1¢, because only midpoints were saved for that moment.
- *All sports · price paths* has prices but no scores. A falling price is the market's read of the score, not the score itself. Tennis and UFC start times are estimated from the burst in trading, so "before the start" prices for those two can be a few minutes off.
- In-game bets fill at the ask one sample (1–2 minutes) after the rule is first seen. Faster traders would get better prices; slower ones worse.
- The stocks page tests hundreds of market-stock pairs, so some look strong by luck. The scanner says how many. Stock trades assume you get the opening price and pay the cost you set; real fills, borrow costs for shorts and taxes are not modelled.
- "Options-implied" odds on the Strategies page come from a volatility index and a no-skew lognormal model, not real option chains (Yahoo's chain endpoint was not reachable). Warner Bros prices come from Alpha Vantage because Yahoo drops delisted stocks; they are in `data/manual/WBD.csv`.
- The merger test's offer and break prices are assumptions you set on the page.
- This is research, not betting or investment advice.

