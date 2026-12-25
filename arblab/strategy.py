"""Strategy files: what the builder exports and the trading program runs.

A strategy file is JSON, named `<name>.arblab.json`:

    {
      "format": "arblab.strategy/1",
      "name": "Buy the favorite when it falls to 30c",
      "kind": "game",                      # a price rule on one game (this module runs it)
                                           # "arb": a two-venue strategy, specced and run by trading/
      "created": "2026-12-25T08:00:00Z",
      "source_url": "https://.../app/sports.html#...",
      "rule": {
        "leagues": ["nfl", "nba"],
        "moment": "below", "side": "trig", "params": {"w": "fav", "x": 30},
        "exit": {"tp": 8, "sl": null, "tm": null},
        "pmin": 1, "pmax": 99,
        "filters": [{"key": "elapsed", "min": 20}]
      },
      "execution": {"venue": "kalshi", "fill": "first live ask 1-3 samples after the trigger", "sample_minutes": 2},
      "backtest": {"bets": 412, "win_rate": 0.31, "roi": -0.021, "roi_lo": -0.09, "roi_hi": 0.05, ...}
    }

The rule uses the builder's own words (see arblab/rules.py), so the live decision is the backtest's decision.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import rules as R
from .leagues import LEAGUES

FORMAT = "arblab.strategy/1"
KINDS = ("game", "arb")

# Defaults for each moment's settings, as the builder fills them in (app/paths.js MOMENTS).
PARAM_DEFAULTS = {
    "t": {"t": 30},
    "below": {"w": "fav", "x": 30}, "above": {"w": "fav", "x": 80},
    "drop": {"w": "fav", "x": 20}, "rise": {"w": "fav", "x": 20},
    "crash": {"w": "fav", "x": 15, "m": 10}, "spike": {"w": "fav", "x": 15, "m": 10},
}


class StrategyError(ValueError):
    pass


@dataclass(frozen=True)
class Signal:
    """A rule was seen at sample `i`. `trigger` is the team whose price triggered it, `side` the team to back."""
    i: int
    trigger: int
    side: int


class Strategy:
    def __init__(self, doc: dict):
        self.raw = doc
        if doc.get("format") != FORMAT:
            raise StrategyError(f"not an ArbLab strategy file (format should be {FORMAT!r}, got {doc.get('format')!r})")
        self.name = str(doc.get("name") or "").strip()
        if not self.name:
            raise StrategyError("a strategy needs a name")
        self.kind = doc.get("kind")
        if self.kind not in KINDS:
            raise StrategyError(f"unknown kind {self.kind!r}; expected one of {KINDS}")
        self.backtest = doc.get("backtest") or {}
        if self.kind == "game":
            self._check_rule(doc.get("rule") or {})
        elif self.kind == "arb" and "rule" in doc:
            self._check_arb(doc["rule"] or {}, doc.get("execution") or {})
        else:                          # a hand-written arb block for the trading program: passed through as .raw
            self.rule, self.execution = {"leagues": []}, dict(doc.get("execution") or {})

    @classmethod
    def load(cls, source) -> "Strategy":
        """From a path, a JSON string or a dict."""
        if isinstance(source, dict):
            return cls(source)
        p = Path(source)
        text = p.read_text(encoding="utf-8") if p.suffix == ".json" or p.exists() else str(source)
        try:
            return cls(json.loads(text))
        except json.JSONDecodeError as e:
            raise StrategyError(f"not valid JSON: {e}") from e

    # ------------------------------------------------------------------ validation
    def _check_rule(self, rule: dict):
        moment, side = rule.get("moment"), rule.get("side")
        if moment not in R.MOMENTS:
            raise StrategyError(f"unknown moment {moment!r}")
        if side not in R.sides_for(moment):
            raise StrategyError(f"side {side!r} can't be used with moment {moment!r}")
        leagues = rule.get("leagues") or []
        bad = [lg for lg in leagues if lg not in LEAGUES]
        if not leagues or bad:
            raise StrategyError(f"leagues must be a non-empty list of {sorted(LEAGUES)}" + (f"; unknown: {bad}" if bad else ""))
        at = R.moment_at(moment)
        for f in rule.get("filters") or []:
            c = R.COLS.get(f.get("key"))
            if not c:
                raise StrategyError(f"unknown condition {f.get('key')!r}")
            if c["at"] > at:
                raise StrategyError(f"condition {f['key']!r} isn't known yet at this moment, so using it would peek "
                                    "at the future")
        self.rule = dict(rule, params={**PARAM_DEFAULTS.get(moment, {}), **(rule.get("params") or {})},
                         exit=dict(rule.get("exit") or {}), filters=list(rule.get("filters") or []),
                         pmin=R.num(rule.get("pmin", 1)) or 1, pmax=R.num(rule.get("pmax", 99)) or 99)

    def _check_arb(self, rule: dict, execution: dict):
        """A cross-venue rule from the Arbitrage lab (app/arb.html); arblab.arb runs it."""
        from . import arb
        strat = rule.get("strategy")
        if strat not in arb.PARAMS:
            raise StrategyError(f"unknown arb strategy {strat!r}; expected one of {sorted(arb.PARAMS)}")
        unknown = set(rule.get("params") or {}) - set(arb.PARAMS[strat])
        if unknown:
            raise StrategyError(f"unknown {strat} parameter(s): {sorted(unknown)}")
        leagues = [lg["id"] if isinstance(lg, dict) else lg for lg in rule.get("leagues") or []]
        if not leagues:
            raise StrategyError("an arb strategy needs at least one league")
        self.rule = dict(rule, leagues=leagues)
        self.execution = dict(execution)

    def arb_options(self) -> dict:
        """Engine options (arblab.arb.options) for an arb strategy: rule params plus execution settings."""
        if self.kind != "arb":
            raise StrategyError("arb_options() is only for kind 'arb'")
        e = self.execution
        named = {"delay_samples": "delay", "exec": "exec", "contracts": "contracts", "poly_fee": "polyFee",
                 "poly_half_spread": "halfSpread", "poly_blackout_min": "polyBlackout"}
        o = {mine: e[theirs] for theirs, mine in named.items() if theirs in e}
        return {**(self.rule.get("params") or {}), "window": self.rule.get("window", "all"), **o}

    @property
    def grid_seconds(self) -> int:
        return int(getattr(self, "execution", {}).get("grid_seconds", 300))

    # ------------------------------------------------------------------ what it trades
    @property
    def leagues(self) -> list[str]:
        return list(self.rule["leagues"])

    def series(self) -> list[str]:
        """Kalshi series to watch."""
        if self.kind == "arb":
            return [lg["series"] for lg in self.raw["rule"]["leagues"] if isinstance(lg, dict) and lg.get("series")]
        return [LEAGUES[lg].series for lg in self.leagues]

    @property
    def live_feedable(self) -> bool:
        """True when every condition can be computed from live Kalshi quotes and the schedule."""
        return self.kind == "game" and all(f["key"] in R.LIVE_FEEDABLE_KEYS for f in self.rule["filters"])

    def pregame(self):
        """(moment, seconds before the scheduled start) for a bet placed before the game, else None."""
        m = self.rule["moment"]
        return (m, R.PREGAME[m]) if m in R.PREGAME else None

    @property
    def has_exit(self) -> bool:
        return any(R.or0(R.param(self.rule["exit"], k)) for k in ("tp", "sl", "tm"))

    # ------------------------------------------------------------------ decisions (pure functions of the game)
    def static_ok(self, game: dict) -> bool:
        """Conditions known before the bet (league, schedule, pre-game prices)."""
        return game["lg"] in self.leagues and R.static_ok(game, self.rule["filters"])

    def pregame_entry(self, game: dict):
        """The bet for a pre-game moment, from that moment's snapshot, or None. Price is the ask then."""
        b = R.pregame_bet(game, self.rule["moment"], self.rule["side"])
        return b if b and self._entry_ok(b) else None

    def signal(self, game: dict, upto: int | None = None):
        """The in-game trigger on the samples recorded so far (all of them by default), or None."""
        n = game["n"] if upto is None else upto
        hit = R.find(game, self.rule["moment"], self.rule["params"], upto=n)
        if not hit:
            return None
        s = R.pick_side(game, self.rule["side"], hit, hit[0])
        return None if s is None else Signal(i=hit[0], trigger=hit[1], side=s)

    def fill_sample(self, game: dict, sig: Signal):
        """Index of the sample to fill at, None while still waiting, or -1 if the chance has passed
        (no live quote within 3 samples of the trigger)."""
        e = R.fill_index(game, sig.side, sig.i)
        if e is not None:
            return e
        return -1 if game["n"] > sig.i + 3 else None

    def entry(self, game: dict, sig: Signal, e: int):
        """The bet filled at sample e (price = that sample's ask), or None if the price or an in-game
        condition rules it out."""
        b = R.entry_at(game, self.rule["side"], (sig.i, sig.trigger), e)
        return b if b and self._entry_ok(b) else None

    def _entry_ok(self, b: dict) -> bool:
        return R.dynamic_ok(b, self.rule["filters"], self.rule["pmin"], self.rule["pmax"])

    def exit(self, entry: dict, game: dict, j: int):
        """Sell price (0-1) if the early exit fires at sample j, else None."""
        if entry.get("e") is None or j <= entry["e"] or j >= game["n"]:
            return None
        return R.exit_at(game, entry, self.rule["exit"], j)

    # ------------------------------------------------------------------ backtest
    def bets(self, games: list) -> list:
        """The backtest: every bet on finished games, exactly as the builder shows it."""
        return R.bets([g for g in games if g["lg"] in self.leagues], self.rule)

    def describe(self) -> str:
        r = self.rule
        what = {"pre": "just before the start", "h1": "an hour before the start", "h24": "a day before the start"}
        when = what.get(r["moment"]) or f"{r['moment']} {json.dumps(r['params'], separators=(',', ':'))}"
        return f"{self.name}: back {r['side']} {when}, {r['pmin']:.0f}-{r['pmax']:.0f}c, " \
               f"{len(r['filters'])} condition(s), leagues {', '.join(self.leagues)}"
