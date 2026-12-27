// Loads app/paths.js and app/ask.js the way the builder page does and prints, for tests/test_ask.py, the schema and
// system prompt sent to Claude and the builder rules made from sample answers.
global.window = {}; global.document = {}; global.localStorage = { getItem: () => "", setItem() {}, removeItem() {} };
require("../app/data/sports_index.js"); require("../app/paths.js"); require("../app/ask.js");
const A = window.ARBLAB_ASK, ds = window.DATASETS.paths;
const answers = JSON.parse(process.argv[2]);
console.log(JSON.stringify({ schema: A._schema(ds), system: A._system(ds), rules: answers.map((a) => A._toRule(ds, a)), leagues: ds.leagues }));
