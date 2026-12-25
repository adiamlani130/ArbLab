"""Run an ArbLab *game rule* (``"kind": "game"``) live, exactly as the builder backtested it.

The decision itself is not re-implemented here. ArbLab's own :class:`arblab.live.Decider`
decides, fed by :class:`arblab.live.GameTape`, which samples live quotes the way the
backtest's data pull did. This adapter only does the trading-system parts the backtest
can't: it feeds the tape from the live order book, sizes each action under the 2% rule,
and turns it into an IOC order that the OMS risk-checks like any other.

    builder rule ──export──▶ *.arblab.json ──▶ Decider ──Action──▶ GameRuleStrategy ──Place──▶ OMS
                                                  ▲
                         live Kalshi book ──▶ GameTape
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..core.money import CENT, ONE, D, clamp_price
from ..core.types import Instrument, MarketKey, OrderRequest, OrderState, Outcome, Purpose, Side, TimeInForce, Venue
from ..marketdata.book import OrderBook
from .base import Intent, Place, Strategy


@dataclass
class GameParams:
    max_contracts: Decimal = ONE
    slippage: Decimal = CENT        # how far past the backtest's price the IOC may fill


@dataclass
class _Game:
    tape: object                    # arblab.live.GameTape
    decider: object                 # arblab.live.Decider
    last_quote: dict[str, tuple] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)


class GameRuleStrategy(Strategy):
    kind = "game"

    def __init__(self, name: str, rule, games: list[_Game], params: GameParams | None = None):
        super().__init__()
        self.name, self.rule, self.games = name, rule, games
        self.p = params or GameParams()
        self._by_market: dict[str, list[_Game]] = {}
        for g in games:
            for m in g.tape.markets:
                self._by_market.setdefault(m, []).append(g)

    # ------------------------------------------------------------------ wiring
    def markets(self) -> set[MarketKey]:
        return {MarketKey(Venue.KALSHI, m) for m in self._by_market}

    def describe(self) -> str:
        return f"game rule: {self.name} ({len(self.games)} games today)"

    # ------------------------------------------------------------------ events
    def on_book(self, book: OrderBook) -> list[Intent]:
        games = self._by_market.get(book.key.market, [])
        if not games:
            return []
        bid, ask = book.best_bid(Outcome.YES), book.best_ask(Outcome.YES)
        quote = (bid.price if bid else None, ask.price if ask else None)
        out: list[Intent] = []
        for g in games:
            if g.last_quote.get(book.key.market) == quote:
                continue                                   # the tape samples; only changes matter
            g.last_quote[book.key.market] = quote
            g.tape.push_quote(book.received_ts or self.ctx.clock.now(), book.key.market,
                              None if quote[0] is None else float(quote[0] * 100),
                              None if quote[1] is None else float(quote[1] * 100))
            out += self._decide(g)
        return out

    def on_timer(self, now: float) -> list[Intent]:
        # Pre-game rules fire on the clock (24 h / 1 h before the start), not on a quote.
        return [i for g in self.games for i in self._decide(g)]

    # ------------------------------------------------------------------ decisions -> orders
    def _decide(self, g: _Game) -> list[Intent]:
        now = self.ctx.clock.now()
        out: list[Intent] = []
        for a in g.decider.update(now):
            inst = Instrument(Venue.KALSHI, a.market, Outcome(a.outcome))
            price = D(a.price)
            if a.kind == "buy":
                limit = clamp_price(price + self.p.slippage)
                qty = min(self.p.max_contracts, self.ctx.affordable(inst, limit))
                side, purpose = Side.BUY, Purpose.OPEN
            else:
                limit = clamp_price(price - self.p.slippage)
                qty = self.ctx.held(inst)
                side, purpose = Side.SELL, Purpose.EXIT
            g.actions.append({"t": now, "kind": a.kind, "instrument": str(inst), "price": str(price),
                              "quantity": str(qty), "reason": a.reason})
            if qty <= 0:
                self.notes.append(f"{g.tape.event}: {a.kind} skipped (size 0 under the 2% rule or nothing held)")
                continue
            req = OrderRequest(inst, side, limit, qty, TimeInForce.IOC, strategy=self.name, purpose=purpose,
                               reason=f"{g.tape.event}: {a.reason}")
            out.append(Place(req, key=f"{self.name}|{g.tape.event}"))
        return out

    def on_order(self, order: OrderState) -> list[Intent]:
        if order.status.is_terminal and order.filled < order.request.quantity:
            self.notes.append(f"{order.request.instrument}: {order.request.side.value} filled "
                              f"{order.filled}/{order.request.quantity} (IOC; the rest was not available)")
        return []

    def monitor(self) -> list:
        return []

    def rows(self) -> list[dict]:
        """One line per game for the dashboard."""
        out = []
        for g in self.games:
            d = g.decider
            state = ("done" if d.done else "holding" if d.entry is not None else
                     "triggered" if d.signal is not None else "watching")
            out.append({"event": g.tape.event, "teams": " vs ".join(map(str, g.tape.names)), "state": state,
                        "note": d.note, "actions": len(g.actions)})
        return out
