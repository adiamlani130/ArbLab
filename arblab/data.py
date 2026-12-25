"""Reads the published price paths in app/data/ into games, exactly as the browser builds them (paths.js build())."""
from __future__ import annotations

import json
from pathlib import Path

from .rules import NAN, STAGE, clean, finish_game, match_name, schedule_fields

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "app" / "data"


def read_js(path: Path):
    """The JSON payload of a data file written as `window.X = {...};` or `(window.X=...)["k"]={...};`."""
    text = path.read_text(encoding="utf-8")
    start = text.index("]=") + 2 if text.startswith("(") else text.index("=") + 1
    return json.loads(text[start:].rstrip().rstrip(";"))


def index() -> dict:
    return read_js(DATA / "sports_index.js")


def leagues() -> list[str]:
    return list(index()["leagues"])


def decode(s: str, code: dict) -> list:
    """One character per price in cents; anything unknown ('~') repeats the last real price."""
    out, last = [], NAN
    for ch in s:
        v = code.get(ch)
        if v is not None:
            last = float(v)
        out.append(last)
    return out


def load(league: str, idx: dict | None = None) -> list[dict]:
    """Every game of one league with its full price path, as the strategy builder sees it."""
    idx = idx or index()
    meta = idx["leagues"][league]
    code = {ch: i for i, ch in enumerate(idx["alphabet"])}
    t = read_js(DATA / f"sports_{league}.js")
    ix = {c: i for i, c in enumerate(t["cols"])}
    three = meta["three"]
    games = []
    for r in t["rows"]:
        g = lambda k: r[ix[k]] if k in ix else None
        aB, aA = decode(g("b"), code), decode(g("a"), code)
        liveA = clean(aB, aA)
        if three:
            bB, bA = decode(g("Bb"), code), decode(g("Ba"), code)
            liveB = clean(bB, bA)
        else:
            bB, bA, liveB = [100 - v for v in aA], [100 - v for v in aB], liveA

        def pair(k):
            a = g(k)
            if not a: return None
            b = g("B" + k) if three else [100 - a[1], 100 - a[0]]
            return [a, b] if b else None

        pre = pair("pre")
        if not pre:
            continue
        home = 0 if g("home") else None
        names = [g("A"), g("B")]
        game = dict(lg=league, league=meta["label"], sport=meta["sport"], step=meta["step"], three=three, ts=g("ts"),
                    names=names, match=match_name(names, home), home=home, win=-1 if g("draw") else 0 if g("won") else 1,
                    stage=STAGE.get(g("season"), "Other / unknown"), vol=g("vol"), pvol=g("pvol"), mins=g("mins"),
                    bid=[aB, bB], ask=[aA, bA], live=[liveA, liveB], pre=pre, open=pair("open"), h24=pair("h24"),
                    h1=pair("h1"), **schedule_fields(g("ts")))
        games.append(finish_game(game))
    return games
