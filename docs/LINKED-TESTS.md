# Linked-market, basket and calendar tests (2026-12-28)

Code: `arblab/linked_tests.py` (Kalshi minute history), `arblab/calendar_tests.py` (Polymarket "by date" ladders).
Data: `scripts/pull_linked.py` and `scripts/pull_poly_ladders.py` (cached in `data/linked_cache/`, not in git).

Adi asked for four ideas to be tried: logical (combinatorial) arbitrage, multi-outcome "negative risk" baskets,
wording divergence between sites, and calendar spreads on "by date" markets. Every one rests on logic, not on a
pattern found in data, so nothing here was fitted. Each test was written down before its data was read.

## Verdict

**None of the four makes money at Adi's size.** Kalshi's prices break the logic often, by 1 to 13 cents, and some of
those breaks last an hour. But the taker fee is charged on every leg and rounded up to a whole cent per order, and a
basket has 2 to 70 legs, so after fees almost nothing is left: **6 cents in total over two months at 1 contract a
leg**, across 3,222 events and about 1.1 million minutes of quotes. The one place a little money shows up (about $19 at 10 contracts a
leg) is two crash days in December, from 1-cent bids on far-away Bitcoin and Ether buckets whose size we cannot see.
The calendar spread lost money, and the window it bets on was not underpriced.

| Idea | What was tested | Result after fees |
|---|---|---|
| Logical links ("A implies B") | Every nested pair each minute: "above 50,000" inside "above 49,000", a range bucket inside an "above" strike, a touch market vs the end-of-hour price | Crypto: 3 real locks at 1 contract, 1c each. S&P 500, Fed, CPI, gas: 0 |
| Buy every outcome (YES basket) | Cheapest set of YES contracts that covers every possible number | Weather: 0 at 1 contract. Crypto: 3 locks, 1c each |
| Sell every outcome (NO basket; on Polymarket, the neg-risk conversion) | Most valuable set of NO contracts that cannot all lose | 0 at 1 contract on Kalshi. Live Polymarket: best 4c on a year-long market, 1 set deep |
| Wording divergence | Same idea, two rulebooks: when one contract's YES always implies the other's | Only safe when one is a strict superset; then it is the nested-pair test above |
| Calendar spread | NO on "by Jan 15" + YES on "by Jan 31", 7 days before the first deadline | -6.0c a spread (95% range -10.7 to -1.0), 106 pairs in 72 events |
| Basket of resting bids (no maker fee) | Bids on all six weather buckets, strict fills, every unfinished basket counted | -4.8c to -10.3c an event, all 8 variants, 335-342 events |

**Resting orders don't rescue it either** (next section): Kalshi charges makers nothing on these series, but a basket
of resting bids loses 5-10c an event, because the bid on the bucket that is going to win is the one that doesn't fill.

## How the logic test works (with a simple example)

Every contract in a group pays on one number: New York's high temperature, Bitcoin's price at 7 pm, the S&P 500 at
the close. So each contract is a range of that number, and three kinds of lock follow:

* **Nested pair.** "Bitcoin above $49,000" asks 40c. "Bitcoin above $50,000" bids 45c. Buy YES on 49,000 (40c) and NO
  on 50,000 (55c): 95c. If Bitcoin ends above 50,000, the YES pays $1 and the NO pays 0. Between 49,000 and 50,000
  both pay: $2. Below 49,000 the NO pays $1. **You can't get less than $1 back**, so 95c plus fees under $1 is a lock.
* **Cover.** Six temperature buckets with YES asks adding to 96c: buy all six, one must win, $1 back.
* **Disjoint NO basket.** Three buckets whose bids add to $1.04: buy NO on all three for $1.96; at most one can lose,
  so you get at least $2 back.

The cheapest cover and the best NO basket are found by dynamic programming over the ranges (the one-number version
of the integer program in Shi & Zhai 2026, below), every minute.

**What counts as real:** Kalshi's minute candles give each market's best bid and ask at the end of every minute, so
all legs are read at the same instant. A lock is **real** only if the same legs still lock after fees one minute
later, at that minute's prices (a person or a simple script can't do better than that). Each run of minutes counts
once. Fees: 7% x C x P x (1 - P) rounded up to the cent per order, at 1 contract and at 10.

## Results, Kalshi, 2026-10-28 to 2026-12-27

| Group | Events | Minutes with quotes | Locks seen at the minute | Real at 1 contract | Real at 10 contracts, total per contract |
|---|---|---|---|---|---|
| Weather highs, 7 cities | 343 | 481,105 | 21 | 0 | 9 runs, 2.2c |
| Bitcoin (range buckets + "above") | 1,149 | 137,155 | 246 | 1 (1c) | 85 runs, 91.5c |
| Ether (range buckets + "above") | 1,149 | 136,996 | 130 | 3 (1c each) | 63 runs, 97.6c |
| S&P 500 (range + "above") | 225 | 278,986 | 17 | 0 | 6 runs, 3.0c |
| Nasdaq 100 (range buckets only) | 33 | 33,607 | 0 | 0 | 0 |
| Fed decision (Dec 9 meeting) | 1 | 3,999 | 0 | 0 | 0 |
| Fed rate level ladder | 1 | 1,200 | 0 | 0 | 0 |
| CPI ladders (monthly and yearly) | 3 | 9,232 | 0 | 0 | 0 |
| Gas price ladder (daily) | 49 | 41,701 | 0 | 0 | 0 |
| Bitcoin touch ("how high/low this hour") vs the end-of-hour price | 269 | (in Bitcoin) | 36 | 2 (1c each) | 7 runs, 7.5c |

The Nasdaq 100 "above" ladder was left out (its download was too slow next to other programs sharing Kalshi's rate
limit); the S&P 500 has the same structure.

Before fees the picture is very different: in weather, a basket breaks the logic by 1-5c in **339 of the 343 events**,
often for 30-60 minutes and once for over 3 hours. They just never clear the fee,
because a 6-leg basket pays at least 6c in fees at 1 contract.

**The crypto money at 10 contracts is not usable by Adi.** About $15 of the $19 came on December 6 and 7, when
Bitcoin and Ether fell fast and their range markets were left with 1-2c bids on many far-away buckets. The baskets
that collect them have 8 to 70 legs, need $50 to $700 of capital (a NO costs 98-99c), and assume 10 contracts were
resting at each of those bids a minute later, which the candles can't show: the trade prints at those prices were
for 0.01 to 1 contract. Only $8.50 of it came from baskets that fit in $48, and none of it could be placed by hand
(it needs every leg sent within the same minute).

## Baskets built from resting bids (weather)

Code: `arblab/maker_baskets.py` (`python -m arblab.maker_baskets --pull` downloads the trade prints). Makers pay no fee
on Kalshi's weather series, so a full set of six filled bids costs the sum of the bids and pays exactly $1.

**Rule, fixed before any trade print was read:** rest one YES bid on each of the six buckets, either at 10:00 ET on
the day, or at the first minute between 10:00 and 18:00 ET when the six bids cost $0.98 or less (`gap2c`). Bid at the
best bid (`join`) or 1c above it (`improve`). A bucket with no bid gets a 1c bid; one already offered at 1c is bought
as taker. Cancel what hasn't filled at 18:00 ET and hold the rest to settlement (`hold`), or, after each fill, buy the
missing legs as taker if that locks under $1 (`complete`). **Fills are strict:** only a trade print where a seller hit
the bids below our price (or at it, when ours was the only best bid). **Every event counts, finished or not.**

| Start | Bid | Then | Events | Per event | 95% range | All six filled |
|---|---|---|---|---|---|---|
| 10:00 | join | hold | 335 | -10.3c | -12.7 to -7.9 | 41% |
| 10:00 | improve | complete | 335 | -8.0c | -9.9 to -6.2 | 49% |
| gap2c | join | hold | 342 (292 entered) | -7.5c | -10.0 to -5.1 | 34% |
| gap2c | improve | hold | 342 (251 entered) | **-4.8c** (best of 8) | -6.8 to -2.8 | 38% |
| gap2c | improve | complete | 342 (251 entered) | -4.9c | -6.9 to -3.0 | 60% |

All 8 variants lose, in both months (first half Oct 28 - Nov 27, second half Nov 28 - Dec 27, each within about 1c of
the other). In the best variant the 96 full baskets made +2.8c each, as designed; the 155 partial ones lost 12.4c each
on average, and a third of them were missing the winning bucket, which costs most of the stake. That is adverse
selection in its plainest form: sellers show up for the buckets that just became less likely, and the bucket that is
going to win gets bought away from you. Minute data and trade prints settle this; seeing the queue ahead of each bid
(a live order-book recording) could only make the fills worse, not better.

## What the research says, and why this is the expected answer

* **Shi & Zhai (2026), *Combinatorial Arbitrage in Prediction Markets*** (arXiv 2610.23517) replayed full order books
  on Polymarket (June-August 2026) and Kalshi (sports and crypto, 18-30 October 2026) with 1.9 million logical
  relations. Arbitrage survives fees, **but the median window lasts 261 milliseconds on Polymarket and 10
  milliseconds on Kalshi**; with a 20 ms delay a Kalshi arbitrageur keeps 35% of the profit. Relations that are hard
  to find (reading rule text) last longest: 30% of those windows last 10 seconds or more. That matches what we see:
  at one-minute speed, nothing is left.
* **Saguillo et al. (2025)** (arXiv 2508.03474) counted about $40M of arbitrage actually taken on Polymarket in
  2024-25. Only $95,157 of it (0.24%) was combinatorial; the rest was single-market and neg-risk rebalancing, taken by
  bots. The Medium article Adi linked quotes this paper: 13 truly dependent pairs out of 1,576 an LLM flagged, and 5
  made money.

## Neg-risk baskets on Polymarket (international site)

Live order books, 28 December, all 2,942 neg-risk events: buying every YES (sum of asks under $1) and buying NO on
every outcome (the same trade as Polymarket's NO-to-YES conversion, since one NO converts into YES on all the others).

* 12 YES baskets and 10 NO baskets under $1 after fees, all **one set deep**. Best: 3.95c on "how many Fed hikes in
  2027" (open 369 days, about 4% a year, and the event can add outcomes, so it may not cover everything), then 2.1c
  on "World Cup 2030 final location" (also open a year), 1.55c on the Texas 2028 presidential winner (681 days).
* This is the international site, which Adi can't use from the US. Polymarket US needs an API key even to read, and
  it lists sports, not these questions. Kalshi's version (mutually exclusive events) was in the minute test above.

## Wording divergence: when "both pay" is real, and when it is a coin flip

Buy YES on one site's contract A and NO on the other site's B, thinking they are the same question. You get $1 if
they agree, $2 if A pays and B doesn't, and **$0 if B pays and A doesn't**. So the "free lottery ticket" only exists
when A is a strict superset of B (every way B can pay also makes A pay). Otherwise the downside is the whole stake.

* Example of a real superset: Kalshi's "How low will Bitcoin get this hour" (pays if any minute's price is below the
  strike) vs Kalshi's "Bitcoin price at 7 pm" (the last 60 seconds). If the 7 pm price ends below the strike, the
  hour's low was below it too. That pair is in the table (touch vs close). It is only nearly exact: one uses a trimmed
  minute average, the other a simple 60-second average.
* Example of a fake one: Kalshi's Bitcoin markets use CF Benchmarks' index; Polymarket's use Binance's 1-minute close.
  Either can be above the strike while the other is below, so "YES here + NO there" can pay nothing.
* Sports: Kalshi's NFL rule now pays 50c each on a tie, the same as Polymarket, so the old tie difference is gone.
  Quarter winners still differ (a tied quarter pays $0 on Kalshi, 50c on Polymarket), but Polymarket US doesn't list
  them. Postponements differ both ways (Kalshi "fair price" after 48 hours), so they aren't one-sided.

The value of a true superset is only the chance of the gap case (a tie, a minute's wick), usually well under 1c,
and when both sites price that in, there is nothing to collect.

## Calendar spreads (Polymarket international, "by date" ladders)

**Coordinator's example worked out:** "by Jan 15" at 40c, "by Jan 31" at 43c. NO on Jan 15 (60c) + YES on Jan 31
(43c) costs $1.03:

| What happens | NO Jan 15 | YES Jan 31 | Total | Profit |
|---|---|---|---|---|
| Before Jan 15 | 0 | $1 | $1 | -3c |
| Jan 15 to 31 | $1 | $1 | $2 | +97c |
| Never (by Jan 31) | $1 | 0 | $1 | -3c |

It isn't locked: it is a bet that the event lands in the window, at a price of 3c. It only locks when the early
deadline costs more than the late one (40c vs 38c), which the daily scan checks.

**Test (fixed before the data was read):** if planned things slip rather than die (the planning fallacy, Buehler,
Griffin & Ross 1994), the window between two deadlines should be cheap. Every pair of neighbouring deadlines in
settled Polymarket ladders, NO front + YES back bought 7 days before the front deadline (3 and 14 days shown too),
1c half spread per leg plus the market's fee.

| Days before | Pairs | Events | Calendar spread | NO on the front alone | Window priced | Window happened |
|---|---|---|---|---|---|---|
| 7 (main) | 106 | 72 | **-6.0c** (-10.7 to -1.0) | -2.7c (-11.2 to +5.0) | 16.6% | 13.2% |
| 3 | 158 | 92 | -3.2c (-8.4 to +3.0) | -3.2c (-10.8 to +2.9) | 17.7% | 17.1% |
| 14 | 58 | 44 | -1.0c (-8.8 to +7.6) | +2.7c (-8.9 to +14.7) | 17.1% | 19.0% |

The window was priced about right (16.6% vs 13.2% at 7 days), so the spread just pays its costs. Holm-adjusted p for
the main test is 0.12, so the loss itself isn't firm either. Two limits: Polymarket keeps hourly prices for only about
90 days, so only deadlines from October to December could be graded (no separate find and confirm halves), and these
are international-site markets.

## Reproduce

```bash
python scripts/pull_linked.py                 # Kalshi, about an hour (shares Kalshi's rate limit with anything else running)
python -m arblab.linked_tests                 # every family; --fee-rate 0 shows the before-fee picture
python -m arblab.linked_tests --size 1000     # very large orders (fee per contract stops rounding up)
python scripts/pull_poly_ladders.py --rescan  # Polymarket ladders, about 30 minutes
python -m arblab.calendar_tests               # --stress for a 2c half spread
python -m arblab.maker_baskets --pull         # weather trade prints (about 35 minutes), then the resting-bid baskets
```
