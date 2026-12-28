# Does Kalshi lag the sportsbooks?

Code: `arblab/sharp_tests.py` (the test) and `scripts/pull_espn_odds.py` (the book lines). Full output:
`results/sharp_books.txt`.

```bash
python scripts/pull_espn_odds.py --since 2025-12-30 --until 2026-12-27   # book lines -> data/espn_odds/<league>.csv
python -m arblab.sharp_tests                                             # the whole report (about 2 minutes)
```

## The idea

Sportsbooks are moved by bettors with an edge, so the closing line is the best public forecast of a game. If Kalshi
(or Polymarket US) is slower to react to injury news or sharp money, buying the side it has too cheap should win more
than it costs. The edge would come from the books' information, not from a pattern in Kalshi's prices.

## Data

* **Book line:** ESPN's game page shows its lead book's opening and closing moneyline: DraftKings for every 2026 game.
  The margin is taken out by dividing each side's implied chance by their sum. DraftKings is a big, liquid book but
  not the sharpest one (Pinnacle is); see "What this does not cover".
* **Prediction markets:** the Arb lab's minute data (`app/data/xvus1_*.js`): Kalshi bid and ask, and Polymarket US
  bid and ask, from an hour before the scheduled start. The Polymarket US clock fix (PR 14) is already in that data.
* **Matched:** 8,933 of 9,984 games from 2026-01-01 to 2026-12-26: NBA 1,246, NHL 1,323, NFL 292, college football
  847, college basketball 5,225. Games are matched on start time within 4 hours and both team names, and checked by
  the winner (6 college football games disagreed and were dropped). Half of the college football games have no
  ESPN line.

## No look-ahead

ESPN's "close" is the line at the start and has no timestamp. At one minute before the scheduled start it is at
most a few minutes ahead of what a bettor could see, so **T-1 is the only moment treated as a real strategy**. T-5
and T-15 use the same close, so they peek ahead and are an upper bound: if peeking can't beat the fees, nothing
real-time can. Find on Oct to Dec 2026 (the market as it trades now), confirm on Jan to Sep 2026.

## Results

**1. At game time, Kalshi already knows what the book knows.** Brier score (lower is better) at T-1:

| period | games | Kalshi | DraftKings close | Polymarket US | average gap |
|---|---|---|---|---|---|
| Oct-Dec 2026 | 3,840 | 0.1883 | 0.1882 | 0.1883 | 1.1c |
| Jan-Sep 2026 | 5,031 | 0.1983 | 0.1984 | 0.1982 | 1.1c |

The difference is zero within ±0.0005 in both halves and in every league. A logistic fit of the result on both
forecasts puts the weight on Kalshi (0.83 ± 0.38) and nearly none on the book (0.19 ± 0.41) in Oct-Dec; Jan-Sep
splits it about evenly. If the books knew something Kalshi didn't, their weight would be clearly above zero.

**2. Buying Kalshi or Polymarket US when it is cheaper than the book's fair price loses or breaks even after fees.**
30 variants per half (2 venues x T-1/T-5/T-15 x buffers 0, 1, 2, 3, 5c), taker at the ask, 10 contracts, held to the
result. None is significant after Holm (every adjusted p = 1.00). At T-1 with no buffer: Kalshi -1.4c per contract
on 863 bets (Oct-Dec) and -1.6c on 1,178 (Jan-Sep); Polymarket US -0.7c and -1.4c.

The 5c+ buffer rows look good (+16c to +22c) on 8-14 bets per half. They are mostly small-conference college games
where a 15-65c "gap" is an empty or one-sided Kalshi book or a bad ESPN line (for example Youngstown St. v
Illinois St.: book 14% vs Kalshi 83%), not a lag anyone can trade in size.

**3. When the book moves, Kalshi has mostly followed an hour before the start.** In games where DraftKings' line
moved 5+ points from open to close (735 in Oct-Dec, 763 in Jan-Sep), Kalshi's mid an hour before the start was
0.4c (Oct-Dec) and 1.0c (Jan-Sep) short of the book's close in the direction of the move, and 0.0-0.1c short at
T-1. So a little catching up happens in the last hour, but under 1c now, which is less than a taker fee
(about 1.7c a contract near 50c).

## How much size

The minute data has no order sizes, so this test can't say how many contracts sat at each ask. The Dec 26 tick
recording (PR 14) showed a median of about 230 contracts at the best Polymarket US price when a gap opened. Since no rule made money,
size doesn't change the answer: a bigger order pays a smaller rounded fee per contract (about 0.1c less), which is
smaller than the losses above.

## What this does not cover

* **Pinnacle or a book consensus.** DraftKings is not the sharpest book. If Kalshi matches DraftKings at the close,
  a gap against Pinnacle would have to be one DraftKings also missed.
* **Hours before the game.** Our minute data starts an hour before the start. Lines move most on injury news, often
  hours earlier, and nothing free has timestamps for those moves: ESPN's odds history endpoint returns no
  movements for 2026 games (checked on Dec 28). The paid route is The Odds API historical snapshots, about $30 a
  month for 20,000 credits, where one snapshot of every game in a league costs 10 credits per market and region.
* **Props, spreads and totals.** Only game winners are tested.
