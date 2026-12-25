"""Run an Arbitrage lab strategy live, one game at a time, with the backtest's own code.

The trading program pushes every quote it sees into a PairTape and calls ArbDecider.update(now). The tape lays the
quotes on the same grid the backtest uses (one sample every `step` seconds from an hour before the start, each
sample = the last quote at or before its time), and the decider runs arblab.arb's strategy function on the samples
that have closed so far. So a live decision is exactly the decision the backtest would have made on those prices:
tests/test_arb_live.py replays stored games quote by quote and checks the actions match the backtest's trades.

    tape = PairTape(start=..., step=60, codes=("LAL", "BOS"), kalshi=("KXNBAGAME-...-LAL", "KXNBAGAME-...-BOS"),
                    poly_slug="nba-bos-lal-2026-12-25")
    bot = ArbDecider(Strategy.load("lock.arblab.json"), tape)
    tape.push_quote(ts, "kalshi", 0, bid_cents, ask_cents)     # team A's Kalshi market
    tape.push_quote(ts, "poly", 0, bid_cents, ask_cents)       # Polymarket, team A's outcome
    for action in bot.update(time.time()): ...                 # size it, check risk, send it (paper by default)

Polymarket: the backtest only has a price (last trade or midpoint), so the tape stores the midpoint of the live bid
and ask, and the engine adds its half-spread, just like the backtest. The trading program should still walk the real
book; the action's price is the limit the backtest assumed.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from . import arb
from .strategy import Strategy, StrategyError

NAN = float("nan")
BEFORE_S = 3600          # the grid starts an hour before the scheduled start, like the stored data
STALE_SAMPLES = 3        # a quote older than this many samples counts as missing (a dead feed must not trade)


class PairTape:
    """Live quotes for one game on both venues, turned into the backtest's game shape."""

    def __init__(self, start: float, step: int, codes=("A", "B"), kalshi=("", ""), poly_slug: str = "",
                 names=None, poly_fee_rate: float = 0.0, event: str = ""):
        if step not in (60, 300):
            raise ValueError("step must be 60 or 300 seconds, the two grids the backtest has")
        self.start, self.step, self.t0 = float(start), int(step), float(start) - BEFORE_S
        self.codes, self.kalshi, self.poly_slug = tuple(codes), tuple(kalshi), poly_slug
        self.names, self.poly_fee_rate, self.event = tuple(names or codes), poly_fee_rate, event
        # per stream: sorted times and (bid, ask) in cents
        self._t = {("kalshi", 0): [], ("kalshi", 1): [], ("poly", 0): []}
        self._q = {k: [] for k in self._t}

    def push_quote(self, ts: float, venue: str, side: int, bid: float, ask: float) -> None:
        """One top-of-book quote in cents. venue "kalshi" (side 0 or 1: that team's own market) or "poly"
        (side 0 = team A's outcome; side 1 = team B's, converted to team A's scale)."""
        if venue == "poly" and side == 1:
            bid, ask, side = 100 - ask, 100 - bid, 0
        key = (venue, side)
        if key not in self._t:
            raise ValueError(f"unknown stream {key}")
        t, q = self._t[key], self._q[key]
        k = bisect.bisect_right(t, ts)
        t.insert(k, float(ts)); q.insert(k, (_c(bid), _c(ask)))

    def samples_closed(self, now: float) -> int:
        """How many grid samples are complete at `now` (sample i is at t0 + i*step)."""
        return max(0, int((now - self.t0) // self.step) + 1)

    def _at(self, key, t):
        times, q = self._t[key], self._q[key]
        k = bisect.bisect_right(times, t)
        if not k or t - times[k - 1] > STALE_SAMPLES * self.step:
            return NAN, NAN
        return q[k - 1]

    def game(self, now: float) -> dict:
        """The backtest's game dict with every sample closed by `now`. The result isn't known yet (won=None)."""
        n = self.samples_closed(now)
        k = [dict(bid=[], ask=[]), dict(bid=[], ask=[])]
        p = []
        for i in range(n):
            t = self.t0 + i * self.step
            for s in (0, 1):
                b, a = self._at(("kalshi", s), t)
                k[s]["bid"].append(b); k[s]["ask"].append(a)
            b, a = self._at(("poly", 0), t)
            p.append((b + a) / 2 if b == b and a == a else NAN)
        return dict(league="", step=self.step, start=self.start, t0=self.t0, date="", names=list(self.names),
                    codes=list(self.codes), won=None, polyRate=self.poly_fee_rate, slug=self.poly_slug,
                    event=self.event, k=k, p=p, n=n)


def _c(x):
    return NAN if x is None else float(x)


@dataclass
class ArbAction:
    """One order the strategy wants now. The trading program sizes it, checks risk and sends it."""
    kind: str               # "buy" or "sell"
    venue: str              # "kalshi" or "poly"
    market: str             # Kalshi ticker, or the Polymarket slug
    outcome: str            # Kalshi: "yes" / "no". Polymarket: the team code whose outcome token to trade
    price: float            # limit price, 0-1: the price the backtest paid or received
    side: int               # team backed: 0 = team A, 1 = team B
    reason: str
    trade: dict = field(default_factory=dict, repr=False)


class ArbDecider:
    """Runs one arb strategy on one game. One trade per game, like the backtest."""

    def __init__(self, strategy: Strategy, tape: PairTape):
        if strategy.kind != "arb":
            raise StrategyError("ArbDecider runs kind 'arb' strategies; use live.Decider for game rules")
        if strategy.grid_seconds != tape.step:
            raise StrategyError(f"strategy was tested on a {strategy.grid_seconds}s grid but the tape uses {tape.step}s")
        self.strategy, self.tape = strategy, tape
        self.name = strategy.rule["strategy"]
        self.o = arb.options(self.name, **strategy.arb_options())
        self.bought = None          # the trade once its buy legs are sent
        self.done = False

    def update(self, now: float) -> list[ArbAction]:
        if self.done:
            return []
        g = self.tape.game(now)
        t = arb.STRATS[self.name](g, self.o)
        if not t or t["e"] >= g["n"]:
            return []
        out = []
        if self.bought is None:
            self.bought = t
            for leg in t["legs"]:
                if leg["buy"] is not None:
                    out.append(self._action("buy", leg, leg["buy"], t, self._why(t)))
            if t["kind"] == "legged":       # one leg missed: the backtest sells the filled one straight back
                leg = next(l for l in t["legs"] if l["buy"] is not None)
                back = arb.sell_price(g, leg["inst"], leg["side"], t["e"], self.o)
                if back == back:
                    out.append(self._action("sell", leg, back, t, "other leg missed: unwind"))
                self.done = True
            elif t["kind"] == "locked":
                self.done = True            # both legs held to the result
        if t.get("exitAt") is not None and t["exitAt"] < g["n"] and not self.done:
            out.append(self._action("sell", t["legs"][0], t["sell"], t, t["kind"]))
            self.done = True
        return out

    def _why(self, t) -> str:
        if self.name == "lock":
            return f"lock: {t['edgeSeen']:.1f}c locked when seen"
        if self.name == "gap":
            return f"gap: {t['gapSeen']:.1f}c below {t['ref']}"
        return f"lag: {t['ref']} moved {t['leaderMove']:+.1f}c, follower {t['followerMove']:+.1f}c"

    def _action(self, kind, leg, cents, t, reason) -> ArbAction:
        tp, s, inst = self.tape, leg["side"], leg["inst"]
        if inst == "kalshi_yes":
            venue, market, outcome = "kalshi", tp.kalshi[s], "yes"
        elif inst == "kalshi_no":
            venue, market, outcome = "kalshi", tp.kalshi[1 - s], "no"
        else:
            venue, market, outcome = "poly", tp.poly_slug, tp.codes[s]
        return ArbAction(kind, venue, market, outcome, round(cents / 100, 4), s, reason, trade=t)
