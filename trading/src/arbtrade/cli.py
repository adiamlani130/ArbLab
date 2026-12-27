"""``arb``: the command line for the trading system.

    arb init                         create ~/.arbtrade with config, secrets and pairs templates
    arb doctor                       check config, key files, permissions and connectivity
    arb book kalshi:KXNBAGAME-26DEC25SASNYK-NYK      print a live order book
    arb pairs discover --league nba  match today's Kalshi games to Polymarket US markets
    arb pairs list | arb pairs verify <id>
    arb scan  STRATEGY.arblab.json   watch opportunities live; never sends an order
    arb run   STRATEGY.arblab.json   paper trade (default) with the live dashboard
    arb run   STRATEGY.arblab.json --live          real orders, after every gate passes
    arb record STRATEGY.arblab.json --minutes 60   save the books to a tape
    arb replay TAPE.jsonl.gz STRATEGY.arblab.json  rerun a strategy on a tape, instantly
    arb status | arb positions | arb cancel-all
    arb kill on "reason" | arb kill off | arb kill status
    arb journal tail | arb journal verify
    arb paper reset

Nothing here needs Claude or any other service: it is a plain program you run in a terminal.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import time
from importlib import resources
from pathlib import Path

from rich.console import Console
from rich.table import Table

from . import __version__
from .config import Config, home, load_config, load_secrets
from .core.money import cents, usd
from .core.tty import confirm_at_keyboard
from .core.types import MarketKey, Outcome, Venue
from .journal import Journal
from .risk.killswitch import KillSwitch

console = Console()


# ====================================================================== helpers
def _home(args) -> Path:
    return Path(args.home).expanduser() if getattr(args, "home", None) else home()


def _cfg(args) -> Config:
    cfg = load_config(_home(args) / "config.toml")
    for w in cfg.warnings:
        console.print(f"[orange1]config warning:[/] {w}")
    return cfg


def _ok(flag: bool) -> str:
    return "[green3]✓[/]" if flag else "[red1]✗[/]"


async def _load_strategies(paths: list[str], cfg: Config, hdir: Path):
    from .strategy.loader import load
    from .universe import PublicData
    out = []
    async with PublicData(cfg.endpoints) as pub:
        for p in paths:
            l = await load(p, home=hdir, public=pub, now=time.time())
            for w in l.warnings:
                console.print(f"[orange1]{l.strategy.name}:[/] {w}")
            console.print(f"[cyan]loaded[/] {l.strategy.describe()}  ({len(l.strategy.markets())} markets)")
            out.append(l)
    return out


def _install_signals(engine) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, engine.stop)
        except NotImplementedError:   # Windows
            pass


async def _run_engine(engine, *, dashboard: bool, minutes: float | None, detail: bool = False) -> None:
    _install_signals(engine)
    duration = minutes * 60 if minutes else None
    if not dashboard:
        await engine.run(duration_s=duration)
        return
    from rich.live import Live

    from .ui.dashboard import render, render_detail
    if detail:
        render = render_detail
    task = asyncio.create_task(engine.run(duration_s=duration))
    with Live(render(engine.snapshot()), console=console, screen=True, refresh_per_second=4) as live:
        while not task.done():
            live.update(render(engine.snapshot()))
            await asyncio.sleep(0.25)
    await task


# ====================================================================== commands
def cmd_init(args) -> int:
    hdir = _home(args)
    hdir.mkdir(parents=True, exist_ok=True)
    os.chmod(hdir, 0o700)
    tpl = resources.files("arbtrade") / "templates"
    for name in ("config.toml", "secrets.toml", "pairs.toml"):
        dest = hdir / name
        if dest.exists():
            console.print(f"  kept     {dest}")
            continue
        dest.write_text((tpl / name).read_text())
        if name == "secrets.toml":
            os.chmod(dest, 0o600)
        console.print(f"  created  {dest}")
    console.print(f"\nNext: put your keys in [bold]{hdir / 'secrets.toml'}[/] and run [bold]arb doctor[/].")
    return 0


def cmd_doctor(args) -> int:
    hdir = _home(args)
    cfg = _cfg(args)
    problems = 0
    console.print(f"[bold]arbtrade {__version__}[/]  home: {hdir}")
    console.print(f"{_ok(cfg.path is not None)} config.toml {'found' if cfg.path else 'missing (defaults in use; run arb init)'}")
    console.print(f"   mode: [bold]{cfg.mode}[/]   venues: {', '.join(v.label for v in cfg.venues)}")
    try:
        secrets = load_secrets(hdir / "secrets.toml")
        console.print(f"{_ok(True)} secrets.toml readable and private")
    except PermissionError as e:
        console.print(f"{_ok(False)} {e}")
        return 1
    except Exception as e:  # noqa: BLE001
        console.print(f"{_ok(False)} secrets: {e}")
        return 1
    for v in cfg.venues:
        has = secrets.has(v)
        console.print(f"{_ok(has)} {v.label} keys {'set' if has else 'not set (paper and public data still work)'}")
    blockers = cfg.live_blockers()
    console.print(f"{_ok(not blockers)} live prerequisites" + ("" if not blockers else ": set " + ", ".join(blockers)))
    kill = KillSwitch(hdir / "KILL")
    console.print(f"{_ok(not kill.is_on())} kill switch {'ON: ' + kill.reason() if kill.is_on() else 'off'}")

    async def probe():
        nonlocal problems
        from .universe import PublicData
        async with PublicData(cfg.endpoints) as pub:
            try:
                await pub.kalshi_series_fee("KXNBAGAME")
                console.print(f"{_ok(True)} Kalshi public API reachable")
            except Exception as e:  # noqa: BLE001
                problems += 1
                console.print(f"{_ok(False)} Kalshi public API: {e}")
            try:
                await pub.poly.request("GET", "/v1/markets", params={"limit": 1})
                console.print(f"{_ok(True)} Polymarket US public API reachable")
            except Exception as e:  # noqa: BLE001
                problems += 1
                console.print(f"{_ok(False)} Polymarket US public API: {e}")
        # Authenticated, read-only: balance. Proves the key works without placing anything.
        for v in cfg.venues:
            if not secrets.has(v):
                continue
            try:
                if v is Venue.KALSHI:
                    from .venues.kalshi import KalshiVenue
                    gw = KalshiVenue(cfg.endpoints.kalshi_rest, cfg.endpoints.kalshi_ws, secrets.kalshi)
                else:
                    from .venues.polymarket_us import PolymarketUSVenue
                    gw = PolymarketUSVenue(cfg.endpoints.polymarket_us_api, cfg.endpoints.polymarket_us_ws,
                                           secrets.polymarket_us)
                bal = await gw.balance()
                await gw.close()
                console.print(f"{_ok(True)} {v.label} key works (read-only balance check: {usd(bal.cash)})")
            except Exception as e:  # noqa: BLE001
                problems += 1
                console.print(f"{_ok(False)} {v.label} key check failed: {e}")

    if not args.offline:
        asyncio.run(probe())
    return 1 if problems else 0


def cmd_book(args) -> int:
    cfg = _cfg(args)
    venue, market = args.market.split(":", 1)
    key = MarketKey(Venue(venue), market.rsplit(":", 1)[0] if market.endswith((":yes", ":no")) else market)

    async def go():
        from .marketdata.feeds import KalshiPollingFeed, MarketData, PolymarketUSPollingFeed
        md = MarketData()
        feed = (KalshiPollingFeed(md, [key.market], cfg.endpoints.kalshi_rest) if key.venue is Venue.KALSHI else
                PolymarketUSPollingFeed(md, [key.market], cfg.endpoints.polymarket_us_public))
        await feed.poll_once()
        return md.book(key)

    book = asyncio.run(go())
    if book is None or book.is_empty:
        console.print("empty book (closed market, wrong id, or no orders)")
        return 1
    for outcome in (Outcome.YES, Outcome.NO):
        t = Table(title=f"{key} {outcome.value.upper()}", show_lines=False)
        t.add_column("bid qty", justify="right"); t.add_column("bid", justify="right")
        t.add_column("ask", justify="right"); t.add_column("ask qty", justify="right")
        bids, asks = book.bids(outcome)[: args.depth], book.asks(outcome)[: args.depth]
        for i in range(max(len(bids), len(asks))):
            b = bids[i] if i < len(bids) else None
            a = asks[i] if i < len(asks) else None
            t.add_row(str(b.size) if b else "", cents(b.price, 0) if b else "",
                      cents(a.price, 0) if a else "", str(a.size) if a else "")
        console.print(t)
    return 0


def cmd_pairs(args) -> int:
    from .pairs import load_pairs, mark_verified, match_game, merge_pairs, save_pairs
    hdir = _home(args)
    path = hdir / "pairs.toml"
    pairs = load_pairs(path)
    header = "# Pairs of the same game on Kalshi and Polymarket US. Edit by hand or with `arb pairs`."

    if args.action == "list":
        t = Table()
        for c in ("id", "kalshi A / B", "polymarket us", "YES is", "verified"):
            t.add_column(c)
        for p in pairs:
            t.add_row(p.id, f"{p.kalshi_a}\n{p.kalshi_b}", p.polymarket_us,
                      p.team_a if p.polymarket_yes == "a" else p.team_b, _ok(p.verified))
        console.print(t if pairs else f"no pairs yet in {path}; run `arb pairs discover`")
        return 0

    cfg = _cfg(args)
    if args.action == "discover":
        from .universe import PublicData

        async def go():
            from .strategy.loader import import_arblab
            try:
                series = {lg: import_arblab().leagues.LEAGUES[lg].series for lg in args.league}
            except (ImportError, KeyError):
                series = {lg: f"KX{lg.upper()}GAME" for lg in args.league}
            found, missing = [], []
            async with PublicData(cfg.endpoints) as pub:
                poly = await pub.poly_markets(market_types="moneyline")
                for lg, s in series.items():
                    for ev in await pub.kalshi_events(s):
                        p = match_game(lg, ev, poly)
                        (found if p else missing).append(p or ev.get("event_ticker", "?"))
            return found, missing

        found, missing = asyncio.run(go())
        merged = merge_pairs(pairs, found)
        save_pairs(path, merged, header)
        console.print(f"matched {len(found)} games ({len(merged) - len(pairs)} new) -> {path}")
        if missing:
            console.print(f"[dim]no Polymarket US match for {len(missing)}: {', '.join(missing[:12])}"
                          f"{' ...' if len(missing) > 12 else ''}[/]")
        console.print("New pairs are [bold]unverified[/]: check each with `arb pairs verify <id>` before live use.")
        return 0

    if args.action == "verify":
        pair = next((p for p in pairs if p.id == args.id), None)
        if pair is None:
            console.print(f"no pair {args.id!r} in {path}")
            return 1
        from .universe import PublicData

        async def rules():
            async with PublicData(cfg.endpoints) as pub:
                ka, kb = await pub.kalshi_market(pair.kalshi_a), await pub.kalshi_market(pair.kalshi_b)
                try:
                    pm = await pub.poly_market(pair.polymarket_us)
                except Exception as e:  # noqa: BLE001
                    pm = {"description": f"(could not load: {e})"}
                return ka, kb, pm

        ka, kb, pm = asyncio.run(rules())
        console.rule(f"[bold]{pair.id}[/]  {pair.title}")
        for label, m in (("Kalshi A " + pair.team_a, ka), ("Kalshi B " + pair.team_b, kb)):
            console.print(f"[cyan]{label}[/]  {m.get('ticker')}  YES = {m.get('yes_sub_title')}")
            console.print(f"  {m.get('rules_primary', '')}\n  [dim]{m.get('rules_secondary', '')}[/]")
        yes_team = pair.team_a if pair.polymarket_yes == "a" else pair.team_b
        console.print(f"[cyan]Polymarket US[/]  {pair.polymarket_us}  (we assume YES = {yes_team})")
        console.print(f"  {pm.get('title', '')}  outcome: {pm.get('outcome', '')}\n  [dim]{pm.get('description', '')}[/]")
        console.print("\nComplete sets this pair creates (each must pay exactly $1 whatever happens):")
        for s in pair.sets():
            console.print(f"  • {s.name}:  " + "  +  ".join(str(l) for l in s.legs))
        console.print("\n[bold]Check[/]: same game and date, YES side is right, and both venues settle a "
                      "postponed, cancelled or tied game the same way.")
        if not confirm_at_keyboard("Type 'yes' to mark this pair verified: "):
            console.print("not verified")
            return 1
        save_pairs(path, mark_verified(pairs, pair.id), header)
        console.print(f"[green3]verified[/] {pair.id}")
        return 0
    return 2


def cmd_scan(args) -> int:
    return _run(args, observe=True)


def cmd_run(args) -> int:
    return _run(args, observe=False)


def _run(args, *, observe: bool) -> int:
    from .engine import Engine, LiveNotAllowed, live_gate
    hdir = _home(args)
    cfg = _cfg(args)
    if observe or not args.live:
        if cfg.live and not observe:
            console.print("[orange1]config says live, but --live was not given: running in PAPER mode[/]")
        cfg.mode = "paper"
    elif not cfg.live:
        console.print("[red1]--live needs mode = \"live\" in config.toml as well.[/]")
        return 2
    secrets = load_secrets(hdir / "secrets.toml")

    async def main():
        strategies = await _load_strategies(args.strategy, cfg, hdir)
        confirmed = False
        if cfg.live:
            blockers = live_gate(cfg, secrets, strategies, live_confirmed=True)   # show them all before asking
            if blockers:
                console.print("[red1]live trading is blocked:[/]\n  - " + "\n  - ".join(blockers))
                return 2
            console.print("[bold white on red3] LIVE [/] real orders on " + ", ".join(v.label for v in cfg.venues))
            confirmed = confirm_at_keyboard("Type 'yes' to start live trading: ")
            if not confirmed:
                console.print("not started")
                return 1
        try:
            engine = Engine(cfg, strategies, secrets=secrets, home=hdir, live_confirmed=confirmed, observe=observe)
        except LiveNotAllowed as e:
            console.print(f"[red1]{e}[/]")
            return 2
        if args.record:
            from .marketdata.tape import TapeRecorder
            rec = TapeRecorder(Path(args.record), depth=getattr(args, "depth", None) or 10)
            engine.md.subscribe(rec)
        try:
            await _run_engine(engine, dashboard=not args.headless, minutes=args.minutes, detail=getattr(args, "detail", False))
        finally:
            if args.record:
                rec.close()                              # writes the gzip trailer, so the tape is a whole file
                console.print(f"tape: {rec.lines:,} changed books written of {rec.seen:,} updates "
                              f"({Path(args.record).stat().st_size / 1e6:,.1f} MB) -> {args.record}")
        _summary(engine)
        return 0

    return asyncio.run(main())


def _summary(engine) -> None:
    snap = engine.snapshot()
    t = Table(title=f"session summary ({snap['mode']})")
    for c in ("venue", "cash", "at risk", "realized", "fees", "day P&L"):
        t.add_column(c, justify="right" if c != "venue" else "left")
    for v, a in snap["venues"].items():
        t.add_row(v.label, usd(a["cash"]), usd(a["exposure"]), usd(a["realized"]), usd(a["fees"]), usd(a["day_pnl"]))
    console.print(t)
    for s in engine.strategies:
        st = getattr(s, "stats", None)
        if st:
            console.print(f"{s.name}: {st.signals} signals, {st.executions} executions "
                          f"({st.complete} complete, {st.missed} missed, {st.unwound} unwound, {st.naked} naked), "
                          f"P&L {usd(st.pnl)}")
    console.print(f"journal: {engine.journal.path}")


def cmd_record(args) -> int:
    args.live, args.headless = False, True
    if not args.record:
        args.record = str(_home(args) / "tapes" / time.strftime("tape-%Y%m%d-%H%M%S.jsonl.gz"))
        Path(args.record).parent.mkdir(parents=True, exist_ok=True)
    console.print(f"recording books to {args.record} for {args.minutes} minutes (Ctrl-C to stop)")
    return _run(args, observe=True)


def cmd_replay(args) -> int:
    from .core.clock import SimClock
    from .engine import Engine
    from .marketdata.feeds import MarketData
    from .marketdata.tape import replay
    from .strategy.loader import load

    hdir = Path(args.workdir or (_home(args) / "replay"))
    if hdir.exists():
        shutil.rmtree(hdir)
    hdir.mkdir(parents=True)
    cfg = _cfg(args)
    cfg.mode = "paper"
    for v in cfg.paper.latency_s:
        cfg.paper.latency_s[v] = 0.0

    async def main():
        clock = SimClock(0)
        md = MarketData(clock)
        strategies = [await load(p, home=_home(args), now=0) for p in args.strategy]
        engine = Engine(cfg, strategies, home=hdir, clock=clock, md=md, feeds=False)
        await engine.start_strategies()
        n = await replay(Path(args.tape), md, clock)
        await asyncio.sleep(0)
        pending = [t for t in engine._tasks]
        if pending:
            await asyncio.wait(pending, timeout=30)
        console.print(f"replayed {n:,} book updates")
        _summary(engine)

    asyncio.run(main())
    return 0


def cmd_status(args) -> int:
    hdir = _home(args)
    cfg = _cfg(args)
    kill = KillSwitch(hdir / "KILL")
    console.print(f"mode: [bold]{cfg.mode}[/]   kill switch: {'[red1]ON[/] ' + kill.reason() if kill.is_on() else 'off'}")
    paper = hdir / "paper.json"
    if paper.exists():
        from .oms.portfolio import Account
        raw = json.loads(paper.read_text())
        t = Table(title="paper ledger")
        for c in ("venue", "cash", "at risk", "realized", "fees", "positions"):
            t.add_column(c)
        for d in raw.get("accounts", {}).values():
            a = Account.from_dict(d)
            t.add_row(a.venue.label, usd(a.cash), usd(a.exposure()), usd(a.realized), usd(a.fees),
                      ", ".join(f"{p.key.market} {p.net_yes:+}" for p in a.open_positions()) or "-")
        console.print(t)
    j = hdir / f"journal-{cfg.mode}.jsonl"
    if j.exists():
        console.print(f"\nlast journal records ({j.name}):")
        for rec in Journal(j).tail(args.n):
            console.print(f"  {time.strftime('%m-%d %H:%M:%S', time.localtime(rec['ts']))}  {rec['kind']:<16} "
                          f"[dim]{json.dumps(rec['data'])[:110]}[/]")
    return 0


def cmd_positions(args) -> int:
    """Live positions straight from the venues (read-only)."""
    cfg, hdir = _cfg(args), _home(args)
    secrets = load_secrets(hdir / "secrets.toml")

    async def go():
        from .venues.kalshi import KalshiVenue
        from .venues.polymarket_us import PolymarketUSVenue
        for v in cfg.venues:
            if not secrets.has(v):
                console.print(f"{v.label}: no keys")
                continue
            gw = (KalshiVenue(cfg.endpoints.kalshi_rest, cfg.endpoints.kalshi_ws, secrets.kalshi) if v is Venue.KALSHI
                  else PolymarketUSVenue(cfg.endpoints.polymarket_us_api, cfg.endpoints.polymarket_us_ws,
                                         secrets.polymarket_us))
            bal, pos = await gw.balance(), await gw.positions()
            await gw.close()
            console.print(f"[bold]{v.label}[/]  cash {usd(bal.cash)}")
            for p in pos:
                console.print(f"  {p.key.market}  net YES {p.net_yes:+}  cost {usd(p.cost)}")

    asyncio.run(go())
    return 0


def cmd_cancel_all(args) -> int:
    cfg, hdir = _cfg(args), _home(args)
    secrets = load_secrets(hdir / "secrets.toml")

    async def go():
        from .venues.kalshi import KalshiVenue
        from .venues.polymarket_us import PolymarketUSVenue
        for v in cfg.venues:
            if not secrets.has(v):
                continue
            gw = (KalshiVenue(cfg.endpoints.kalshi_rest, cfg.endpoints.kalshi_ws, secrets.kalshi) if v is Venue.KALSHI
                  else PolymarketUSVenue(cfg.endpoints.polymarket_us_api, cfg.endpoints.polymarket_us_ws,
                                         secrets.polymarket_us))
            n = await gw.cancel_all()
            await gw.close()
            console.print(f"{v.label}: cancelled {n} resting orders")
        Journal(hdir / "journal-live.jsonl").record("cancel_all_manual")

    asyncio.run(go())
    return 0


def cmd_kill(args) -> int:
    hdir = _home(args)
    kill = KillSwitch(hdir / "KILL")
    if args.action == "on":
        kill.trip(" ".join(args.reason) or "manual", by="cli")
        console.print("[red1]kill switch ON[/]: running engines cancel resting orders and stop opening positions")
    elif args.action == "off":
        if not kill.is_on():
            console.print("kill switch is already off")
            return 0
        console.print(f"kill switch reason: {kill.reason()}")
        if kill.reset():
            console.print("[green3]kill switch off[/]")
        else:
            console.print("still on (needs 'yes' typed at the keyboard)")
            return 1
    else:
        console.print(f"kill switch {'[red1]ON[/]: ' + kill.reason() if kill.is_on() else 'off'}")
    return 0


def cmd_journal(args) -> int:
    hdir = _home(args)
    cfg = _cfg(args)
    path = Path(args.file) if args.file else hdir / f"journal-{cfg.mode}.jsonl"
    if args.action == "verify":
        res = Journal.verify(path)
        if res.ok:
            console.print(f"[green3]intact[/]: {res.records:,} records, hash chain unbroken ({path})")
            return 0
        console.print(f"[red1]TAMPERED or corrupt[/] at line {res.first_bad_line}: {res.problem}")
        return 1
    for rec in Journal(path).tail(args.n):
        console.print(f"{rec['seq']:>6}  {time.strftime('%m-%d %H:%M:%S', time.localtime(rec['ts']))}  "
                      f"{rec['kind']:<18} [dim]{json.dumps(rec['data'])[:140]}[/]")
    return 0


def cmd_paper(args) -> int:
    hdir = _home(args)
    p = hdir / "paper.json"
    if p.exists():
        p.rename(hdir / time.strftime("paper-%Y%m%d-%H%M%S.json"))
    console.print("paper ledger reset (old ledger kept beside it); next run starts from the configured bankroll")
    return 0


# ====================================================================== parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="arb", description="Event-driven trading system for Kalshi and Polymarket US.")
    ap.add_argument("--home", help="settings folder (default ~/.arbtrade or $ARBTRADE_HOME)")
    ap.add_argument("--version", action="version", version=f"arbtrade {__version__}")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the settings folder").set_defaults(fn=cmd_init)
    p = sub.add_parser("doctor", help="check setup, keys and connectivity")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("book", help="print a live order book")
    p.add_argument("market", help="venue:market, e.g. kalshi:KXNBAGAME-26DEC25SASNYK-NYK")
    p.add_argument("--depth", type=int, default=8)
    p.set_defaults(fn=cmd_book)

    p = sub.add_parser("pairs", help="discover, list and verify cross-venue pairs")
    p.add_argument("action", choices=["discover", "list", "verify"])
    p.add_argument("id", nargs="?")
    p.add_argument("--league", nargs="+", default=["nba", "nhl", "nfl", "ncaab"])
    p.set_defaults(fn=cmd_pairs)

    for name, fn, helptext in (("scan", cmd_scan, "watch opportunities; never trades"),
                               ("run", cmd_run, "paper trade (default) or trade live")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("strategy", nargs="+", help="*.arblab.json strategy files")
        p.add_argument("--live", action="store_true", help="real orders (also needs mode = \"live\" in config)")
        p.add_argument("--headless", action="store_true", help="no dashboard; log to the journal only")
        p.add_argument("--detail", action="store_true", help="the full trader's screen instead of the simple one")
        p.add_argument("--minutes", type=float, help="stop after this many minutes")
        p.add_argument("--record", help="also save every book update to this tape file")
        p.add_argument("--depth", type=int, default=10, help="price levels per side to save on the tape (default 10)")
        p.set_defaults(fn=fn)

    p = sub.add_parser("record", help="record order books to a tape for replay")
    p.add_argument("strategy", nargs="+")
    p.add_argument("--minutes", type=float, default=60)
    p.add_argument("--record", help="tape path (default ~/.arbtrade/tapes/...)")
    p.add_argument("--depth", type=int, default=10, help="price levels per side to save (default 10)")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("replay", help="replay a tape through strategies, paper fills, instantly")
    p.add_argument("tape")
    p.add_argument("strategy", nargs="+")
    p.add_argument("--workdir", help="scratch folder for the replay's journal and ledger")
    p.set_defaults(fn=cmd_replay)

    p = sub.add_parser("status", help="mode, kill switch, paper ledger, recent journal")
    p.add_argument("-n", type=int, default=10)
    p.set_defaults(fn=cmd_status)
    sub.add_parser("positions", help="live balances and positions from the venues").set_defaults(fn=cmd_positions)
    sub.add_parser("cancel-all", help="cancel every resting order on every venue").set_defaults(fn=cmd_cancel_all)

    p = sub.add_parser("kill", help="kill switch: stop all trading at once")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("reason", nargs="*")
    p.set_defaults(fn=cmd_kill)

    p = sub.add_parser("journal", help="read or verify the tamper-evident journal")
    p.add_argument("action", choices=["tail", "verify"])
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--file")
    p.set_defaults(fn=cmd_journal)

    p = sub.add_parser("paper", help="paper ledger tools")
    p.add_argument("action", choices=["reset"])
    p.set_defaults(fn=cmd_paper)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        filename=str(_home(args) / "arbtrade.log") if _home(args).exists() else None,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.fn(args) or 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
