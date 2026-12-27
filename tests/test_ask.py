"""The "Read my idea with Claude" option (app/ask.js): the form sent to Claude must use only JSON Schema that
structured outputs accept, and whatever comes back must be checked against what the builder can really test."""
import json, os, subprocess, unittest

HERE = os.path.dirname(__file__)
BASE = dict(w=None, x=None, m=None, t=None, pmin=1, pmax=99, take_profit=None, stop_loss=None, sell_after=None, leagues=[], filters=[], second_buy=None)
ANSWERS = [
    # buy the NBA favorite, then the underdog when its price jumps (a hedge)
    dict(BASE, moment="pre", side="fav", leagues=["nba"], second_buy=dict(moment="spike", side="trig", w="dog", x=8, m=5, t=None)),
    # nonsense the builder can't use: unknown side for the moment, out-of-range numbers, a pre-game second buy, a bad league
    dict(BASE, moment="below", side="leader", w="fav", x=250, pmin=90, pmax=10, leagues=["xfl"],
         second_buy=dict(moment="h1", side="fav", w=None, x=None, m=None, t=None)),
    # selling rules on a pre-game bet don't apply; filters keep their types
    dict(BASE, moment="pre", side="dog", take_profit=10, filters=[dict(key="pick_home", min=None, max=None, val="true"), dict(key="fav_pre", min=0.6, max=0.8, val=None), dict(key="nope", min=1, max=2, val=None)]),
]
BAD = {"minimum", "maximum", "minLength", "maxLength", "multipleOf", "nullable", "pattern", "format"}

def walk(node, path="schema"):
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items(): yield from walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node): yield from walk(v, f"{path}[{i}]")

class ReadWithClaude(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try: out = subprocess.run(["node", os.path.join(HERE, "ask_harness.js"), json.dumps(ANSWERS)], capture_output=True, text=True, timeout=60)
        except FileNotFoundError: raise unittest.SkipTest("node is not installed")
        if out.returncode: raise AssertionError(out.stderr[-600:])
        cls.o = json.loads(out.stdout)

    def test_schema_uses_only_supported_json_schema(self):
        for path, n in walk(self.o["schema"]):
            self.assertFalse(BAD & set(n), f"{path} uses {BAD & set(n)}")
            if n.get("type") == "object" or (isinstance(n.get("type"), list) and "object" in n["type"]):
                self.assertIs(n.get("additionalProperties"), False, path)
                self.assertEqual(set(n["required"]), set(n["properties"]), path)
            if "enum" in n: self.assertNotIn(None, n["enum"], f"{path}: null goes in anyOf next to an enum")

    def test_prompt_describes_the_real_data(self):
        s = self.o["system"]
        for l in self.o["leagues"]: self.assertIn(l, s)
        self.assertIn("no scores", s)

    def test_a_two_buy_answer_becomes_one_hedged_rule(self):
        r = self.o["rules"][0]
        self.assertEqual((r["moment"], r["side"], r["leagues"]), ("pre", "fav", ["nba"]))
        self.assertEqual(r["leg2"], {"moment": "spike", "side": "trig", "params": {"w": "dog", "x": 8, "m": 5}})

    def test_bad_answers_are_cleaned_up_not_trusted(self):
        r = self.o["rules"][1]
        self.assertEqual(r["moment"], "below"); self.assertEqual(r["side"], "trig")
        self.assertEqual(r["params"], {"w": "fav", "x": 99})
        self.assertEqual((r["pmin"], r["pmax"]), (10, 90))
        self.assertIsNone(r["leagues"]); self.assertIsNone(r["leg2"])

    def test_exits_only_in_game_and_filters_typed(self):
        r = self.o["rules"][2]
        self.assertEqual(r["exit"], {})
        self.assertEqual(r["filters"], [{"key": "pick_home", "val": True}, {"key": "fav_pre", "min": 0.6, "max": 0.8}])

if __name__ == "__main__":
    unittest.main()
