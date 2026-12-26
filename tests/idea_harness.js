// Runs app/idea.js ("describe your idea") on sentences from tests/test_idea.py and prints the parsed rules as JSON.
const I = require("../app/idea.js");
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map((s) => I.parse(s))));
