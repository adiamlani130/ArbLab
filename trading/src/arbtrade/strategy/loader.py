"""Load ``*.arblab.json`` strategy files into runnable strategies.

Three shapes come out of ArbLab (all ``"format": "arblab.strategy/1"``):

* ``"kind": "arb"`` with a ``"rule"``: exported by the Arbitrage lab (lock, gap or lag on a
  Kalshi/Polymarket US pair). Run by :mod:`.pair_rule` through ArbLab's own decision code.
* ``"kind": "arb"`` with an ``"arb"`` block: hand-written complete sets (explicit legs or
  every verified pair), taker or maker. Run by :mod:`.complete_set`.
* ``"kind": "game"``: a price rule on one game from the strategy builder. Run by
  :mod:`.game_rule` through ArbLab's own decision code.

All three are specified in ``trading/docs/STRATEGY_FILES.md``.

Loading never trades. It also works out whether the strategy may run **live**, and why not
if it can't (for example a set built from a pair nobody has verified yet).
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from ..core.money import CENT, ONE, ZERO, D
from ..core.types import Instrument
from ..execution.multileg import ExecPolicy
from ..pairs import SET_FAMILIES, load_pairs
from .base import Strategy
from .complete_set import ArbParams, CompleteSetMaker, CompleteSetTaker, SetSpec

FORMAT = "arblab.strategy/1"


class StrategyFileError(ValueError):
    pass


@dataclass
class Loaded:
    strategy: Strategy
    source: Path | None
    kind: str
    warnings: list[str] = field(default_factory=list)
    live_blockers: list[str] = field(default_factory=list)

    @property
    def live_ok(self) -> bool:
        return not self.live_blockers


# ---------------------------------------------------------------------- envelope
def read_doc(source: Path | str | dict) -> dict:
    if isinstance(source, dict):
        doc = source
    else:
        try:
            doc = json.loads(Path(source).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise StrategyFileError(f"no such strategy file: {source}") from None
        except json.JSONDecodeError as e:
            raise StrategyFileError(f"{source}: not valid JSON ({e})") from None
    if doc.get("format") != FORMAT:
        raise StrategyFileError(f"not an ArbLab strategy file: format should be {FORMAT!r}, got {doc.get('format')!r}")
    if not str(doc.get("name") or "").strip():
        raise StrategyFileError("a strategy needs a name")
    if doc.get("kind") not in ("arb", "game"):
        raise StrategyFileError(f"unknown kind {doc.get('kind')!r}; expected 'arb' or 'game'")
    return doc


def _cents(block: dict, key: str, default) -> Decimal:
    v = block.get(key, default)
    return ZERO if v is None else D(v) * CENT


# ---------------------------------------------------------------------- kind: arb
def parse_arb(doc: dict, *, base_dir: Path | None = None, home: Path | None = None) -> Loaded:
    """Build a complete-set strategy from an ``"arb"`` block. Pure: no network."""
    a = doc.get("arb")
    if not isinstance(a, dict):
        raise StrategyFileError("an arb strategy needs an \"arb\" block (see trading/docs/STRATEGY_FILES.md)")
    name = doc["name"].strip()
    warnings: list[str] = []

    sets: list[SetSpec] = []
    for i, s in enumerate(a.get("sets") or []):
        try:
            legs = tuple(Instrument.parse(x) for x in s["legs"])
        except (KeyError, ValueError) as e:
            raise StrategyFileError(f"set {i}: legs must be 'venue:market:yes|no' strings ({e})") from None
        if len(legs) < 2:
            raise StrategyFileError(f"set {i}: a complete set needs at least two legs")
        if len({l.key for l in legs}) != len(legs):
            raise StrategyFileError(f"set {i}: two legs on the same market")
        sets.append(SetSpec(str(s.get("name") or f"set {i + 1}"), legs, bool(s.get("verified", False)),
                            str(s.get("note", ""))))

    p = a.get("pairs")
    if p:
        p = {"file": p} if isinstance(p, str) else dict(p)
        path = _resolve(p.get("file", "pairs.toml"), base_dir, home)
        families = tuple(p.get("families") or SET_FAMILIES)
        bad = [f for f in families if f not in SET_FAMILIES]
        if bad:
            raise StrategyFileError(f"pairs.families: unknown {bad}; use {list(SET_FAMILIES)}")
        leagues, ids = set(p.get("leagues") or []), set(p.get("ids") or [])
        found = [x for x in load_pairs(path)
                 if (not leagues or x.league in leagues) and (not ids or x.id in ids)]
        if not found:
            warnings.append(f"no pairs matched in {path} (run `arb pairs discover`)")
        for pair in found:
            sets += pair.sets(families)

    if not sets:
        raise StrategyFileError("no sets to trade: add \"sets\", or pairs to pairs.toml (`arb pairs discover`)")

    ex = a.get("execution") or {}
    policy = ExecPolicy(
        sequencing=ex.get("sequencing", "sequential"),
        first_leg=ex.get("first_leg", "auto"),
        max_slippage=_cents(a, "max_slippage_cents", 0),
        max_hedge_loss=_cents(ex, "hedge_max_loss_cents", 2),
        hedge_timeout_s=float(ex.get("hedge_timeout_s", 3.0)),
        unwind_slippage=_cents(ex, "unwind_slippage_cents", 2),
        unwind_attempts=int(ex.get("unwind_attempts", 4)),
    )
    if policy.sequencing not in ("sequential", "concurrent"):
        raise StrategyFileError("execution.sequencing must be 'sequential' or 'concurrent'")
    mode = a.get("mode", "taker")
    mk = a.get("maker") or {}
    params = ArbParams(
        mode=mode,
        min_edge=_cents(a, "min_edge_cents", 1),
        max_contracts=D(a.get("max_contracts", 1)),
        max_slippage=policy.max_slippage,
        cooldown_s=float(a.get("cooldown_s", 5.0)),
        max_book_age_s=float(a.get("max_book_age_ms", 1500)) / 1000,
        policy=policy,
        rest_on=str(mk.get("rest_on", "auto")),
        requote_threshold=_cents(mk, "requote_cents", 1),
        min_requote_s=float(mk.get("min_requote_s", 2.0)),
    )
    if params.min_edge <= 0:
        warnings.append("min_edge_cents <= 0: the strategy may trade sets that lose money after fees")
    if params.max_contracts < ONE:
        raise StrategyFileError("max_contracts must be at least 1")
    cls = {"taker": CompleteSetTaker, "maker": CompleteSetMaker}.get(mode)
    if cls is None:
        raise StrategyFileError("arb.mode must be 'taker' or 'maker'")

    blockers = [f"set not verified: {s.name}" for s in sets if not s.verified]
    return Loaded(cls(name, sets, params), None, "arb", warnings, blockers)


def _resolve(file: str, base_dir: Path | None, home: Path | None) -> Path:
    p = Path(file).expanduser()
    if p.is_absolute():
        return p
    for root in (base_dir, home):
        if root and (root / p).exists():
            return root / p
    return (home or base_dir or Path.cwd()) / p


# ---------------------------------------------------------------------- kind: game
def import_arblab():
    """ArbLab's own package (``arblab/`` at the repository root)."""
    try:
        import arblab.live  # noqa: F401
    except ImportError:
        root = Path(__file__).resolve().parents[4]          # trading/src/arbtrade/strategy -> repo root
        if (root / "arblab" / "live.py").exists():
            sys.path.insert(0, str(root))
        import arblab.live  # noqa: F401
    import arblab.leagues
    import arblab.strategy
    try:
        import arblab.arb_live  # noqa: F401  (Arbitrage lab strategies)
    except ImportError:
        pass
    return arblab


async def build_game(doc: dict, public, *, now: float, horizon_h: float = 18.0,
                     max_contracts: Decimal = ONE) -> Loaded:
    """Load today's games for a builder rule and wire one Decider per game."""
    from .game_rule import GameParams, GameRuleStrategy, _Game

    try:
        arblab = import_arblab()
    except ImportError as e:
        raise StrategyFileError(f"a game rule needs ArbLab's arblab package next to trading/ ({e})") from None
    rule = arblab.strategy.Strategy.load(doc)
    if not rule.live_feedable:
        raise StrategyFileError("this rule uses a condition that live Kalshi quotes can't compute "
                                "(see arblab.rules.LIVE_FEEDABLE_KEYS); it can be backtested but not traded")
    warnings: list[str] = []
    milestones = await public.kalshi_milestones()
    games = []
    for lg_id in rule.leagues:
        lg = arblab.leagues.LEAGUES[lg_id]
        if lg.rough and not rule.pregame():
            warnings.append(f"{lg.label}: start times are only rough, so in-game rules are skipped there")
            continue
        for ev in await public.kalshi_events(lg.series):
            markets = ev.get("markets") or []
            try:
                tape = arblab.live.GameTape.from_kalshi(lg_id, ev, markets,
                                                        public.milestone_for(ev.get("event_ticker", ""), milestones))
            except ValueError as e:
                warnings.append(str(e))
                continue
            if not (now - lg.minutes * 60 <= tape.sched <= now + horizon_h * 3600):
                continue
            games.append(_Game(tape, arblab.live.Decider(rule, tape)))
    params = GameParams(max_contracts=D(doc.get("max_contracts", max_contracts)))
    strat = GameRuleStrategy(doc["name"].strip(), rule, games, params)
    if not games:
        warnings.append("no games in the next hours for this rule's leagues")
    return Loaded(strat, None, "game", warnings, [])


async def build_pair_rule(doc: dict, public, *, home: Path | None, now: float,
                          horizon_h: float = 18.0) -> Loaded:
    """An Arbitrage lab export: one ArbDecider per paired game starting in the next hours."""
    from .pair_rule import PairParams, PairRuleStrategy, _Game

    try:
        arblab = import_arblab()
        live = arblab.arb_live
    except (ImportError, AttributeError) as e:
        raise StrategyFileError(f"an Arbitrage lab strategy needs ArbLab's arblab package (arb_live) ({e})") from None
    rule = arblab.strategy.Strategy.load(doc)
    warnings: list[str] = []
    pairs_path = _resolve("pairs.toml", None, home)
    pairs = [p for p in load_pairs(pairs_path) if p.league in rule.leagues]
    if not pairs:
        raise StrategyFileError(f"no pairs for {rule.leagues} in {pairs_path}: run `arb pairs discover` first")
    milestones = await public.kalshi_milestones()
    events: dict[str, dict] = {}
    for lg in {p.league for p in pairs}:
        for ev in await public.kalshi_events(arblab.leagues.LEAGUES[lg].series):
            events[ev.get("event_ticker", "")] = ev
    games = []
    for p in pairs:
        ev = events.get(p.kalshi_event)
        if ev is None:
            continue                                          # finished or not listed any more
        lg = arblab.leagues.LEAGUES[p.league]
        try:
            gt = arblab.live.GameTape.from_kalshi(p.league, ev, ev.get("markets") or [],
                                                  public.milestone_for(p.kalshi_event, milestones))
        except ValueError as e:
            warnings.append(str(e))
            continue
        if not (now - (lg.minutes + 60) * 60 <= gt.sched <= now + horizon_h * 3600):
            continue
        if set(gt.markets) != {p.kalshi_a, p.kalshi_b}:
            warnings.append(f"{p.id}: Kalshi's markets for this event don't match the pair file; skipped")
            continue
        # Teams in the backtest's order (team A = home when known), exactly as GameTape picks them.
        codes = tuple(m.rsplit("-", 1)[1] for m in gt.markets)
        tape = live.PairTape(gt.sched, rule.grid_seconds, codes=codes, kalshi=tuple(gt.markets),
                             poly_slug=p.polymarket_us, names=tuple(gt.names), event=p.kalshi_event)
        games.append(_Game(p, tape, live.ArbDecider(rule, tape)))
    if not games:
        warnings.append("no paired games in the next hours")
    contracts = D((doc.get("execution") or {}).get("contracts", 1))
    strat = PairRuleStrategy(doc["name"].strip(), rule, games, PairParams(max_contracts=max(contracts, ONE)))
    blockers = [f"pair not verified: {g.pair.id}" for g in games if not g.pair.verified]
    return Loaded(strat, None, "arb", warnings, blockers)


# ---------------------------------------------------------------------- entry point
async def load(source: Path | str | dict, *, home: Path | None = None, public=None, now: float = 0.0) -> Loaded:
    doc = read_doc(source)
    path = None if isinstance(source, dict) else Path(source)
    if doc["kind"] == "arb" and "arb" not in doc:
        if public is None:
            raise StrategyFileError("an Arbitrage lab strategy needs market access to find today's games")
        out = await build_pair_rule(doc, public, home=home, now=now)
    elif doc["kind"] == "arb":
        out = parse_arb(doc, base_dir=path.parent if path else None, home=home)
    else:
        if public is None:
            raise StrategyFileError("a game rule needs market access to find today's games")
        out = await build_game(doc, public, now=now)
    out.source = path
    return out
