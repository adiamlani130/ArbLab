"""Run several scan passes, track which hits persist, write a dated report.

Outputs in OUT_DIR:
  arb_<date>.md        human report
  arb_<date>.csv       every row from every pass
  history.jsonl        one summary line per run (append-only), for trends
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from . import catalog
from .scan import BANKROLL, RISK, run_pass


def _key(r: dict) -> str:
    return r["strategy"] + "|" + re.sub(r" @\d+\.\d+", "", r["legs"])


def run(out_dir: Path, passes: int = 3, gap_min: float = 5.0, do_poly: bool = True, log=print) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows, stats = [], []
    for i in range(passes):
        if i:
            time.sleep(gap_min * 60)
        try:
            rows, st = run_pass(do_poly)
        except Exception as ex:  # one failed sweep (API outage, 429 storm) should not lose the others
            log(f"pass {i + 1}/{passes} failed: {ex}")
            continue
        log(f"pass {i + 1}/{passes}: {st['kalshi_events']} Kalshi events, {st['poly_events']} Polymarket events, "
            f"{len(rows)} rows with gross > 0")
        for r in rows:
            r["pass"] = i + 1
        all_rows += rows
        stats.append(st)
    if not stats:
        raise RuntimeError("every pass failed; see log")
    passes = len(stats)
    df = pd.DataFrame(all_rows)
    date = time.strftime("%Y-%m-%d")
    stamp = time.strftime("%Y-%m-%d_%H%M")
    if not df.empty:
        df["key"] = [_key(r) for r in all_rows]
        seen = df.groupby("key")["pass"].nunique()
        df["passes_seen"] = df.key.map(seen)
        df.to_csv(out_dir / f"arb_{stamp}.csv", index=False)
    md = _markdown(df, stats, passes, gap_min, date)
    p = out_dir / f"arb_{stamp}.md"
    p.write_text(md)
    summary = {"date": date, "stats": stats, "passes": passes}
    if not df.empty:
        last = df[df["pass"] == df["pass"].max()]
        summary["by_strategy"] = {s: {"near": int((g.gross > 0).sum()), "net_pos": int(((g.net_total > 0) & g.locked).sum()),
                                      "net_pos_tradable": int(((g.net_total > 0) & g.locked & g.tradable).sum()),
                                      "best_net_1": float(g.net_1.max())}
                                  for s, g in last.groupby("strategy")}
    with open(out_dir / "history.jsonl", "a") as f:
        f.write(json.dumps(summary) + "\n")
    return p


def _fmt_table(d: pd.DataFrame, cols: list[str]) -> str:
    if d.empty:
        return "_none_\n"
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    body = ""
    for _, r in d.iterrows():
        body += "| " + " | ".join(_cell(r.get(c)) for c in cols) + " |\n"
    return head + body


def _cell(v) -> str:
    if isinstance(v, float):
        if pd.isna(v):
            return ""
        return f"{v:.3f}" if abs(v) < 10 else f"{v:,.0f}"
    s = str(v).replace("|", "/")
    return s[:140]


def _markdown(df: pd.DataFrame, stats: list[dict], passes: int, gap: float, date: str) -> str:
    st = stats[-1]
    lines = [f"# Daily arbitrage scan, {date}", "",
             f"Snapshot of **{st['kalshi_events']:,} open Kalshi events ({st['kalshi_markets']:,} markets)** and "
             f"**{st['poly_events']:,} open Polymarket events ({st['poly_markets']:,} markets)**, "
             f"{passes} pass(es) {gap:g} min apart (first pass {stats[0]['ts']}). Prices are top-of-book asks "
             f"(taker), every leg's fee at the real order size, Kalshi fees from each series' fee_type and "
             f"multiplier (rounded up per order), Polymarket fees from each market's feeSchedule. Size: every leg "
             f"within 2% of the venue bankroll (${BANKROLL['kalshi'] * RISK:.2f} Kalshi, "
             f"${BANKROLL['poly'] * RISK:.2f} Polymarket).", ""]
    if df.empty:
        lines += ["**No pricing contradictions at all (gross > 0) in any pass.**", ""]
    else:
        last = df[df["pass"] == df["pass"].max()]
        lines += ["## Scoreboard (last pass)", "",
                  "| Strategy | Venue | Checked | Contradictions (gross > 0) | Locked profit after fees | Tradable from the US | Best net per set |",
                  "|---|---|---|---|---|---|---|"]
        for s in catalog.scanned():
            g = last[last.strategy == s["id"]]
            pos = g[(g.net_total > 0) & g.locked]
            lines.append(f"| {s['name']} | {s['venue']} | {st.get('checked', {}).get(s['id'], 0):,} | {len(g)} | {len(pos)} | "
                         f"{int(pos.tradable.sum()) if len(pos) else 0} | "
                         f"{(f'{g.net_1.max() * 100:+.1f}c') if len(g) else ''} |")
        lines.append("")
        good = df[(df.net_total > 0) & df.locked].sort_values(["passes_seen", "net_total"], ascending=False)
        good = good.drop_duplicates("key")
        cols = ["strategy", "title", "legs", "net_1", "sets", "net_total", "capital", "depth", "days_to_close",
                "ann_return", "passes_seen", "tradable", "note"]
        lines += ["## Locked after fees (any pass)", "",
                  "net_1 = dollars per set at 1 set; net_total = dollars at the 2%-rule size; passes_seen = how many "
                  f"of the {passes} passes showed it. A hit seen once is usually a stale quote.", "",
                  _fmt_table(good.head(25), cols)]
        near = df[df.locked & (df.net_total <= 0)].sort_values("net_1", ascending=False).drop_duplicates("key")
        lines += ["## Closest near-misses (a real contradiction, but fees eat it)", "",
                  "These would need a maker fill on at least one leg (no taker fee) to work.", "",
                  "**Kalshi (tradable from the US):**", "",
                  _fmt_table(near[near.tradable].head(8), ["strategy", "title", "legs", "gross", "fees_1", "net_1", "passes_seen"]),
                  "**Polymarket intl and cross-venue (research only):**", "",
                  _fmt_table(near[~near.tradable].head(8), ["strategy", "title", "legs", "gross", "fees_1", "net_1", "passes_seen"])]
        unver = df[~df.locked].drop_duplicates("key")
        if len(unver):
            lines += [f"**Not real arbs ({len(unver)} unique):** baskets whose outcome list is not provably complete "
                      "(e.g. 'Who will be the next Pope?' lists 20 names; anyone else makes every YES lose) and "
                      "ladders whose strikes are not in the label. They look like +50-90c but are bets, not locks. "
                      "Kept in the CSV only.", ""]
    lines += ["## Not scanned (and why)", ""]
    for s in catalog.STRATEGIES:
        if not s["scanned"]:
            lines.append(f"- **{s['name']}**: {s['why_not']}")
    lines += ["", "## Sources", ""]
    for s in catalog.scanned():
        lines.append(f"- {s['name']}: {s['source']}")
    return "\n".join(lines) + "\n"
