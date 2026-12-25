"""Live decisions equal backtest decisions. Real games from app/data are replayed quote by quote into a GameTape,
a Decider acts on each new sample, and every buy and sell must match the builder's backtest of the same strategy.
Also: strategy files are validated, and hindsight is refused. Run: python -m unittest discover tests"""
import json, math, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from arblab import data, rules as R
from arblab.live import Decider, GameTape
from arblab.strategy import FORMAT, Strategy, StrategyError
from test_rules import RULES

LEAGUES = ["nfl", "nba", "epl", "atp"]


def raw_paths(league):
    """Each game's decoded quotes before cleaning (what a live feed would have sent), keyed like data.load."""
    idx = data.index(); code = {ch: i for i, ch in enumerate(idx["alphabet"])}
    t = data.read_js(data.DATA / f"sports_{league}.js"); ix = {c: i for i, c in enumerate(t["cols"])}
    out = {}
    for r in t["rows"]:
        g = lambda k: r[ix[k]] if k in ix else None
        sides = [(data.decode(g("b"), code), data.decode(g("a"), code))]
        if idx["leagues"][league]["three"]:
            sides.append((data.decode(g("Bb"), code), data.decode(g("Ba"), code)))
        out[(g("ts"), g("A"), g("B"))] = dict(sides=sides, snaps={k: [g(k), g("B" + k)] for k in ("open", "h24", "h1", "pre")})
    return out


def replay(strategy, game, raw):
    """Feed one finished game into a tape the way the live runner would, and collect the actions."""
    sched = game["ts"]
    rough = data.index()["leagues"][game["lg"]].get("rough")
    start = sched + 600 if rough else sched
    tape = GameTape(game["lg"], "EV", game["names"], ["A", "B"], sched, home_known=game["home"] == 0, start=start)
    tape.stage = game["stage"]; tape.push_volume(game["pvol"])
    events = []
    pre_t = start + 60 if rough else sched - 300
    for t, k in ((sched - 7 * 86400, "open"), (sched - 86400, "h24"), (sched - 3600, "h1"), (pre_t, "pre")):
        for s, snap in enumerate(raw["snaps"][k][: len(raw["sides"])]):
            if snap: events.append((t, s, snap[0], snap[1]))
    step = game["step"] * 60
    for s, (bid, ask) in enumerate(raw["sides"]):
        for k in range(len(ask)):
            events.append((start + k * step, s, None if bid[k] != bid[k] else bid[k], None if ask[k] != ask[k] else ask[k]))
    events.sort(key=lambda e: (e[0], e[1]))
    d, acts, n = Decider(strategy, tape), [], len(raw["sides"][0][1])
    times = sorted({e[0] for e in events} | {sched - 86400, sched - 3600})
    i = 0
    for t in times:
        while i < len(events) and events[i][0] <= t:
            tape.push_quote(*events[i]); i += 1
        if t > start + (n - 1) * step:
            break
        acts += d.update(t)
    # the backtest fills at the last sample of a finished game but never sells there (the game is over)
    return [a for a in acts if not (a.kind == "sell" and d.sold and d.sold[0] == n - 1)]


class LiveEqualsBacktest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.games = {lg: data.load(lg) for lg in LEAGUES}
        cls.raw = {lg: raw_paths(lg) for lg in LEAGUES}

    def test_replayed_games_make_the_same_bets(self):
        checked = 0
        for rule in RULES:
            st = Strategy.load(dict(format=FORMAT, name="t", kind="game", rule=dict(rule, leagues=LEAGUES)))
            for lg in LEAGUES:
                games = [g for g in self.games[lg] if g["open"] and g["h24"] and g["h1"]][::7]
                expect = {(b["game"]["ts"], b["game"]["names"][0]): b for b in st.bets(games)}
                for g in games:
                    acts = replay(st, g, self.raw[lg][(g["ts"], g["names"][0], g["names"][1])])
                    buys = [a for a in acts if a.kind == "buy"]
                    b = expect.get((g["ts"], g["names"][0]))
                    with self.subTest(rule=rule, game=g["match"], date=g["date"]):
                        self.assertEqual(len(buys), 1 if b else 0)
                        if b:
                            self.assertEqual(buys[0].side, b["side"]); self.assertAlmostEqual(buys[0].price, b["p"])
                            sells = [a for a in acts if a.kind == "sell"]
                            self.assertEqual(len(sells), 1 if b.get("sell") is not None else 0)
                            if sells: self.assertAlmostEqual(sells[0].price, b["sell"])
                            checked += 1
        self.assertGreater(checked, 1000)

    def test_two_way_team_b_is_bought_as_no_on_team_a(self):
        tape = GameTape("nba", "EV", ["Home", "Away"], ["EV-HOM", "EV-AWY"], 1_800_000_000, home_known=True)
        self.assertEqual(tape.instrument(1), ("EV-HOM", "no"))
        soccer = GameTape("epl", "EV", ["Home", "Away"], ["EV-HOM", "EV-AWY"], 1_800_000_000)
        self.assertEqual(soccer.instrument(1), ("EV-AWY", "yes"))

    def test_a_stale_quote_is_never_tradeable(self):
        tape = GameTape("nba", "EV", ["A", "B"], ["A", "B"], 1_800_000_000)
        tape.push_quote(1_800_000_000 - 400, 0, 60, 61)
        g = tape.game(1_800_000_000 + 30 * 60)          # nothing since before the start: 15 samples, all stale
        self.assertFalse(any(g["live"][0]))


class Files(unittest.TestCase):
    base = dict(format=FORMAT, name="x", kind="game", rule=dict(leagues=["nba"], moment="below", side="trig"))

    def test_defaults_match_the_builder(self):
        self.assertEqual(Strategy.load(self.base).rule["params"], {"w": "fav", "x": 30})

    def test_hindsight_is_refused(self):
        doc = json.loads(json.dumps(self.base)); doc["rule"]["filters"] = [{"key": "fav_low", "max": 0.3}]
        with self.assertRaises(StrategyError): Strategy.load(doc)

    def test_in_game_conditions_are_refused_before_the_game(self):
        doc = json.loads(json.dumps(self.base)); doc["rule"].update(moment="h1", side="fav", filters=[{"key": "fav_pre", "min": 0.6}])
        with self.assertRaises(StrategyError): Strategy.load(doc)

    def test_bad_envelopes(self):
        for bad in (dict(self.base, format="x"), dict(self.base, name=""), dict(self.base, kind="?"),
                    dict(self.base, rule=dict(self.base["rule"], leagues=["xfl"]))):
            with self.assertRaises(StrategyError): Strategy.load(bad)

    def test_arb_kind_passes_through(self):
        s = Strategy.load(dict(format=FORMAT, name="a", kind="arb", arb={"type": "cross_venue_taker"}))
        self.assertEqual(s.raw["arb"]["type"], "cross_venue_taker"); self.assertFalse(s.live_feedable)


if __name__ == "__main__":
    unittest.main()


class FromKalshi(unittest.TestCase):
    ev = {"event_ticker": "KXNBAGAME-26DEC25SASNYK"}
    mk = [{"ticker": "KXNBAGAME-26DEC25SASNYK-SAS", "yes_sub_title": "San Antonio", "custom_strike": {"t": "s"},
           "occurrence_datetime": "2026-12-25T20:00:00Z"},
          {"ticker": "KXNBAGAME-26DEC25SASNYK-NYK", "yes_sub_title": "New York", "custom_strike": {"t": "n"},
           "occurrence_datetime": "2026-12-25T20:00:00Z"}]

    def test_milestone_picks_home_schedule_and_stage(self):
        ms = {"start_date": "2026-12-25T17:00:00Z", "details": {"home_team_id": "s", "season": {"type": "REG"}}}
        t = GameTape.from_kalshi("nba", self.ev, self.mk, ms)
        self.assertEqual(t.names, ["San Antonio", "New York"]); self.assertEqual(t.home, 0)
        self.assertEqual(t.sched, 1798218000); self.assertEqual(t.stage, "Regular season")

    def test_without_a_milestone_the_second_team_in_the_ticker_is_home(self):
        t = GameTape.from_kalshi("nba", self.ev, self.mk)
        self.assertEqual(t.names[0], "New York"); self.assertEqual(t.sched, 1798228800 - 150 * 60)

    def test_series_to_league(self):
        from arblab.leagues import league_for_series
        self.assertEqual(league_for_series("KXNBAGAME"), "nba"); self.assertIsNone(league_for_series("KXBTC"))
