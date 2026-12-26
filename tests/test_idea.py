"""The builder's "describe your idea" box (app/idea.js) must turn everyday sentences into the rule a person means,
and must say so when part of the idea can't be tested (the data has prices, not scores)."""
import json, os, subprocess, unittest

HERE = os.path.dirname(__file__)
CASES = {
    "In the NBA, buy the favorite when it falls to 30 cents":
        dict(moment="below", side="trig", params={"w": "fav", "x": 30}, leagues=["nba"]),
    "Bet the underdog just before the game in the NFL, priced 20 to 35 cents":
        dict(moment="pre", side="dog", pmin=20, pmax=35, leagues=["nfl"]),
    "Fade any team that jumps 15 cents in 10 minutes":
        dict(moment="spike", side="other", params={"w": "either", "x": 15, "m": 10}),
    "In all sports, buy whoever is ahead once they reach 90 cents":
        dict(moment="above", side="trig", params={"w": "either", "x": 90}),
    "30 minutes into the game bet whoever is behind in college basketball":
        dict(moment="t", side="trailer", params={"t": 30}, leagues=["ncaab"]),
    "Buy the favorite when it drops 15¢ in 10 minutes, sell on an 8 cent bounce":
        dict(moment="crash", side="trig", params={"w": "fav", "x": 15, "m": 10}, exit={"tp": 8}),
    "back home underdogs an hour before tip off in the nba at odds +150 to +250":
        dict(moment="h1", side="dog", pmin=29, pmax=40, filters=[{"key": "pick_home", "val": True}]),
    "when the underdog rises to 60 buy the favorite":
        dict(moment="above", side="fav", params={"w": "dog", "x": 60}),
    "buy the favorite if it is 20 off its high, stop at 10":
        dict(moment="drop", side="trig", params={"w": "fav", "x": 20}, exit={"sl": 10}),
    "soccer favorites before kickoff":
        dict(moment="pre", side="fav", leagues=["epl", "ucl", "laliga", "mls"]),
}
UFC = "in UFC, buy the favorite, and then buy whoever does not land the first significant strike"
MOMENTS = {"pre", "h1", "h24", "t", "below", "above", "drop", "rise", "crash", "spike"}

class DescribeYourIdea(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sentences = list(CASES) + ["buy NBA favorites and take the underdog if they score first", "hockey underdogs", UFC]
        try: out = subprocess.run(["node", os.path.join(HERE, "idea_harness.js"), json.dumps(sentences)], capture_output=True, text=True, timeout=60)
        except FileNotFoundError: raise unittest.SkipTest("node is not installed")
        if out.returncode: raise AssertionError(out.stderr[-600:])
        cls.r = dict(zip(sentences, json.loads(out.stdout)))

    def test_sentences_become_the_intended_rule(self):
        for s, want in CASES.items():
            rule = self.r[s]["rule"]
            self.assertIn(rule["moment"], MOMENTS, s)
            for k, v in want.items():
                self.assertEqual(rule[k], v, f"{s!r}: {k}")

    def test_scores_are_flagged_not_silently_dropped(self):
        r = self.r["buy NBA favorites and take the underdog if they score first"]
        self.assertTrue(any("score" in m for m in r["missed"]))
        self.assertEqual(r["rule"]["leagues"], ["nba"])

    def test_missing_timing_is_explained(self):
        r = self.r["hockey underdogs"]
        self.assertEqual((r["rule"]["moment"], r["rule"]["side"], r["rule"]["leagues"]), ("pre", "dog", ["nhl"]))
        self.assertTrue(any("just before the start" in h for h in r["heard"]))

    def test_two_bets_are_split_and_a_strike_becomes_the_closest_price_move(self):
        r = self.r[UFC]
        self.assertEqual((r["rule"]["moment"], r["rule"]["side"], r["rule"]["leagues"]), ("pre", "fav", ["ufc"]))
        self.assertTrue(any("2 separate bets" in m for m in r["missed"]))
        self.assertEqual(len(r["also"]), 1)
        second = r["also"][0]
        self.assertEqual(second["rule"]["leagues"], ["ufc"])                        # league carries over
        self.assertEqual((second["rule"]["moment"], second["rule"]["side"]), ("crash", "trig"))   # buy the one that got hit
        self.assertEqual(second["rule"]["params"], {"w": "either", "x": 5, "m": 2})
        self.assertTrue(any("strike" in m for m in second["missed"]))

if __name__ == "__main__":
    unittest.main()
