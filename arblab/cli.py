"""The `arblab` command.

  arblab backtest FILE.arblab.json      re-run an exported strategy on the stored prices
  arblab show FILE.arblab.json          check a strategy file and print what it does
  arblab scan                           sweep every open Kalshi + Polymarket market for locked arbitrage
  arblab watch --minutes 60             watch today's games live and log cross-venue locks (paper only)
  arblab watch-report                   what the watcher would have made
  arblab catalog                        the arbitrage patterns checked, why each must hold, and sources

Nothing here places an order or needs an API key. Live trading is the separate program in trading/.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .strategy import Strategy, StrategyError


def _cents(x: float) -> str:
    return "–" if x != x else f"{x:+.2f}c"


def cmd_show(a) -> int:
    s = Strategy.load(a.file)
    print(f"{s.name}  ({s.kind})")
    if s.kind == "game":
        print(" ", s.describe())
        print("  live-feedable:", "yes" if s.live_feedable else "no (uses a condition the live tape can't compute)")
    else:
        print(f"  {s.rule['strategy']} on {', '.join(s.leagues)}: {s.arb_options()}")
    bt = s.backtest
    if bt:
        print(f"  backtest when exported: {bt}")
    return 0


def cmd_backtest(a) -> int:
    s = Strategy.load(a.file)
    if s.kind == "game":
        from . import data
        games = [g for lg in s.leagues for g in data.load(lg)]
        bets = s.bets(games)
        net = sum(b["net"] for b in bets)
        print(f"{s.name}: {len(bets)} bets on {len(games)} games, net ${net:.2f} at $10 a bet")
    else:
        from . import arb
        games = arb.load(s.leagues, step=s.grid_seconds)
        o = s.arb_options()
        trades = arb.run(games, s.rule["strategy"], **o)
        r = arb.summary(trades, o.get("contracts", 10))
        if not r["n"]:
            print(f"{s.name}: no trades in {len(games)} games")
            return 0
        print(f"{s.name}: {r['n']} trades in {len(games)} games, {_cents(r['mean'])} per contract after fees "
              f"(95% range {_cents(r['lo'])} to {_cents(r['hi'])}), won {r['won']:.0%}")
        for d in range(4):
            if d == o.get("delay", 1):
                continue
            rd = arb.summary(arb.run(games, s.rule["strategy"], **{**o, "delay": d}), o.get("contracts", 10))
            print(f"  same rule, filled {d} sample(s) later: {rd['n']} trades, " + (_cents(rd["mean"]) if rd["n"] else "–"))
    bt = s.backtest
    if bt.get("trades") or bt.get("bets"):
        print(f"  exported backtest said: {bt}")
    return 0


def _bankroll(a):
    from .scan.bankroll import set_bankroll
    b = set_bankroll(a.kalshi_bankroll, a.poly_bankroll)
    print(f"sizing: 2% of ${b['kalshi']:.0f} Kalshi, ${b['poly']:.0f} Polymarket per leg")


def cmd_scan(a) -> int:
    _bankroll(a)
    from .scan.report import run
    p = run(Path(a.out).expanduser(), passes=a.passes, gap_min=a.gap, do_poly=not a.no_poly, log=print)
    print(p.read_text())
    print(f"report: {p}")
    return 0


def cmd_watch(a) -> int:
    _bankroll(a)
    from .scan.live import watch
    watch(Path(a.out).expanduser(), a.minutes, [x.strip() for x in a.sports.split(",") if x.strip()], a.pre_min,
          log=print, ladders=not a.no_ladders)
    return 0


def cmd_watch_report(a) -> int:
    from .scan.live import report
    print(report(Path(a.out).expanduser()))
    return 0


def cmd_catalog(a) -> int:
    from .scan.catalog import STRATEGIES
    for s in STRATEGIES:
        print(f"\n[{'scanned' if s['scanned'] else 'not scanned'}] {s['name']} ({s['venue']})")
        print(f"  why it must hold: {s['mechanism']}")
        print(f"  source: {s['source']}")
        if not s["scanned"]:
            print(f"  why not scanned: {s['why_not']}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="arblab", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    for name, fn, help_ in (("show", cmd_show, "check a strategy file and print what it does"),
                            ("backtest", cmd_backtest, "re-run an exported strategy on the stored prices")):
        c = sub.add_parser(name, help=help_)
        c.add_argument("file")
        c.set_defaults(fn=fn)

    def sizing(c):
        c.add_argument("--kalshi-bankroll", type=float, help="dollars on Kalshi, for the 2%% rule (or ARBLAB_KALSHI_BANKROLL)")
        c.add_argument("--poly-bankroll", type=float, help="dollars on Polymarket (or ARBLAB_POLY_BANKROLL)")

    c = sub.add_parser("scan", help="sweep every open market for locked arbitrage after fees")
    c.add_argument("--passes", type=int, default=3, help="sweeps; repeats show whether a hit lasts")
    c.add_argument("--gap", type=float, default=5.0, help="minutes between sweeps")
    c.add_argument("--no-poly", action="store_true", help="Kalshi only (faster)")
    c.add_argument("--out", default="reports/scan", help="report folder")
    sizing(c)
    c.set_defaults(fn=cmd_scan)

    c = sub.add_parser("watch", help="watch today's games live and log cross-venue locks (paper only)")
    c.add_argument("--minutes", type=float, default=60.0)
    c.add_argument("--sports", default="nba,nhl,ncaaf,ncaamb", help="comma list: " + ",".join(
        ["nba", "nfl", "nhl", "ncaaf", "ncaamb"]))
    c.add_argument("--pre-min", type=float, default=30.0, help="start watching a game this many minutes before it starts")
    c.add_argument("--no-ladders", action="store_true", help="skip winner vs spread vs total checks (fewer requests)")
    c.add_argument("--out", default="reports/watch", help="log folder (appends)")
    sizing(c)
    c.set_defaults(fn=cmd_watch)

    c = sub.add_parser("watch-report", help="what the watcher would have made")
    c.add_argument("--out", default="reports/watch")
    c.set_defaults(fn=cmd_watch_report)

    c = sub.add_parser("catalog", help="the arbitrage patterns checked and why each must hold")
    c.set_defaults(fn=cmd_catalog)
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    try:
        return a.fn(a)
    except StrategyError as e:
        print(f"arblab: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
