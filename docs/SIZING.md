# Position sizing on both sides of a game

`python -m arblab.sizing_tests` (about 2 minutes). Data: the 2026 Kalshi + Polymarket US minute books
(`app/data/xvus1_*.js`, 9,984 games, NBA/NHL/NFL/NCAAF/NCAAB), taker fills with fees rounded up per order.
Explore on Jan-Jun 2026, confirm on Jul-Dec, Oct-Dec shown on its own. 82 variants, Holm-corrected.

## The question

Can you size the two teams of one game differently, for example less on the underdog, so you make a little
whichever team wins?

## The algebra

Buy `a` contracts of team A at all-in cost `x` and `b` of team B at `y` (cents, fees in). Cost `C = a*x + b*y`.
You profit both ways only if `100a > C` and `100b > C`. Multiply the first by `x`, the second by `y`, add:
`100C > (x + y)C`, so **`x + y < 100`**. If the two teams together cost a dollar or more, no split of sizes wins
both ways; sizing only decides *which* result loses. When the pair costs under a dollar, equal contracts (equal
payouts) give the largest sure profit, which is the ordinary lock.

## Results

**Both teams at once, just before the start** (9,684 games):

| | Kalshi only | Cheaper of Kalshi / Poly US |
|---|---|---|
| Median cost of favorite + underdog, 1 contract each, fees in | 105c | 104c |
| Games where *any* sizes 1-20 x 1-20 win both ways | 0 | 31 (Jan-Sep only, none Oct-Dec) |
| ... and the best sizes in those games | | equal in all 31 |

Average result per game, Jul-Dec, Kalshi: equal 10+10 -34.8c (loses every game), 10 fav + 5 dog -29.6c (loses
when the dog wins), 5 fav + 10 dog -23.0c (loses when the favorite wins), "just enough dog to get the stake
back" -35.8c. All about -3.4% of the money staked.

**Buy one team before the start, hedge in the game** (10 contracts, hedge one minute after the trigger; cents per
first-leg contract, Jul-Dec, Kalshi):

| first leg | hold | lock 0c: equal / half / break-even | stop 20c: equal / half / break-even |
|---|---|---|---|
| favorite | -2.40 | -3.29 / -2.86 / -3.25 | -3.24 / -2.83 / -3.79 |
| underdog | -1.08 | -3.19 / -2.15 / -3.21 | -1.61 / -1.36 / -2.31 |

Every hedge loses more than holding, and the bigger the hedge the bigger the loss (half < equal < break-even).
What a hedge buys is a smaller swing: the favorite's spread of results per game falls from 44c to 21c with an equal
hedge. Each hedge contract costs about 1-2c (fee, spread and the one-minute delay). Same pattern Jan-Jun, Oct-Dec
and on the cheaper venue.

**One side, about $1 at a time** (net cents per $1 staked, Kalshi): favorite -5.1 (Jan-Jun) / -4.2 (Jul-Dec);
underdog -6.1 / -10.7. Contracts priced 1-20c: -18.9 / -29.7 per $1, confirmed out of sample. Two mechanisms:
the fee is 7% x (1 - p) of the money staked (5.6% at 20c, 1.4% at 80c), and the favorite-longshot bias
(Burgi, Deng and Whelan 2025, "Makers and Takers: The Economics of the Kalshi Prediction Market", 300,000+
contracts). Putting less on the underdog loses less; it still loses.

**Fee rounding** (Kalshi taker fee per contract, cents):

| price | exact | 1 | 2 | 3 | 4 | 5 | 10 | 20 |
|---|---|---|---|---|---|---|---|---|
| 20c / 80c | 1.12 | 2.00 | 1.50 | 1.33 | 1.25 | 1.20 | 1.20 | 1.15 |
| 50c | 1.75 | 2.00 | 2.00 | 2.00 | 1.75 | 1.80 | 1.80 | 1.75 |
| 10c / 90c | 0.63 | 1.00 | 1.00 | 0.67 | 0.75 | 0.80 | 0.70 | 0.65 |

One-contract orders pay up to 0.9c extra. Put contracts in one order rather than several small ones.

## Verdict

No sizing rule makes money here: 82 variants, none positive on Jul-Dec. Sizing changes how much you can lose in
one game, not whether the trade makes money on average. A sure profit needs the two sides to cost under $1 after
fees, and then equal sizes are best.
