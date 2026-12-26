"""Live terminal dashboards for ``arb run`` and ``arb scan``.

:func:`render` is the default: a short screen a person can follow at a glance (are prices coming in, the five best
chances right now in plain words, your money, the last few things that happened). :func:`render_detail`
(``--detail``) is the full trader's screen below, with every book, order and event.

    ┌ ARBTRADE · PAPER · 19:42:07 · up 00:12:31 · KAL ws ● · PMUS poll ● · KILL off ──────────────┐
    │ OPPORTUNITIES               ask sum  edge/set  size  age  note  │ ACCOUNTS  cash  risk  2% cap  │
    │ nba-…-sas-nyk | NYK K-yes…   99.0¢    -1.4¢      -   0.3s       │ POSITIONS                     │
    │ ORDERS                                                          │ RISK (day P&L vs loss limit)  │
    │ EVENTS                                                                                        │
    └───────────────────────────────────────────────────────────────────────────────────────────────┘

The dashboard only reads :meth:`Engine.snapshot`; it never touches orders.
"""
from __future__ import annotations

import time
from decimal import Decimal

from rich import box
from rich.console import Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..core.money import cents, usd
from ..core.types import OrderStatus

GREEN, RED, AMBER, DIM, CYAN = "green3", "red1", "orange1", "grey50", "cyan"


def _money(x: Decimal | None) -> Text:
    if x is None:
        return Text("-", style=DIM)
    return Text(usd(x), style=GREEN if x > 0 else RED if x < 0 else "")


def _edge(x: Decimal | None) -> Text:
    if x is None:
        return Text("-", style=DIM)
    return Text(cents(x), style=f"bold {GREEN}" if x > 0 else RED if x < -Decimal("0.02") else AMBER)


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def header(snap: dict) -> Panel:
    t = Text()
    t.append(" ARBTRADE ", style="bold black on cyan")
    live = snap["mode"] == "live"
    t.append(f" {snap['mode'].upper()} ", style="bold white on red3" if live else "bold black on yellow3")
    t.append(f"  {time.strftime('%H:%M:%S', time.localtime(snap['now']))}  up {_clock(snap['uptime'])}  ")
    for st in snap["feeds"]:
        age = snap["now"] - st.last_message if st.last_message else None
        ok = st.connected and age is not None and age < 5
        t.append(f" {st.venue.short} {st.kind} ")
        t.append("●", style=GREEN if ok else AMBER if st.connected else RED)
        t.append(f" {st.messages:,}", style=DIM)
        if st.gaps:
            t.append(f" gaps {st.gaps}", style=AMBER)
    t.append("   ")
    if snap["kill"]:
        t.append(f" KILL ON: {snap['kill_reason'][:60]} ", style="bold white on red3")
    else:
        t.append(" KILL off ", style=f"bold {GREEN}")
    s = snap["stats"]
    t.append(f"   books {s.book_updates:,}  intents {s.intents:,}  errors {s.errors}", style=DIM)
    return Panel(t, box=box.HEAVY, style=CYAN, padding=(0, 1))


def opportunities(snap: dict) -> Panel:
    tbl = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}", pad_edge=False)
    for col, kw in [("set", {"ratio": 3, "overflow": "ellipsis", "no_wrap": True, "min_width": 18}), ("ask sum", {"justify": "right"}),
                    ("edge 1", {"justify": "right"}), ("best", {"justify": "right"}), ("size", {"justify": "right"}),
                    ("age", {"justify": "right"}), ("note", {"ratio": 2, "overflow": "ellipsis", "no_wrap": True})]:
        tbl.add_column(col, **kw)
    rows = []
    for strat in snap["strategies"]:
        for r in strat.monitor():
            rows.append(r)
    rows.sort(key=lambda r: r.edge_1 if r.edge_1 is not None else Decimal(-9), reverse=True)
    for r in rows[:18]:
        best = r.best
        tbl.add_row(r.name, cents(r.ask_sum) if r.ask_sum is not None else "-", _edge(r.edge_1),
                    _edge(best.edge_per_set if best else None), str(best.quantity) if best else "-",
                    f"{r.age_s:.1f}s" if r.ask_sum is not None else "-", Text(r.note, style=DIM))
    games = [g for s in snap["strategies"] if hasattr(s, "rows") for g in s.rows()]
    body = [tbl]
    if games:
        g = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}")
        for col in ("game", "teams", "state", "note"):
            g.add_column(col, overflow="ellipsis", no_wrap=True)
        for r in games[:10]:
            g.add_row(r["event"], r["teams"], r["state"], Text(r["note"], style=DIM))
        body.append(g)
    if not rows and not games:
        body = [Text("waiting for order books...", style=DIM)]
    title = f"OPPORTUNITIES  [dim]{len(rows)} sets · edge after fees, walked through the book[/]"
    return Panel(Group(*body), title=title, title_align="left", border_style=CYAN)


def accounts(snap: dict) -> Panel:
    tbl = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}", padding=(0, 1), pad_edge=False)
    for col in ("", "cash", "at risk", "2% cap", "day P&L", "limit"):
        tbl.add_column(col, justify="left" if not col else "right", no_wrap=True, min_width=4 if not col else 7)
    for v, a in snap["venues"].items():
        limit = a["loss_limit"]
        day = a["day_pnl"]
        style = RED if limit is not None and day <= -limit * Decimal("0.8") else ""
        tbl.add_row(Text(v.short, style="bold"), usd(a["cash"]), usd(a["exposure"]), usd(a["risk_cap"]),
                    Text(usd(day), style=style or (GREEN if day > 0 else RED if day < 0 else "")),
                    usd(-limit) if limit is not None else Text("unset", style=AMBER))
    pos = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}")
    for col in ("market", "held", "qty", "avg", "cost"):
        pos.add_column(col, justify="right" if col in ("qty", "avg", "cost") else "left",
                       overflow="ellipsis", no_wrap=True)
    n = 0
    for v, a in snap["venues"].items():
        for p in a["positions"]:
            held = p.held
            avg = p.avg_yes if held and held.value == "yes" else (1 - p.avg_yes)
            pos.add_row(f"{v.short} {p.key.market}", held.value.upper() if held else "-", str(p.contracts),
                        cents(avg, 0), usd(p.cost))
            n += 1
    body = [tbl, Text("POSITIONS", style=f"bold {CYAN}"), pos if n else Text("flat", style=DIM)]
    return Panel(Group(*body), title="ACCOUNTS & RISK", title_align="left", border_style=CYAN)


def orders(snap: dict) -> Panel:
    tbl = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}")
    for col in ("time", "side", "instrument", "px", "qty", "filled", "status", "ms", "why"):
        tbl.add_column(col, overflow="ellipsis", no_wrap=True,
                       justify="right" if col in ("px", "qty", "filled", "ms") else "left")
    colors = {OrderStatus.FILLED: GREEN, OrderStatus.REJECTED: RED, OrderStatus.UNKNOWN: f"bold {RED}",
              OrderStatus.OPEN: CYAN, OrderStatus.PARTIALLY_FILLED: AMBER, OrderStatus.CANCELED: DIM}
    for o in reversed(snap["recent_orders"]):
        r = o.request
        tbl.add_row(time.strftime("%H:%M:%S", time.localtime(o.created)), r.side.value.upper(), str(r.instrument),
                    cents(r.price, 0), str(r.quantity), str(o.filled),
                    Text(o.status.value, style=colors.get(o.status, "")),
                    f"{o.acked_latency_ms:.0f}" if o.acked_latency_ms is not None else "-",
                    Text(o.reject_reason or r.purpose.value, style=DIM))
    return Panel(tbl if snap["recent_orders"] else Text("no orders yet", style=DIM),
                 title=f"ORDERS  [dim]{len(snap['orders'])} working[/]", title_align="left", border_style=CYAN)


def events(snap: dict) -> Panel:
    lines = Text()
    for e in snap["events"]:
        style = (f"bold {RED}" if any(k in e for k in ("ERROR", "KILL", "NAKED", "UNKNOWN")) else
                 GREEN if "FILL" in e or "COMPLETE" in e else AMBER if "REJECTED" in e else "")
        lines.append(e + "\n", style=style)
    return Panel(lines, title="EVENTS", title_align="left", border_style=CYAN)


def render_detail(snap: dict) -> Layout:
    root = Layout()
    root.split_column(Layout(header(snap), size=3), Layout(name="body"), Layout(events(snap), size=10))
    root["body"].split_row(Layout(name="left", ratio=3), Layout(accounts(snap), ratio=2, minimum_size=52))
    root["body"]["left"].split_column(Layout(opportunities(snap), ratio=3), Layout(orders(snap), ratio=2))
    return root


# ====================================================================== the simple screen (default)
SIMPLE_ROWS = 5
SIMPLE_EVENTS = 6


def _verdict(r) -> Text:
    """One plain phrase for an opportunity row."""
    if r.ask_sum is None:
        return Text("waiting for prices", style=DIM)
    best = r.best
    if best is not None and best.quantity > 0 and best.edge_per_set > 0:
        return Text(f"WORTH IT: {best.quantity} sets, {cents(best.edge_per_set)} each", style=f"bold {GREEN}")
    if r.edge_1 is not None and r.edge_1 > 0:
        return Text("small gap, too few contracts at that price", style=AMBER)
    return Text("not worth it after fees", style=DIM)


def simple_status(snap: dict) -> Text:
    t = Text()
    live = snap["mode"] == "live"
    t.append(" REAL MONEY " if live else " PRACTICE (no real money) ", style="bold white on red3" if live else "bold black on yellow3")
    t.append(f"   running {_clock(snap['uptime'])}   prices: ")
    for st in snap["feeds"]:
        age = snap["now"] - st.last_message if st.last_message else None
        ok = st.connected and age is not None and age < 5
        t.append(f"{st.venue.label} ")
        t.append("live  " if ok else "slow  " if st.connected else "DOWN  ", style=GREEN if ok else AMBER if st.connected else f"bold {RED}")
    if snap["kill"]:
        t.append(" STOPPED: " + snap["kill_reason"][:50] + " ", style="bold white on red3")
    else:
        t.append("trading allowed", style=GREEN)
    return t


def simple_chances(snap: dict) -> Panel:
    rows = [r for strat in snap["strategies"] for r in strat.monitor()]
    rows.sort(key=lambda r: r.edge_1 if r.edge_1 is not None else Decimal(-9), reverse=True)
    tbl = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}", pad_edge=False)
    tbl.add_column("game", ratio=3, overflow="ellipsis", no_wrap=True)
    tbl.add_column("both sides cost", justify="right")
    tbl.add_column("profit per $1 set", justify="right")
    tbl.add_column("verdict", ratio=3, overflow="ellipsis", no_wrap=True)
    for r in rows[:SIMPLE_ROWS]:
        tbl.add_row(r.name, cents(r.ask_sum) if r.ask_sum is not None else "-", _edge(r.edge_1), _verdict(r))
    games = [g for s in snap["strategies"] if hasattr(s, "rows") for g in s.rows()]
    busy = [g for g in games if g["state"] in ("triggered", "holding")]
    body: list = [tbl] if rows else []
    if games:
        g = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}", pad_edge=False)
        g.add_column("game", overflow="ellipsis", no_wrap=True)
        g.add_column("status", overflow="ellipsis", no_wrap=True)
        for r in (busy or games)[:SIMPLE_ROWS]:
            g.add_row(r["teams"], Text(r["state"] + (f": {r['note']}" if r["note"] else ""), style=GREEN if r["state"] == "holding" else ""))
        body.append(g)
        body.append(Text(f"watching {len(games)} games, {len(busy)} with a bet", style=DIM))
    if not body:
        body = [Text("waiting for prices...", style=DIM)]
    hidden = max(0, len(rows) - SIMPLE_ROWS)
    title = "BEST CHANCES RIGHT NOW" + (f"  [dim]top {SIMPLE_ROWS} of {len(rows)}[/]" if hidden else "")
    note = Text("A set = one of each side; one side always pays $1. Profit is after both sites' fees.", style=DIM)
    return Panel(Group(*body, note), title=title, title_align="left", border_style=CYAN)


def simple_money(snap: dict) -> Panel:
    tbl = Table(box=box.SIMPLE_HEAD, expand=True, header_style=f"bold {CYAN}", pad_edge=False)
    for col in ("site", "cash", "in bets", "today", "cap/trade"):
        tbl.add_column(col, justify="left" if col == "site" else "right", no_wrap=True)
    for v, a in snap["venues"].items():
        day = a["day_pnl"]
        tbl.add_row({"kalshi": "Kalshi", "polymarket_us": "Poly US"}.get(v.value, v.label), usd(a["cash"]), usd(a["exposure"]), Text(usd(day), style=GREEN if day > 0 else RED if day < 0 else ""),
                    usd(a["risk_cap"]))
    filled = sum(1 for o in snap["recent_orders"] if o.status is OrderStatus.FILLED)
    return Panel(Group(tbl, Text(f"{len(snap['orders'])} orders waiting, {filled} of the last {len(snap['recent_orders'])} filled", style=DIM)),
                 title="YOUR MONEY", title_align="left", border_style=CYAN)


def simple_events(snap: dict) -> Panel:
    lines = Text()
    evs = snap["events"][-SIMPLE_EVENTS:]
    for e in evs:
        style = (f"bold {RED}" if any(k in e for k in ("ERROR", "KILL", "NAKED", "UNKNOWN")) else
                 GREEN if "FILL" in e or "COMPLETE" in e else "")
        lines.append(e + "\n", style=style)
    if not evs:
        lines.append("nothing yet", style=DIM)
    return Panel(lines, title="WHAT JUST HAPPENED", title_align="left", border_style=CYAN)


def render(snap: dict) -> Layout:
    root = Layout()
    root.split_column(Layout(Panel(simple_status(snap), box=box.HEAVY, style=CYAN, padding=(0, 1)), size=3),
                      Layout(simple_chances(snap), ratio=3),
                      Layout(name="low", ratio=2),
                      Layout(Text(" Ctrl+C stops.  arb kill stops all trading.  --detail shows the full trader's screen.", style=DIM), size=1))
    root["low"].split_row(Layout(simple_money(snap), ratio=1, minimum_size=56), Layout(simple_events(snap), ratio=1))
    return root
