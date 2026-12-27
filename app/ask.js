// "Read my idea with Claude": sends the idea sentence (and nothing else) to Claude with the user's own API key, and gets
// back a builder rule. The test itself still runs here in the browser on the stored prices, exactly as if the rule
// had been set by hand, so Claude never sees a result and can't pick settings that look good.
// The key is kept in this browser's localStorage and sent only to api.anthropic.com.
// window.ARBLAB_ASK = { hasKey, setKey, clearKey, read(text, ds) -> Promise<{ rule, summary, swaps, missed, testable, instead }> }
(function () {
  const KEY = "arblab.anthropicKey", MODEL = "claude-opus-5-6";
  const store = { get: () => { try { return localStorage.getItem(KEY) || ""; } catch (e) { return ""; } },
                  set: (v) => { try { localStorage.setItem(KEY, v); } catch (e) {} }, del: () => { try { localStorage.removeItem(KEY); } catch (e) {} } };

  const SDK_SRC = document.currentScript ? new URL("vendor/anthropic-sdk.js", document.currentScript.src).href : "vendor/anthropic-sdk.js";

  // What the builder can test, written for Claude. Built from the live dataset so the lists never drift from the page.
  function system(ds) {
    const moments = ds.moments.map((m) => `- ${m.id}: ${m.label}${m.params ? ` (settings: ${m.params.map((p) => p.id).join(", ")})` : ""}`).join("\n");
    const sides = ds.moments.map((m) => `- after ${m.id}: ${(ds.sidesFor ? ds.sidesFor(m.id) : ds.sides).map((s) => `${s.id} = ${s.label.toLowerCase()}`).join("; ")}`).join("\n");
    const leagues = ds.leagues.map((l) => `${l} = ${ds.meta[l].label}`).join(", ");
    const cols = ds.cols.filter((c) => c.type !== "date").map((c) => `- ${c.key} (${c.type}${c.pct ? ", a price from 0 to 1" : ""}): ${c.label}`).join("\n");
    return `You turn a sports bettor's plain-English strategy idea into one rule for a backtester. Reply only with the JSON the schema asks for.

THE DATA: every Kalshi game market in these leagues, with the price of each side recorded every 1-2 minutes from before the start until the end: ${leagues}. Prices only: no scores, no play-by-play, no player stats, no other sportsbooks, no Polymarket. A bet is $10 at the price you would really pay (the ask) after Kalshi's fee, held until the game ends unless a sell rule says otherwise.

WHEN TO BUY (moment). Price levels and moves are in cents (1-99). "w" says whose price to watch: fav = pre-game favorite, dog = pre-game underdog, home, away, either. "m" is a window in minutes for crash/spike. "t" is minutes after the start.
${moments}
Trigger moments (below, above, drop, rise, crash, spike) fire the first time it happens in a game, anywhere in the game.

WHO TO BUY (side), which depends on the moment:
${sides}
"trig" is the team whose price did the thing (the one that dropped, rose, fell to the level...). "other" is the opposite team.

SECOND BUY (second_buy): one more buy later in the same game, after the first buy fills. It must use an in-game moment (t or a trigger), never pre/h1/h24. Both buys are judged together as one position. Use it for hedges and for "buy X, then buy Y" ideas. If the idea has more than two buys, keep the two that matter most and list the rest in not_tested.

SELLING EARLY (in-game first buys only): take_profit (sell once up this many cents), stop_loss (sell once down this many cents), sell_after (sell after this many minutes). Otherwise hold to the end.

PRICE RANGE: pmin and pmax, cents, the price paid for the first buy (default 1 and 99). American odds convert: -200 = 67, +150 = 40.

FILTERS (only games or bets that pass every filter). For prices use 0-1 (0.65 = 65 cents). For bool, val is "true" or "false". For text, val is the text to look for.
${cols}

GAME EVENTS: the data has no scores, so translate events into the closest price move and say so in approximations. A score, goal, run, knockdown, takedown, break of serve, a "significant strike", or a team "going up N" moves the price: "team A scores / lands first / goes ahead" means A's price jumps (spike, w on that team or either, side trig) or the opponent's drops (crash). Reasonable sizes: basketball a few points = spike or crash of 6-10 cents within 5 minutes; football touchdown 10-15 cents within 5 minutes; hockey and soccer goal 12-20 cents within 5 minutes; baseball run 6-10 cents within 5 minutes; UFC significant strike or knockdown 5 cents within 2 minutes; tennis break 8-12 cents within 5 minutes. "In the first quarter / first half / late" can be an elapsed filter (minutes into the game when you bet), using typical game lengths on Kalshi's clock: NFL 190 minutes, college football 205, NBA 150, WNBA 125, college basketball 125, MLB 170, NHL 155, soccer 115, UFC 30, tennis 100-110. "At those odds" or "at the same price" means at whatever the price is at that moment; nothing to set.

NOT TESTABLE HERE: stocks, options, crypto, player props, totals (over/under), spreads, parlays, futures, and buying on Polymarket or across two sites (cross-site arbitrage lives on the Arbitrage page; stock links on the Hedging page). If the whole idea is one of those, set testable false, fill instead with the page to use, and still return the nearest rule you can. If only part is, test the rest and list the part in not_tested.

summary: one short sentence for a beginner saying exactly what will be tested, in everyday words, e.g. "Buy the NBA favorite just before tip-off, then buy the underdog the first time its price jumps 8 cents within 5 minutes." No jargon, no field names.
approximations: one short plain sentence per thing you had to translate, e.g. "Scoring first is read as the underdog's price jumping 8 cents within 5 minutes." Empty if none.
not_tested: one short plain sentence per part of the idea that the rule leaves out. Empty if none.
Use null for any setting the moment does not use. Pick leagues from the idea; an empty list means every league.`;
  }

  const N = { type: ["integer", "null"] }, LEGS = ["moment", "side", "w", "x", "m", "t"];
  function schema(ds) {
    const moments = ds.moments.map((m) => m.id), sides = [...new Set(ds.moments.flatMap((m) => (ds.sidesFor ? ds.sidesFor(m.id) : ds.sides).map((s) => s.id)))];
    const watch = ["fav", "dog", "home", "away", "either"];
    const leg = { moment: { type: "string", enum: moments }, side: { type: "string", enum: sides }, w: { anyOf: [{ type: "string", enum: watch }, { type: "null" }] }, x: N, m: N, t: N };
    const second = { type: "object", additionalProperties: false, required: LEGS, properties: leg };
    return { type: "object", additionalProperties: false, required: ["testable", "summary", "rule", "approximations", "not_tested", "instead"], properties: {
      testable: { type: "boolean" }, summary: { type: "string" }, instead: { type: ["string", "null"] },
      approximations: { type: "array", items: { type: "string" } }, not_tested: { type: "array", items: { type: "string" } },
      rule: { type: "object", additionalProperties: false, required: [...LEGS, "pmin", "pmax", "take_profit", "stop_loss", "sell_after", "leagues", "filters", "second_buy"], properties: Object.assign({}, leg, {
        pmin: { type: "integer" }, pmax: { type: "integer" }, take_profit: N, stop_loss: N, sell_after: N,
        leagues: { type: "array", items: { type: "string", enum: ds.leagues } },
        filters: { type: "array", items: { type: "object", additionalProperties: false, required: ["key", "min", "max", "val"], properties: {
          key: { type: "string", enum: ds.cols.filter((c) => c.type !== "date").map((c) => c.key) }, min: { type: ["number", "null"] }, max: { type: ["number", "null"] }, val: { type: ["string", "null"] } } } },
        second_buy: { anyOf: [second, { type: "null" }] } }) } } };
  }

  // Turn Claude's answer into a rule the builder accepts, checking every value against what the page offers.
  const clamp = (v, a, b, d) => (Number.isFinite(+v) && v !== null ? Math.max(a, Math.min(b, Math.round(+v))) : d);
  function toLeg(ds, l) {
    const mo = ds.moments.find((m) => m.id === l.moment); if (!mo) return null;
    const sides = (ds.sidesFor ? ds.sidesFor(mo.id) : ds.sides).map((s) => s.id), params = {};
    for (const p of mo.params || []) {
      if (p.options) params[p.id] = p.options.some((o) => o.id === l[p.id]) ? l[p.id] : p.def;
      else params[p.id] = clamp(l[p.id], p.min ?? 1, p.max ?? 400, p.def);
    }
    return { moment: mo.id, side: sides.includes(l.side) ? l.side : sides[0], params };
  }
  function toRule(ds, r) {
    const first = toLeg(ds, r) || { moment: "pre", side: "fav", params: {} }, exit = {};
    const at = (ds.moments.find((m) => m.id === first.moment) || {}).at;
    if (at > 0) { if (r.take_profit) exit.tp = clamp(r.take_profit, 1, 98, ""); if (r.stop_loss) exit.sl = clamp(r.stop_loss, 1, 98, ""); if (r.sell_after) exit.tm = clamp(r.sell_after, 1, 400, ""); }
    const cols = Object.fromEntries(ds.cols.map((c) => [c.key, c]));
    const filters = (r.filters || []).filter((f) => cols[f.key]).map((f) => { const c = cols[f.key];
      if (c.type === "bool") return { key: f.key, val: String(f.val).toLowerCase() === "true" };
      if (c.type === "text" || c.type === "cat") return { key: f.key, val: f.val || "" };
      return { key: f.key, min: f.min ?? "", max: f.max ?? "" }; });
    let leg2 = r.second_buy ? toLeg(ds, r.second_buy) : null;
    if (leg2 && !((ds.moments.find((m) => m.id === leg2.moment) || {}).at > 0)) leg2 = null;   // a second buy has to come during the game
    const lo = clamp(r.pmin, 1, 99, 1), hi = clamp(r.pmax, 1, 99, 99);
    return Object.assign(first, { pmin: Math.min(lo, hi), pmax: Math.max(lo, hi), exit, filters, leg2,
      leagues: (r.leagues || []).filter((l) => ds.leagues.includes(l)).length ? r.leagues.filter((l) => ds.leagues.includes(l)) : null });
  }

  async function read(text, ds) {
    const key = store.get(); if (!key) throw new Error("No API key saved.");
    const Anthropic = await new Promise((ok, bad) => {
      if (window.Anthropic) return ok(window.Anthropic);
      const s = document.createElement("script"); s.src = SDK_SRC;
      s.onload = () => (window.Anthropic ? ok(window.Anthropic) : bad(new Error("The Claude library didn't load.")));
      s.onerror = () => bad(new Error("The Claude library didn't load.")); document.head.appendChild(s);
    });
    const client = new Anthropic({ apiKey: key, dangerouslyAllowBrowser: true, maxRetries: 2 });
    const ask = () => client.beta.messages.create({
      model: MODEL, max_tokens: 16000, betas: ["server-side-fallback-2026-07-01"], fallbacks: "default",
      output_config: { effort: "low", format: { type: "json_schema", schema: schema(ds) } },
      cache_control: { type: "ephemeral" },
      system: system(ds), messages: [{ role: "user", content: text }],
    });
    let res;
    try {
      res = await ask();
      if (res.stop_reason === "schema_enforcement_failed") res = await ask();   // the answer didn't fit the form: discard it and ask once more
    } catch (e) {
      if (e instanceof Anthropic.AuthenticationError) throw new Error("Anthropic didn't accept that API key. Check it and save it again.");
      if (e instanceof Anthropic.PermissionDeniedError) throw new Error("That API key isn't allowed to use this model.");
      if (e instanceof Anthropic.RateLimitError) throw new Error("Anthropic says too many requests right now. Try again in a minute.");
      if (e instanceof Anthropic.APIConnectionError) throw new Error("Couldn't reach Anthropic. Check your connection.");
      if (e instanceof Anthropic.APIError) throw new Error(`Anthropic returned an error${e.status ? ` (${e.status})` : ""}: ${e.message}`);
      throw e;
    }
    if (res.stop_reason === "refusal") throw new Error("Claude declined to read this idea.");
    if (res.stop_reason !== "end_turn") throw new Error(res.stop_reason === "max_tokens" ? "Claude's answer was cut off. Try a shorter idea." : "Claude's answer didn't come back in a usable form. Try again.");
    const txt = res.content.filter((b) => b.type === "text").map((b) => b.text).join("");
    let out; try { out = JSON.parse(txt); } catch (e) { throw new Error("Claude's answer couldn't be read. Try again."); }
    return { rule: toRule(ds, out.rule || {}), summary: String(out.summary || ""), swaps: (out.approximations || []).map(String),
             missed: (out.not_tested || []).map(String), testable: out.testable !== false, instead: out.instead || "" };
  }

  window.ARBLAB_ASK = { hasKey: () => !!store.get(), setKey: (v) => store.set(String(v).trim()), clearKey: store.del, read, _toRule: toRule, _schema: schema, _system: system };
})();
