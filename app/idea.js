// "Describe your idea": turns an everyday sentence into a builder rule, entirely in the browser (no AI, no API key).
// It understands the things the builder can test (when you bet, who you back, a price range, leagues, selling early)
// and says plainly which parts of the sentence it could not use, such as anything about scores, because the data is
// prices only. parse(text) -> { rule, heard: [plain sentences], missed: [plain sentences] }.
(function (root) {
  const LEAGUES = {
    nba: /\bnba\b/, wnba: /\bwnba\b/, nfl: /\bnfl\b/, ncaaf: /\b(college football|ncaaf|cfb)\b/,
    ncaab: /\b(college basketball|ncaab|march madness|cbb)\b/, mlb: /\b(mlb|baseball)\b/, nhl: /\b(nhl|hockey)\b/,
    epl: /\b(premier league|epl)\b/, ucl: /\b(champions league|ucl)\b/, laliga: /\bla ?liga\b/, mls: /\bmls\b/,
    ufc: /\b(ufc|mma|fights?)\b/, atp: /\b(atp|men'?s tennis)\b/, wta: /\b(wta|women'?s tennis)\b/,
  };
  const SPORTS = { basketball: ["nba", "wnba", "ncaab"], football: ["nfl", "ncaaf"], soccer: ["epl", "ucl", "laliga", "mls"], tennis: ["atp", "wta"] };
  const LABEL = { nba: "NBA", wnba: "WNBA", nfl: "NFL", ncaaf: "college football", ncaab: "college basketball", mlb: "MLB", nhl: "NHL",
                  epl: "Premier League", ucl: "Champions League", laliga: "La Liga", mls: "MLS", ufc: "UFC", atp: "men's tennis", wta: "women's tennis" };
  // Typical game length in minutes on Kalshi's clock (start to settlement), used for "halftime" and "late in the game".
  const DUR = { nfl: 190, ncaaf: 205, nba: 150, wnba: 125, ncaab: 125, mlb: 170, nhl: 155, epl: 115, ucl: 115, laliga: 115, mls: 115, ufc: 30, atp: 110, wta: 100 };
  const WHO = [["dog", /\b(under ?dogs?|dogs?|long ?shots?)\b/], ["fav", /\b(favou?rites?|favs?|chalk)\b/], ["home", /\bhome (team|side)s?\b/],
               ["away", /\b(away|road|visiting) (team|side)s?\b/], ["either", /\b(either team|any team|a team|anyone|whoever|either side)\b/]];
  const WHO_LABEL = { fav: "the favorite", dog: "the underdog", home: "the home team", away: "the away team", either: "either team" };
  const NUM = "(\\d{1,2}(?:\\.\\d+)?)\\s*(?:c|¢|cents?)?";

  // American odds like -200 or +150 -> cents
  const fromOdds = (s) => { const v = +s; return v < 0 ? Math.round(100 * -v / (-v + 100)) : Math.round(100 * 100 / (v + 100)); };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, Math.round(v)));
  function whoIn(s) { for (const [id, re] of WHO) if (re.test(s)) return id; return null; }

  // Split "buy X, and then buy Y" into its separate bets. Each part is tested on its own; leagues carry over.
  const THEN = /\s*(?:,\s*)?(?:\band then\b|\bthen\b|\band also\b|\bplus\b|;)\s*/i;
  const VERB = /\b(buy|back|bet|take|grab|fade|pick|ride|hammer|go with)\b/i;
  function parse(text) {
    const pieces = String(text || "").split(THEN).map((x) => x.trim()).filter(Boolean);
    const parts = [];
    for (const piece of pieces) {
      if (parts.length && VERB.test(piece)) parts.push(piece);
      else if (parts.length) parts[parts.length - 1] += " then " + piece;
      else parts.push(piece);
    }
    const first = parseOne(parts[0] || "", null);
    if (parts.length > 1) {
      // "Buy X, then buy Y" is one position on one game: Y is a second buy later in the same game (a hedge, or a
      // double-up when it lands on the same side), judged together with X.
      const sec = parseOne(parts[1], first.rule.leagues), r2 = sec.rule;
      if (!["pre", "h1", "h24"].includes(r2.moment)) {
        first.rule.leg2 = { moment: r2.moment, side: r2.side, params: r2.params };
        first.heard.push(`Two buys in the same game, judged together as one position: “${parts[0]}”, then “${parts[1]}”.`);
        first.missed.push(...sec.missed);
      } else first.missed.push(`The second buy (“${parts[1]}”) has to happen during the game, after the first one, like “then buy the other side if the favorite drops 10¢”. It was left out.`);
      if (parts.length > 2) first.missed.push(`Only two buys per game are supported, so “${parts.slice(2).join("; ")}” was left out.`);
    }
    return Object.assign(first, { text: parts[0] || "" });
  }

  function parseOne(text, inherit) {
    const raw = String(text || ""), t = " " + raw.toLowerCase().replace(/[’']/g, "'").replace(/\s+/g, " ") + " ";
    const heard = [], missed = [];
    const rule = { moment: "pre", side: "fav", params: {}, pmin: 1, pmax: 99, exit: {}, filters: [], leagues: null };

    // ---- leagues
    let lg = [];
    if (/\b(all|any|every) (sports?|leagues?)\b/.test(t)) lg = Object.keys(LEAGUES);
    else {
      for (const [id, re] of Object.entries(LEAGUES)) if (re.test(t)) lg.push(id);
      for (const [w, ids] of Object.entries(SPORTS)) if (new RegExp("(?<!college )\\b" + w + "\\b").test(t)) ids.forEach((i) => lg.includes(i) || lg.push(i));
    }
    if (!lg.length && inherit) lg = inherit.slice();
    if (lg.length) { rule.leagues = lg; heard.push(lg.length === 14 ? "In every league." : `In ${lg.map((l) => LABEL[l]).join(", ")}.`); }
    const L0 = (lg[0] || "nba");

    // ---- things the data can't see (prices only, no scores or player stats)
    // Game events. Kalshi's price history has no scoreboard or fight stats, and public fight stats count strikes per
    // round, not which came first, so none of these can be timed. The closest test is a sudden price move.
    const SCORE = /\b(scores?|scored|scoring|points?|goals?|touchdowns?|td|runs?|baskets?|first blood|lead by|up by|down by|quarterback|injur\w*|players?|props?|spread|over\/under|totals?|rebounds?|assists?|weather|(?:significant )?strikes?|knock ?downs?|knocks? (?:him |her |them )?down|takedowns?|submissions?|punch(?:es)?|kicks?|aces?|breaks? (?:of )?serve|home ?runs?|homers?|sacks?|interceptions?|fouls?|red cards?|yellow cards?|corners?|possession)\b/;
    const m0 = t.match(SCORE);
    if (/\b(arbitrage|arb|polymarket)\b/.test(t)) missed.push("Bets across Kalshi and Polymarket are tested on the Arbitrage page; this builder uses Kalshi prices.");

    // ---- when you bet
    let m, watch = null, trig = false;
    const subj = (s) => whoIn(s) || null;
    if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:falls?|drops?|dips?|goes down|sinks?|slides?|gets down) (?:to|under|below) " + NUM)))) {
      rule.moment = "below"; watch = subj(m[1]) || "fav"; rule.params = { w: watch, x: clamp(+m[2], 1, 99) }; trig = true;
    } else if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:rises?|climbs?|gets|goes up|reach(?:es)?|hits?|jumps?) (?:to|above|over|past)? ?" + NUM + "(?! ?(?:c|¢|cents?)? ?(?:in|within))")))
               && !/\b(in|within) \d+ ?(min|minutes)\b/.test(t)) {
      rule.moment = "above"; watch = subj(m[1]) || "either"; rule.params = { w: watch, x: clamp(+m[2], 1, 99) }; trig = true;
    } else if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:drops?|falls?|crash(?:es)?|dumps?|tanks?) " + NUM + " (?:in|within) (\\d+) ?(?:min|minutes?)")))) {
      rule.moment = "crash"; watch = subj(m[1]) || "either"; rule.params = { w: watch, x: clamp(+m[2], 1, 99), m: clamp(+m[3], 2, 120) }; trig = true;
    } else if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:jumps?|spikes?|rises?|climbs?|surges?|pops?) " + NUM + " (?:in|within) (\\d+) ?(?:min|minutes?)")))) {
      rule.moment = "spike"; watch = subj(m[1]) || "either"; rule.params = { w: watch, x: clamp(+m[2], 1, 99), m: clamp(+m[3], 2, 120) }; trig = true;
    } else if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:is |falls?|drops?)\\s*" + NUM + " (?:off|below|from|under) (?:its|their|the) (?:in-game )?(?:high|peak)")))) {
      rule.moment = "drop"; watch = subj(m[1]) || "fav"; rule.params = { w: watch, x: clamp(+m[2], 1, 99) }; trig = true;
    } else if ((m = t.match(new RegExp("(\\b[\\w' ]{0,30}?)\\b(?:is |climbs?|rises?|comes? back|bounces?)\\s*" + NUM + " (?:off|above|from|over) (?:its|their|the) (?:in-game )?(?:low|bottom)")))) {
      rule.moment = "rise"; watch = subj(m[1]) || "dog"; rule.params = { w: watch, x: clamp(+m[2], 1, 99) }; trig = true;
    } else if ((m = t.match(/\b(\d{1,3}) ?(?:min|minutes?) (?:in|into)\b/))) {
      rule.moment = "t"; rule.params = { t: clamp(+m[1], 2, 400) };
    } else if (m0) {
      // Closest price version of "when X happens": the first sudden drop in either side's price. The side that drops is
      // the one the event went against, so "whoever does NOT land / score" is that side, and "whoever lands" the other.
      const fight = lg.length && lg.every((l) => ["ufc", "atp", "wta"].includes(l));
      const neg = /\b(not|n't|never|fails? to|doesn'?t|don'?t|without)\b/.test(t);
      const vb = t.match(/\b(?:buy|back|bet(?: on)?|take|grab|go with|pick|ride|hammer)\s+(?:the\s+|a\s+|on\s+)?([\w' ]{0,30})/);
      const who = (vb && whoIn(" " + vb[1] + " ")) || "either";
      watch = who; trig = true;
      rule.moment = neg ? "crash" : "spike";
      rule.params = { w: who, x: fight ? 5 : 8, m: fight ? 2 : 5 };
      rule._event = true;
      const whoTxt = who === "either" ? "either side" : WHO_LABEL[who];
      missed.push(`“${m0[1]}”: the builder's data has prices, not ${fight ? "fight stats" : "scores or stats"}${fight ? ", and public fight stats only count strikes per round, not which one came first" : ""}. So this tests the closest price version: the first time ${whoTxt}'s price ${neg ? "drops" : "jumps"} ${rule.params.x}¢ within ${rule.params.m} minutes (the market reacting to something going ${neg ? "against" : "for"} them), then buying ${who === "either" ? "that side" : "them"}.`);
    } else if (/\bhalf ?time\b|\bat the half\b/.test(t)) {
      rule.moment = "t"; rule.params = { t: Math.round(DUR[L0] * 0.5) };
      heard.push(`“Halftime” is read as minute ${rule.params.t} of a typical ${LABEL[L0]} game (the data has a clock, not a scoreboard).`);
    } else if (/\b(4th|fourth|final|last) (quarter|period|minutes?)\b|\blate in\b|\blate (in )?(the )?games?\b|\bthird period\b|\b9th inning\b/.test(t)) {
      rule.moment = "t"; rule.params = { t: Math.round(DUR[L0] * 0.75) };
      heard.push(`“Late in the game” is read as minute ${rule.params.t} of a typical ${LABEL[L0]} game.`);
    } else if (/\b(1st|first) (quarter|period|half|inning)\b|\bearly in (the|a) (game|match)\b/.test(t)) {
      rule.moment = "t"; rule.params = { t: Math.round(DUR[L0] * 0.15) };
      heard.push(`“Early in the game” is read as minute ${rule.params.t} of a typical ${LABEL[L0]} game.`);
    } else if (/\b(an?|one|1) ?hours? before\b/.test(t)) rule.moment = "h1";
    else if (/\b(a day|24 ?hours?|the (day|night) before)\b/.test(t)) rule.moment = "h24";
    else rule.moment = "pre";

    // "...in the first quarter" / "...late in the game" next to an event: only count triggers in that part of the game
    if (trig && rule.moment !== "t") {
      const D = DUR[L0];
      if (/\b(1st|first) (quarter|period|inning|set|round)\b|\bearly in (the|a) (game|match)\b/.test(t)) { rule.filters.push({ key: "elapsed", min: "", max: Math.round(D * 0.25) }); heard.push(`Only the first ${Math.round(D * 0.25)} minutes of a typical ${LABEL[L0]} game count.`); }
      else if (/\b(1st|first) half\b/.test(t)) { rule.filters.push({ key: "elapsed", min: "", max: Math.round(D * 0.5) }); heard.push(`Only the first ${Math.round(D * 0.5)} minutes of a typical ${LABEL[L0]} game count.`); }
      else if (/\b(2nd|second) half\b/.test(t)) { rule.filters.push({ key: "elapsed", min: Math.round(D * 0.5), max: "" }); heard.push(`Only after minute ${Math.round(D * 0.5)} of a typical ${LABEL[L0]} game.`); }
      else if (/\b(4th|fourth|final|last) (quarter|period|minutes?)\b|\blate in\b|\bthird period\b|\b9th inning\b/.test(t)) { rule.filters.push({ key: "elapsed", min: Math.round(D * 0.7), max: "" }); heard.push(`Only after minute ${Math.round(D * 0.7)} of a typical ${LABEL[L0]} game.`); }
    }

    // ---- who you bet on
    const verb = t.match(/\b(?:buy|back|bet(?: on)?|take|grab|go with|pick|ride|hammer)\s+(?:the\s+|a\s+|on\s+)?([\w' ]{0,30})/);
    const fade = /\b(fade|bet against|short|go against|take the other|the other (team|side)|opponent)\b/.test(t);
    const target = verb ? whoIn(" " + verb[1] + " ") : null;
    const pronoun = verb && /^(them|it|that team|that side|the team|they)\b/.test(verb[1]);
    if (trig) {
      if (fade) rule.side = "other";
      else if (target && target !== watch && target !== "either") rule.side = target;
      else rule.side = "trig";
    } else if (rule.moment === "t") {
      rule.side = /\b(behind|trailing|losing|down)\b/.test(t) ? "trailer" : /\b(ahead|leading|leader|winning|up)\b/.test(t) ? "leader"
        : target && target !== "either" ? target : whoIn(t) && whoIn(t) !== "either" ? whoIn(t) : "leader";
    } else {
      const w = target && target !== "either" ? target : whoIn(t);
      rule.side = w && w !== "either" ? w : "fav";
    }
    if (rule._event) { rule.side = "trig"; delete rule._event; }
    if (fade && !trig && rule.moment !== "t") { rule.side = { fav: "dog", dog: "fav", home: "away", away: "home" }[rule.side] || rule.side; }
    void pronoun;

    // ---- price range you pay
    const range = t.match(new RegExp("(?:priced|price[sd]?|costing|costs?|at|between|from|in the)\\s+(?:between\\s+)?" + NUM + "\\s*(?:-|–|to|and)\\s*" + NUM));
    const odds = t.match(/(?:odds|at|of|line)\s+([+-]\d{3,4})\b(?:\s*(?:to|-|–|and)\s*([+-]\d{3,4}))?/);
    if (range && !(trig && +range[1] === rule.params.x)) {
      rule.pmin = clamp(Math.min(+range[1], +range[2]), 1, 99); rule.pmax = clamp(Math.max(+range[1], +range[2]), 1, 99);
    } else if (odds) {
      const a = fromOdds(odds[1]), b = odds[2] ? fromOdds(odds[2]) : null;
      if (b == null) { rule.pmin = clamp(a - 5, 1, 99); rule.pmax = clamp(a + 5, 1, 99); } else { rule.pmin = Math.min(a, b); rule.pmax = Math.max(a, b); }
      heard.push(`Odds ${odds[1]}${odds[2] ? " to " + odds[2] : ""} are ${rule.pmin}–${rule.pmax}¢ on Kalshi.`);
    } else {
      const lo = t.match(new RegExp("(?:at least|over|above|more than|min(?:imum)?)\\s+" + NUM + "(?! ?(?:min|minutes))")), hi = t.match(new RegExp("(?:at most|under|below|less than|max(?:imum)?|cheaper than)\\s+" + NUM));
      if (lo && !(trig && +lo[1] === rule.params.x)) rule.pmin = clamp(+lo[1], 1, 99);
      if (hi && !(trig && +hi[1] === rule.params.x)) rule.pmax = clamp(+hi[1], 1, 99);
    }

    // ---- selling early
    const tp = t.match(new RegExp("(?:sell|cash out|take profit|get out)\\s+(?:at|when (?:it'?s |it is )?up|on an?|after an?|if up)\\s+\\+?" + NUM + "(?: bounce| gain| rise)?"));
    const sl = t.match(new RegExp("(?:stop(?: loss)?|sell|get out|cut it)\\s+(?:at|if (?:it'?s |it is )?down|when (?:it'?s |it is )?down|after a)\\s+-?" + NUM + "(?: drop| loss)?"));
    const tm = t.match(/(?:sell|get out|cash out) (?:after|in) (\d{1,3}) ?(?:min|minutes)/);
    if (tp) rule.exit.tp = clamp(+tp[1], 1, 98);
    if (sl && !(tp && sl.index === tp.index)) rule.exit.sl = clamp(+sl[1], 1, 98);
    if (tm) rule.exit.tm = clamp(+tm[1], 1, 400);
    if (/\bhold\b/.test(t)) rule.exit = {};

    // ---- extra conditions
    if (/\b(at home|home games?|home (favou?rites?|under ?dogs?|dogs?|picks?))\b/.test(t) && !/home team/.test(t)) rule.filters.push({ key: "pick_home", val: true });
    if (/\b(on the road|away games?|road games?|(road|away) (favou?rites?|under ?dogs?|dogs?|picks?))\b/.test(t) && !/(away|road) team/.test(t)) rule.filters.push({ key: "pick_home", val: false });
    if (rule.moment !== "pre" && rule.moment !== "h1" && rule.moment !== "h24") {
      const fp = t.match(new RegExp("favou?rite (?:of|priced|at) " + NUM + "\\s*(?:-|–|to)\\s*" + NUM + " (?:before|pre-?game|at the start)"));
      if (fp) { rule.filters.push({ key: "fav_pre", min: Math.min(+fp[1], +fp[2]) / 100, max: Math.max(+fp[1], +fp[2]) / 100 }); }
    }
    if (rule.filters.length) heard.push(rule.filters.map((f) => f.key === "pick_home" ? (f.val ? "Only when your pick is at home." : "Only when your pick is on the road.")
      : `Only when the favorite was ${Math.round(f.min * 100)}–${Math.round(f.max * 100)}¢ before the start.`).join(" "));

    if (!trig && rule.moment === "pre" && !/\b(before|pre-?game|pregame|start|tip|kick ?off|puck drop|opening)\b/.test(t))
      heard.push("No timing given, so this bets just before the start. You can say things like “when the favorite falls to 30¢” or “30 minutes into the game”.");
    return { rule, heard, missed };
  }

  const api = { parse, LABEL };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.ARBLAB_IDEA = api;
})(typeof window !== "undefined" ? window : globalThis);
