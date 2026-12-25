"""Configuration and secrets.

Everything lives in one private folder on your computer, ``~/.arbtrade`` (override with
``ARBTRADE_HOME``), never in the repository:

    config.toml    settings and risk limits (safe to share)
    secrets.toml   API keys (must be chmod 600; the system refuses to start otherwise)
    kalshi.pem     your Kalshi private key (also chmod 600)
    pairs.toml     which Kalshi and Polymarket US markets are the same game
    journal-paper.jsonl / journal-live.jsonl   hash-chained record of every order and fill
    paper.json     the paper-trading ledger
    state.json     start-of-day equity (for the daily loss limit)
    KILL           exists while the kill switch is on

Some limits are ceilings written in code. A config file can tighten them, never loosen
them: ``max_risk_pct`` above 2 is clamped to 2 with a warning.
"""
from __future__ import annotations

import os
import stat
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .core.money import D
from .core.types import Venue
from .fees import FeeModel, FeeSchedule

#: Ground rule: never risk more than 2% of a venue's bankroll on one trade. Config can only lower it.
HARD_MAX_RISK_PCT = Decimal("2")


def home() -> Path:
    return Path(os.environ.get("ARBTRADE_HOME", Path.home() / ".arbtrade")).expanduser()


@dataclass
class Endpoints:
    kalshi_rest: str = "https://api.elections.kalshi.com/trade-api/v2"
    kalshi_ws: str = "wss://api.elections.kalshi.com/trade-api/ws/v2"
    polymarket_us_public: str = "https://gateway.polymarket.us"
    polymarket_us_api: str = "https://api.polymarket.us"
    polymarket_us_ws: str = "wss://api.polymarket.us"


@dataclass
class RiskConfig:
    max_risk_pct: Decimal = HARD_MAX_RISK_PCT
    daily_loss_limit_usd: dict[Venue, Decimal] = field(default_factory=dict)
    max_open_risk_pct: Decimal | None = None
    max_orders_per_minute: int = 30
    max_price_deviation: Decimal = Decimal("0.03")   # limit must be within 3¢ of the touch
    max_book_age_s: float = 2.0                      # never trade on a book older than this
    kill_allows_flatten: bool = True                 # kill switch still lets us sell to get flat
    min_price: Decimal = Decimal("0.01")
    max_price: Decimal = Decimal("0.99")
    allowed_markets: dict[Venue, list[str]] = field(default_factory=dict)


@dataclass
class PaperConfig:
    bankroll: dict[Venue, Decimal] = field(default_factory=lambda: {
        Venue.KALSHI: Decimal("100"), Venue.POLYMARKET_US: Decimal("100")})
    latency_s: dict[Venue, float] = field(default_factory=lambda: {
        Venue.KALSHI: 0.12, Venue.POLYMARKET_US: 0.15})


@dataclass
class Config:
    mode: str = "paper"                  # "paper" or "live"
    venues: list[Venue] = field(default_factory=lambda: [Venue.KALSHI, Venue.POLYMARKET_US])
    endpoints: Endpoints = field(default_factory=Endpoints)
    risk: RiskConfig = field(default_factory=RiskConfig)
    paper: PaperConfig = field(default_factory=PaperConfig)
    fees: FeeModel = field(default_factory=FeeModel)
    market_data: str = "auto"            # "auto" (websocket with keys, else polling), "ws", "poll"
    poll_interval_s: float = 1.0
    warnings: list[str] = field(default_factory=list)
    path: Path | None = None

    @property
    def live(self) -> bool:
        return self.mode == "live"

    def live_blockers(self) -> list[str]:
        """What still has to be set before live trading is allowed."""
        out = []
        for v in self.venues:
            if v not in self.risk.daily_loss_limit_usd:
                out.append(f"risk.daily_loss_limit_usd.{v.value}")
            if not self.risk.allowed_markets.get(v):
                out.append(f"risk.allowed_markets.{v.value}")
        return out


def _venue_map(raw: dict, conv=D) -> dict[Venue, object]:
    out = {}
    for k, v in (raw or {}).items():
        try:
            out[Venue(k)] = conv(v)
        except ValueError:
            continue
    return out


def load_config(path: Path | None = None) -> Config:
    path = path or home() / "config.toml"
    raw = tomllib.loads(path.read_text()) if path.exists() else {}
    cfg = Config(path=path if path.exists() else None)

    g = raw.get("general", {})
    cfg.mode = g.get("mode", "paper")
    if cfg.mode not in ("paper", "live"):
        cfg.warnings.append(f"unknown mode {cfg.mode!r}; using paper")
        cfg.mode = "paper"
    if "venues" in g:
        cfg.venues = [Venue(v) for v in g["venues"] if v in Venue._value2member_map_]
    cfg.market_data = g.get("market_data", cfg.market_data)
    cfg.poll_interval_s = float(g.get("poll_interval_s", cfg.poll_interval_s))
    for name in vars(cfg.endpoints):
        if name in raw.get("endpoints", {}):
            setattr(cfg.endpoints, name, str(raw["endpoints"][name]).rstrip("/"))

    r, risk = raw.get("risk", {}), cfg.risk
    pct = D(r.get("max_risk_pct", HARD_MAX_RISK_PCT))
    if not (0 < pct <= HARD_MAX_RISK_PCT):
        cfg.warnings.append(f"risk.max_risk_pct={pct} is outside (0, {HARD_MAX_RISK_PCT}]; clamped to {HARD_MAX_RISK_PCT}")
        pct = HARD_MAX_RISK_PCT
    risk.max_risk_pct = pct
    risk.daily_loss_limit_usd = _venue_map(r.get("daily_loss_limit_usd"))
    if r.get("max_open_risk_pct") not in (None, ""):
        risk.max_open_risk_pct = D(r["max_open_risk_pct"])
    risk.max_orders_per_minute = int(r.get("max_orders_per_minute", risk.max_orders_per_minute))
    if "max_price_deviation_cents" in r:
        risk.max_price_deviation = D(r["max_price_deviation_cents"]) / 100
    risk.max_book_age_s = float(r.get("max_book_age_ms", risk.max_book_age_s * 1000)) / 1000
    risk.kill_allows_flatten = bool(r.get("kill_allows_flatten", True))
    risk.min_price = D(r.get("min_price", risk.min_price))
    risk.max_price = D(r.get("max_price", risk.max_price))
    risk.allowed_markets = _venue_map(r.get("allowed_markets"), conv=lambda v: [str(x) for x in v])

    p = raw.get("paper", {})
    if "bankroll" in p:
        cfg.paper.bankroll.update(_venue_map(p["bankroll"]))
    if "latency_ms" in p:
        cfg.paper.latency_s.update(_venue_map(p["latency_ms"], conv=lambda v: float(v) / 1000))

    f = raw.get("fees", {})
    for venue, sched in _venue_map(f, conv=lambda v: v).items():
        base = cfg.fees.venues[venue]
        cfg.fees.venues[venue] = FeeSchedule(D(sched.get("taker_rate", base.taker_rate)),
                                             D(sched.get("maker_rate", base.maker_rate)))
    return cfg


# ---------------------------------------------------------------------- secrets
@dataclass(frozen=True)
class KalshiCredentials:
    key_id: str
    private_key_pem: bytes = field(repr=False)


@dataclass(frozen=True)
class PolymarketUSCredentials:
    key_id: str
    secret_key: str = field(repr=False)


@dataclass(frozen=True)
class Secrets:
    kalshi: KalshiCredentials | None = None
    polymarket_us: PolymarketUSCredentials | None = None

    def has(self, venue: Venue) -> bool:
        return getattr(self, venue.value) is not None


def _require_private(path: Path) -> None:
    if os.name == "posix" and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f"{path} is readable by other users. Fix it with:  chmod 600 {path}")


def load_secrets(path: Path | None = None, env: dict[str, str] | None = None) -> Secrets:
    """Read API keys from ``secrets.toml`` (or environment variables, which win).

    Never logged, never journaled, never shown on the dashboard: the credential classes
    hide their secret fields from ``repr``.
    """
    env = os.environ if env is None else env
    path = path or home() / "secrets.toml"
    raw: dict = {}
    if path.exists():
        _require_private(path)
        raw = tomllib.loads(path.read_text())

    k = raw.get("kalshi", {})
    k_id = env.get("ARB_KALSHI_KEY_ID") or k.get("key_id", "")
    k_path = env.get("ARB_KALSHI_PRIVATE_KEY_PATH") or k.get("private_key_path", "")
    kalshi = None
    if k_id and k_path:
        pem = Path(k_path).expanduser()
        if not pem.is_absolute():
            pem = path.parent / pem
        _require_private(pem)
        kalshi = KalshiCredentials(k_id, pem.read_bytes())

    p = raw.get("polymarket_us", {})
    p_id = env.get("ARB_POLYMARKET_US_KEY_ID") or p.get("key_id", "")
    p_secret = env.get("ARB_POLYMARKET_US_SECRET_KEY") or p.get("secret_key", "")
    poly = PolymarketUSCredentials(p_id, p_secret) if p_id and p_secret else None
    return Secrets(kalshi=kalshi, polymarket_us=poly)
