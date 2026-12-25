"""Turns a stream of live Kalshi quotes into the same game the backtest sees, so a strategy decides live exactly as
it did in the builder.

The backtest (scripts/pull_sports.py) records, for each game:
  * pre-game snapshots of the bid and ask: the first price ("open"), 24 hours and 1 hour before the scheduled
    start, and the price you could buy just before the start ("pre", 5 minutes before; for tennis and UFC the
    first price after the start was detected),
  * the in-game path: the bid and ask every `step` minutes from the start, each sample being the last quote at or
    before that moment.
GameTape does the same with quotes pushed as they arrive. One rule the live tape adds: a quote older than three
samples is treated as missing (the runner was not watching), so a stale price can be seen but never traded.

    tape = GameTape("nba", "KXNBAGAME-26DEC25SASNYK", names=["New York", "San Antonio"],
                    markets=["KXNBAGAME-26DEC25SASNYK-NYK", "KXNBAGAME-26DEC25SASNYK-SAS"],
                    scheduled_start=1798218000, home_known=True)
    tape.push_quote(ts, 0, bid=64, ask=65)          # side 0 = team A, or pass the market ticker
    game = tape.game(now)                           # None until the pre-game price is known
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime

from .leagues import LEAGUES
from .rules import NAN, PREGAME, STAGE, clean, finish_game, match_name, schedule_fields

STALE_SAMPLES = 3


def _iso_ts(iso):
    if not iso:
        return None
    return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())


class GameTape:
    def __init__(self, league: str, event: str, names: list, markets: list, scheduled_start: int,
                 home_known: bool = False, stage: str | None = None, start: int | None = None):
        """names/markets: [team A, team B]. Team A is the home team when Kalshi's schedule says who is home
        (home_known=True), as in the backtest. stage: Kalshi's season type (REG, POST, PRE) if known.
        start: the detected start for tennis and UFC (see set_start); other sports start on schedule."""
        self.lg = LEAGUES[league]
        self.event, self.names, self.markets = event, list(names), list(markets)
        self.sched = int(scheduled_start)
        self.home = 0 if home_known else None
        self.stage = STAGE.get(stage or "", "Other / unknown")
        self.start = start if self.lg.rough else self.sched
        self.quotes = ([], [])            # per side: (ts, bid, ask) in arrival order
        self.times = ([], [])             # per side: the quotes' timestamps, for bisecting
        self.volume = None                # contracts traded before the start, if the runner knows it
        self.scores = []                  # recorded only: price rules never read scores

    @classmethod
    def from_kalshi(cls, league: str, event: dict, markets: list, milestone: dict | None = None) -> "GameTape":
        """Build a tape from raw Kalshi API objects, picking team A, the schedule and the stage exactly as the
        backtest's data pull does (scripts/pull_sports.py):
          * the scheduled start is the milestone's start_date (Kalshi's schedule); without a milestone, the
            market's occurrence_datetime (or expected_expiration_time) minus the league's typical game length,
          * team A is the home team when the milestone's home_team_id matches a market's custom_strike team id;
            otherwise, in leagues whose event ticker lists the home team second, the team whose code ends the
            ticker; otherwise the first market by ticker,
          * the stage is the milestone's season type (REG, POST, PRE).
        event: GET /events/{ticker} 'event' (or anything with event_ticker); markets: its two team markets
        (a draw market ending in -TIE is ignored); milestone: the /milestones record for this event, if any."""
        lg = LEAGUES[league]
        ev = event.get("event_ticker") or event.get("ticker")
        teams = sorted((m for m in markets if not m["ticker"].endswith("-TIE")), key=lambda m: m["ticker"])
        if len(teams) != 2:
            raise ValueError(f"{ev}: expected two team markets, got {len(teams)}")
        d = (milestone or {}).get("details") or {}
        team_id = lambda m: next(iter((m.get("custom_strike") or {}).values()), None)
        home_id = d.get("home_team_id")
        A = next((m for m in teams if home_id and team_id(m) == home_id), None)
        home_known = A is not None
        if A is None:
            order = ev.split("-")[1][7:]
            codes = [m["ticker"].rsplit("-", 1)[1] for m in teams]
            if lg.second_home and order.endswith(codes[0]) and not order.endswith(codes[1]): A = teams[0]
            elif lg.second_home and order.endswith(codes[1]): A = teams[1]
            else: A = teams[0]
            home_known = lg.second_home
        B = teams[1] if A is teams[0] else teams[0]
        start = _iso_ts((milestone or {}).get("start_date"))
        if start is None:
            occ = _iso_ts(A.get("occurrence_datetime") or A.get("expected_expiration_time"))
            if occ is None:
                raise ValueError(f"{ev}: no schedule")
            start = occ - lg.minutes * 60
        tape = cls(league, ev, [A.get("yes_sub_title") or A["ticker"], B.get("yes_sub_title") or B["ticker"]],
                   [A["ticker"], B["ticker"]], start, home_known=home_known, stage=(d.get("season") or {}).get("type"))
        return tape

    # ------------------------------------------------------------------ input
    def side_of(self, side) -> int:
        return side if side in (0, 1) else self.markets.index(side)

    def push_quote(self, ts: float, side, bid: float | None, ask: float | None):
        """Best YES bid and ask in cents for one side's market. None = no order on that side of the book.
        In a two-outcome game only team A's book is used (B is its mirror, as in the backtest)."""
        s = self.side_of(side)
        q = self.quotes[s]
        if q and ts < q[-1][0]:
            raise ValueError("quotes must arrive in time order")
        q.append((float(ts), NAN if bid is None else float(bid), NAN if ask is None else float(ask)))
        self.times[s].append(float(ts))

    def push_volume(self, contracts: float):
        """Contracts traded so far (Kalshi's market volume); read at the start it is the pre-game volume."""
        self.volume = contracts

    def push_score(self, ts: float, **score):
        self.scores.append((ts, score))

    def set_start(self, ts: int):
        """For tennis and UFC: the start detected from trading (see scripts/pull_sports.py detect_start)."""
        self.start = int(ts)

    # ------------------------------------------------------------------ sampling
    def _last_before(self, s: int, t: float):
        """(bid, ask) of the last quote at or before t, carrying each side separately like the backtest."""
        q = self.quotes[s]
        k = bisect.bisect_right(self.times[s], t)
        bid = ask = NAN
        for ts, b, a in reversed(q[:k]):
            if bid != bid and b == b: bid = b
            if ask != ask and a == a: ask = a
            if bid == bid and ask == ask: break
        return bid, ask, (q[k - 1][0] if k else None)

    def _snapshot(self, t: float):
        """[[bidA, askA], [bidB, askB]] at time t, or None if team A has no two-sided quote yet."""
        a = self._last_before(0, t)[:2]
        if a[0] != a[0] or a[1] != a[1]:
            return None
        if not self.lg.three:
            return [list(a), [100 - a[1], 100 - a[0]]]
        b = self._last_before(1, t)[:2]
        return None if b[0] != b[0] or b[1] != b[1] else [list(a), list(b)]

    def pre_at(self) -> int | None:
        """When the backtest takes the pre-game price: 5 minutes before the start, or 1 minute after a
        detected start for tennis and UFC."""
        if self.lg.rough:
            return None if self.start is None else self.start + 60
        return self.sched - PREGAME["pre"]

    def pregame(self, moment: str):
        """The h24 / h1 / pre snapshot, once its time has passed."""
        t = self.pre_at() if moment == "pre" else self.sched - PREGAME[moment]
        return None if t is None else self._snapshot(t)

    def path(self, now: float):
        """Bid and ask per side every `step` minutes from the start up to `now`, and which samples were live."""
        if self.start is None or now < self.start:
            return [[], []], [[], []], [[], []]
        step = self.lg.step * 60
        n = min(300, int((now - self.start) // step) + 1)
        sides = (0, 1) if self.lg.three else (0,)
        bid, ask = [[], []], [[], []]
        for s in sides:
            for k in range(n):
                t = self.start + k * step
                b, a, seen = self._last_before(s, t)
                if seen is None or t - seen > STALE_SAMPLES * step:
                    b = a = NAN
                bid[s].append(b); ask[s].append(a)
        live = [clean(bid[0], ask[0]), None]
        if self.lg.three:
            live[1] = clean(bid[1], ask[1])
        else:
            bid[1], ask[1], live[1] = [100 - v for v in ask[0]], [100 - v for v in bid[0]], live[0]
        return bid, ask, live

    # ------------------------------------------------------------------ output
    def header(self) -> dict:
        """What is known before any price: league, teams, schedule."""
        return dict(lg=self.lg.id, league=self.lg.label, sport=self.lg.sport, step=self.lg.step, three=self.lg.three,
                    ts=self.sched, event=self.event, markets=self.markets, names=self.names,
                    match=match_name(self.names, self.home), home=self.home, win=None, stage=self.stage,
                    vol=None, mins=None, **schedule_fields(self.sched))

    def early_game(self, moment: str):
        """The game as known at an early moment ('h24' or 'h1'): only that snapshot, which also stands in for
        the pre-game price (conditions on pre-game prices can't be used this early)."""
        snap = self.pregame(moment)
        if not snap:
            return None
        g = dict(self.header(), pre=snap, open=None, h24=None, h1=None, pvol=None,
                 bid=[[], []], ask=[[], []], live=[[], []])
        g[moment] = snap
        return finish_game(g)

    def game(self, now: float):
        """The game as the rule engine expects it, with everything known at `now`. None before the pre-game
        price exists (no in-game rule can run without it)."""
        pre_t = self.pre_at()
        if pre_t is None or now < pre_t:
            return None
        pre = self._snapshot(pre_t)
        if not pre:
            return None
        first = min((q[0][0] for q in self.quotes if q), default=None)
        bid, ask, live = self.path(now)
        g = dict(self.header(), pvol=self.volume, bid=bid, ask=ask, live=live, pre=pre,
                 open=self._snapshot(first) if first is not None else None,
                 h24=self.pregame("h24"), h1=self.pregame("h1"))
        return finish_game(g)

    def instrument(self, side: int) -> tuple[str, str]:
        """What to buy to back `side`: (market ticker, 'yes' | 'no'). In a two-outcome game the backtest prices
        team B as the mirror of team A's book, so backing B means buying NO on team A's market."""
        if side == 0 or self.lg.three:
            return self.markets[side], "yes"
        return self.markets[0], "no"


# ---------------------------------------------------------------------------------------------- live decisions
@dataclass
class Action:
    """What the strategy wants done now. The trading program sizes it, checks risk and sends it."""
    kind: str               # "buy" or "sell"
    market: str             # Kalshi ticker
    outcome: str            # "yes" or "no"
    price: float            # limit price of that outcome, 0-1 (the price the backtest would have paid)
    side: int               # team backed: 0 = team A, 1 = team B
    reason: str
    entry: dict = field(default_factory=dict, repr=False)


class Decider:
    """Runs one strategy on one game as quotes arrive. Call update(now) after pushing new quotes; it returns
    the actions due, at most one buy and one sell per game (the builder's one bet per game)."""

    def __init__(self, strategy, tape: GameTape):
        self.s, self.tape = strategy, tape
        self.signal = None
        self.entry = None
        self.sold = None
        self.done = False          # decided: bet placed and closed, or the rule can no longer fire
        self.note = ""
        self._checked = -1         # last sample index examined for an exit

    def _buy(self, b: dict, why: str) -> Action:
        market, outcome = self.tape.instrument(b["side"])
        self.entry = b
        return Action("buy", market, outcome, b["p"], b["side"], why, b)

    def update(self, now: float) -> list:
        if self.done:
            return []
        pg = self.s.pregame()
        if pg and pg[0] in ("h24", "h1"):
            if now < self.tape.sched - pg[1]:
                return []
            self.done = True
            g = self.tape.early_game(pg[0])
            if not g or not self.s.static_ok(g):
                self.note = "no snapshot" if not g else "conditions not met"
                return []
            b = self.s.pregame_entry(g)
            return [self._buy(b, f"{pg[0]} snapshot")] if b else []

        g = self.tape.game(now)
        if g is None:
            return []
        if self.entry is None and self.signal is None:
            if not self.s.static_ok(g):
                self.done, self.note = True, "conditions not met"
                return []
            if pg:                                            # "pre": bet the snapshot just before the start
                self.done = True                              # held to the result, as in the backtest
                b = self.s.pregame_entry(g)
                if not b:
                    self.done, self.note = True, "price or conditions ruled it out"
                    return []
                return [self._buy(b, "pre-game price")]
        if self.entry is None:
            if self.signal is None:
                self.signal = self.s.signal(g)
                if self.signal is None:
                    return []
            e = self.s.fill_sample(g, self.signal)
            if e is None:
                return []
            b = self.s.entry(g, self.signal, e) if e >= 0 else None
            if not b:
                self.done, self.note = True, "no live quote to fill" if e < 0 else "price or conditions ruled it out"
                return []
            if not self.s.has_exit:
                self.done = True
            self._checked = e
            return [self._buy(b, f"trigger at sample {self.signal.i}, filled at sample {e}")]
        # holding: look for an early exit on each new sample (pre-game bets have no in-game path)
        if self.entry.get("e") is None:
            return []
        for j in range(self._checked + 1, g["n"]):
            self._checked = j
            sold = self.s.exit(self.entry, g, j)
            if sold is not None:
                self.sold, self.done = (j, sold), True
                market, outcome = self.tape.instrument(self.entry["side"])
                return [Action("sell", market, outcome, sold, self.entry["side"], f"exit at sample {j}", self.entry)]
        return []
