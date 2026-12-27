// Arbitrage lab page: wires the controls to the engine in arbengine.js and draws the results.
// The engine does all the trading logic; this file only reads the form, runs it and renders.
(function () {
  "use strict";
  const A = window.ARB, IX = window.ARB_INDEX;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const cents = (x, d = 1) => (isNaN(x) ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(d)}¢`);
  const money = (x) => (isNaN(x) ? "–" : `${x < 0 ? "−" : ""}$${Math.abs(x).toFixed(2)}`);
  const pct = (x) => (isNaN(x) ? "–" : `${Math.round(x * 100)}%`);
  const sign = (x) => (x > 0 ? "pos" : x < 0 ? "neg" : "");

  // ------------------------------------------------------------------ what each strategy is, in plain words
  const INST = { best: "Cheapest of the three", kalshi_yes: "Kalshi YES", kalshi_no: "Kalshi NO on the other team", poly: "Polymarket" };
  const STRATS = {
    lock: {
      name: "Lock",
      why: "Buy team A on one venue and team B on another for under $1 all-in. One of them pays $1 whatever happens, so the difference is locked in. <b>Why it could work:</b> the two venues have different traders and no shared market makers, so their prices can drift apart.",
      params: [
        { k: "legA", label: "Buy team A with", type: "select", opts: INST },
        { k: "legB", label: "Buy team B with", type: "select", opts: INST },
        { k: "minEdge", label: "Only if locked profit ≥ (¢)", type: "number", min: 0, max: 20, step: 0.5 },
      ],
    },
    gap: {
      name: "Gap",
      why: "Buy on the venue that's cheaper than the other venue's fair price (its mid) by at least the gap. <b>Why it could work:</b> if the other book is better informed, the cheap one should catch up. Hold to the result, or sell when the two prices meet.",
      params: [
        { k: "buyOn", label: "Buy on", type: "select", opts: { kalshi: "Kalshi", poly: "Polymarket" } },
        { k: "gap", label: "Gap at least (¢)", type: "number", min: 1, max: 30, step: 1 },
        { k: "exit", label: "Then", type: "select", opts: { hold: "Hold to the result", converge: "Sell when prices meet", time: "Sell after a while" } },
        { k: "close", label: "“Meet” means within (¢)", type: "number", min: 0, max: 10, step: 0.5, when: (o) => o.exit === "converge" },
        { k: "hold", label: "Give up after (min)", type: "number", min: 1, max: 240, step: 1, when: (o) => o.exit !== "hold" },
      ],
    },
    lag: {
      name: "Lead-lag",
      why: "When one venue moves sharply and the other hasn't followed, buy on the slow one in the direction of the move. <b>Why it could work:</b> news reaches each venue's traders at different speeds, so the slow book's quotes are stale for a moment.",
      params: [
        { k: "leader", label: "Leader", type: "select", opts: { poly: "Polymarket moves first", kalshi: "Kalshi moves first" } },
        { k: "move", label: "Leader moves at least (¢)", type: "number", min: 1, max: 40, step: 1 },
        { k: "minutes", label: "Within (min)", type: "number", min: 1, max: 60, step: 1 },
        { k: "lag", label: "Follower behind by (¢)", type: "number", min: 1, max: 30, step: 1 },
        { k: "exit", label: "Then", type: "select", opts: { time: "Sell after a while", converge: "Sell when prices meet", hold: "Hold to the result" } },
        { k: "close", label: "“Meet” means within (¢)", type: "number", min: 0, max: 10, step: 0.5, when: (o) => o.exit === "converge" },
        { k: "hold", label: "Sell after (min)", type: "number", min: 1, max: 240, step: 1, when: (o) => o.exit !== "hold" },
      ],
    },
  };
  const KIND = { locked: "locked", legged: "one leg only", missed: "missed", held: "held to result", converged: "prices met", "timed out": "timed out" };

  // ------------------------------------------------------------------ state (mirrored in the URL so a link reproduces the test)
  // Two sources of Polymarket prices: Polymarket US (real best bid and ask, the site you trade on) and the
  // international site (last price only). The index lists each source's leagues.
  const SRC = { us: (IX.us && IX.us.leagues) || {}, intl: IX.leagues };
  const SRC_LABEL = { us: "Polymarket US · real bid & ask", intl: "International · price only" };
  const hasUS = Object.keys(SRC.us).length > 0;
  const LG = () => SRC[S.src];
  const S = { src: hasUS ? "us" : "intl", strat: "lock", grid: "5", leagues: [], o: {}, pick: null };
  const leagueIds = () => Object.keys(LG());
  S.leagues = leagueIds();
  const tried = new Set();                          // every distinct variant run this visit (the multiple-testing count)
  const loaded = {};                                // "us5_nba" -> games

  function readHash() {
    try {
      const h = JSON.parse(decodeURIComponent(location.hash.slice(1)) || "{}");
      if (h.p === "intl" || (h.p === "us" && hasUS)) S.src = h.p;
      if (STRATS[h.s]) S.strat = h.s;
      if (h.g === "1" || h.g === "5") S.grid = h.g;
      S.leagues = Array.isArray(h.l) ? h.l.filter((l) => LG()[l]) : leagueIds();
      if (h.o && typeof h.o === "object") S.o = h.o;
    } catch (e) { /* a broken link just starts from the defaults */ }
    if (!S.leagues.length) S.leagues = leagueIds();
  }
  const writeHash = () => history.replaceState(null, "", "#" + encodeURIComponent(JSON.stringify({ p: S.src, s: S.strat, g: S.grid, l: S.leagues, o: S.o })));
  const opts = () => A.options(S.strat, S.o);

  // ------------------------------------------------------------------ controls
  function seg(el, items, current, onPick) {
    el.innerHTML = items.map(([v, label]) => `<button type="button" data-v="${esc(v)}" aria-pressed="${v === current}">${esc(label)}</button>`).join("");
    el.onclick = (e) => { const b = e.target.closest("button"); if (b) onPick(b.dataset.v); };
  }
  function field(p, o) {
    const id = `p-${p.k}`;
    const input = p.type === "select"
      ? `<select id="${id}">${Object.entries(p.opts).map(([v, l]) => `<option value="${esc(v)}"${String(o[p.k]) === v ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>`
      : `<input type="number" id="${id}" min="${p.min}" max="${p.max}" step="${p.step}" value="${o[p.k]}">`;
    return `<label class="field"${p.when && !p.when(o) ? " hidden" : ""}><span>${esc(p.label)}</span>${input}</label>`;
  }
  function drawControls() {
    const o = opts(), st = STRATS[S.strat];
    seg($("strat"), Object.entries(STRATS).map(([k, v]) => [k, v.name]), S.strat, (v) => { S.strat = v; S.o = keepExecution(S.o); S.pick = null; drawControls(); run(); });
    $("stratnote").innerHTML = st.why;
    $("params").innerHTML = st.params.map((p) => field(p, o)).join("");
    st.params.forEach((p) => { $(`p-${p.k}`).onchange = (e) => { S.o[p.k] = p.type === "number" ? +e.target.value : e.target.value; drawControls(); run(); }; });

    fill($("o-window"), A.WINDOWS, o.window);
    fill($("o-delay"), delayLabels(), String(o.delay));
    $("execbox").hidden = S.strat !== "lock";
    ["exec", "polyFee"].forEach((k) => ($(`o-${k}`).value = o[k]));
    ["contracts", "halfSpread", "polyBlackout"].forEach((k) => ($(`o-${k}`).value = o[k]));
    $("halfbox").hidden = S.src === "us";             // Polymarket US has its real ask; nothing to assume

    seg($("src"), (hasUS ? ["us", "intl"] : ["intl"]).map((v) => [v, SRC_LABEL[v]]), S.src, (v) => {
      S.src = v; S.leagues = leagueIds(); S.pick = null; drawControls(); eyebrow(); run(); });

    seg($("grid"), [["5", "5-minute grid"], ["1", "1-minute grid"]], S.grid, (v) => { S.grid = v; drawControls(); run(); });
    $("leagues").innerHTML = leagueIds().map((l) => {
      const L = LG()[l], n = L[`n${S.grid}`] || 0;
      return `<button type="button" class="chip" data-l="${l}" aria-pressed="${S.leagues.includes(l)}"${n ? "" : " disabled"}>${esc(L.label)} <i>${n}</i></button>`;
    }).join("");
    const on = S.leagues.map((l) => LG()[l]).filter((L) => L[`n${S.grid}`]);
    const first = on.map((L) => L[`first${S.grid}`]).sort()[0], last = on.map((L) => L[`last${S.grid}`]).sort().pop();
    $("datanote").textContent = on.length ? `${on.reduce((s, L) => s + L[`n${S.grid}`], 0)} games, ${first} to ${last}. Prices every ${S.grid === "1" ? "minute" : "5 minutes"}.` : "Pick a league.";
  }
  const delayLabels = () => { const m = S.grid === "1" ? 1 : 5;
    return { 0: "None (same snapshot, optimistic)", 1: `${m} min`, 2: `${2 * m} min`, 3: `${3 * m} min` }; };
  function fill(sel, labels, v) { sel.innerHTML = Object.entries(labels).map(([k, l]) => `<option value="${esc(k)}"${k === String(v) ? " selected" : ""}>${esc(l)}</option>`).join(""); }
  // Switching strategy keeps the execution settings and drops the rule's.
  function keepExecution(o) { const out = {}; for (const k of Object.keys(A.DEFAULTS)) if (k in o) out[k] = o[k]; return out; }

  function wireStatic() {
    $("o-window").onchange = (e) => { S.o.window = e.target.value; run(); };
    $("o-delay").onchange = (e) => { S.o.delay = +e.target.value; run(); };
    $("o-exec").onchange = (e) => { S.o.exec = e.target.value; run(); };
    $("o-polyFee").onchange = (e) => { S.o.polyFee = e.target.value; run(); };
    for (const k of ["contracts", "halfSpread", "polyBlackout"]) $(`o-${k}`).onchange = (e) => { S.o[k] = Math.max(0, +e.target.value || 0); run(); };
    $("leagues").onclick = (e) => {
      const b = e.target.closest("button[data-l]"); if (!b || b.disabled) return;
      const l = b.dataset.l, on = S.leagues.includes(l);
      S.leagues = on ? S.leagues.filter((x) => x !== l) : [...S.leagues, l];
      drawControls(); run();
    };
    $("copylink").onclick = async () => {
      writeHash();
      try { await navigator.clipboard.writeText(location.href); flash($("copylink"), "Copied"); } catch (e) { flash($("copylink"), "Copy from the address bar"); }
    };
    $("export").onclick = exportStrategy;
    $("out").addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-t]"); if (tr) { S.pick = +tr.dataset.t; drawPick(); return; }
      const sort = e.target.closest("th[data-sort]"); if (sort) { tableSort = tableSort === sort.dataset.sort ? "-" + sort.dataset.sort : sort.dataset.sort; drawTable(); }
    });
  }
  function flash(btn, text) { const t = btn.textContent; btn.textContent = text; setTimeout(() => (btn.textContent = t), 1400); }

  // ------------------------------------------------------------------ data (each league file loads once, on demand)
  function loadLeague(l, grid) {
    const pre = S.src === "us" ? "xvus" : "xv", key = `${pre}${grid}_${l}`;
    if (loaded[key]) return Promise.resolve(loaded[key]);
    return new Promise((ok, fail) => {
      const s = document.createElement("script");
      s.src = `data/${key}.js`;
      s.onload = () => { loaded[key] = A.build(window.ARB_DATA[key], IX, l, grid === "1" ? 60 : 300); ok(loaded[key]); };
      s.onerror = () => fail(new Error(`Couldn't load ${s.src}`));
      document.head.appendChild(s);
    });
  }

  // ------------------------------------------------------------------ run + results
  let trades = [], games = [], token = 0, tableSort = "date";
  async function run() {
    writeHash();
    const my = ++token, grid = S.grid, on = S.leagues.filter((l) => LG()[l] && LG()[l][`n${grid}`]);
    if (!on.length) { $("out").innerHTML = `<div class="empty">Pick at least one league on the left.</div>`; return; }
    let parts;
    try { parts = await Promise.all(on.map((l) => loadLeague(l, grid))); }
    catch (e) { $("out").innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    if (my !== token) return;                         // a newer run started while this one loaded
    games = parts.flat();
    const o = opts();
    trades = A.run(games, S.strat, o);
    tried.add(JSON.stringify([S.src, S.strat, o, grid, [...on].sort()]));
    // The same rule at every fill delay: the honest test of whether an edge survives reaction time.
    const delays = [0, 1, 2, 3].map((d) => ({ d, s: d === o.delay ? A.summary(trades, o.contracts) : A.summary(A.run(games, S.strat, { ...o, delay: d }), o.contracts) }));
    if (S.pick != null && !trades[S.pick]) S.pick = null;
    draw(A.summary(trades, o.contracts), delays, o);
  }

  function draw(s, delays, o) {
    const st = STRATS[S.strat], minutes = S.grid === "1" ? 1 : 5;
    const head = !s.n
      ? `<p class="headline">No trades: the rule never triggered in <b>${games.length}</b> games. Loosen it on the left.</p>`
      : `<p class="headline">${esc(st.name)} traded in <b>${s.n}</b> of ${games.length} games and made <b class="${sign(s.mean)}">${cents(s.mean, 2)}</b> per contract after fees `
        + `(95% range ${cents(s.lo)} to ${cents(s.hi)}), filled ${o.delay ? `${o.delay * minutes} minute${o.delay * minutes === 1 ? "" : "s"}` : "<b>instantly</b>"} after the signal.</p>`;
    const verdict = !s.n ? "" : s.lo > 0 ? `<span class="pill good"><i>Above zero</i> even at the low end of the range</span>`
      : s.hi < 0 ? `<span class="pill bad"><i>Loses money</i> even at the high end of the range</span>` : `<span class="pill warn"><i>Can't tell</i> from zero with ${s.n} games</span>`;
    const halves = s.n >= 10 ? `<span class="pill ${s.h1 > 0 && s.h2 > 0 ? "good" : s.h1 < 0 && s.h2 < 0 ? "bad" : "warn"}">First half <i>${cents(s.h1)}</i> · second half <i>${cents(s.h2)}</i></span>` : "";
    const triedPill = `<span class="pill" title="Each variant you run is one more chance to find a lucky result. Divide 5% by this number for a fair significance bar (Bonferroni).">Variants tried this visit <i>${tried.size}</i></span>`;
    const tiles = !s.n ? "" : `<div class="tiles">
      <div class="tile"><span>Trades (games)</span><b>${s.n}</b></div>
      <div class="tile"><span>Per contract</span><b class="${sign(s.mean)}">${cents(s.mean, 2)}</b></div>
      <div class="tile"><span>Won money</span><b>${pct(s.won)}</b></div>
      <div class="tile"><span>Fees per contract</span><b>${cents(-s.fees, 2)}</b></div>
      <div class="tile"><span>Return on cost</span><b class="${sign(s.roi)}">${pct(s.roi)}</b></div>
      <div class="tile"><span>Total at ${o.contracts} / leg</span><b class="${sign(s.total)}">${money(s.total)}</b></div></div>`;
    const kinds = s.n ? `<div class="pills">${Object.entries(s.kinds).map(([k, n]) => `<span class="pill">${esc(KIND[k] || k)} <i>${n}</i></span>`).join("")}</div>` : "";

    // One plain verdict first. The fill delay is the honest test: an edge that only exists "instantly" isn't real.
    const inst = (delays.find((x) => x.d === 0) || {}).s || {}, late = (delays.find((x) => x.d === 1) || {}).s || {};
    const plain = !s.n ? ["warn", "No trades", "The rule never triggered. Try a lower minimum on the left."]
      : s.lo > 0 && o.delay > 0 ? ["good", "Promising", `It made money even with a ${o.delay * minutes}-minute fill delay. Paper trade it before using real money.`]
      : s.lo > 0 ? ["warn", "Only if you're instant", `It looks profitable only when filled at the very moment it's seen, which no real order manages.${late.n ? ` One step later it makes ${cents(late.mean, 2)} a contract.` : ""}`]
      : s.hi < 0 ? ["bad", "Loses money", `After fees and a realistic delay this loses ${cents(-s.mean, 2).replace(/^[+−-]/, "")} a contract.${inst.n && inst.mean > 0 ? ` On paper, filled instantly, it would have made ${cents(inst.mean, 2)}: the gap closes before a real order arrives.` : ""}`]
      : ["warn", "Can't tell", `Too close to zero to call with ${s.n} games.`];
    $("out").innerHTML = `<div class="verdict ${plain[0]}"><b class="v">${plain[1]}</b><span>${plain[2]}</span></div>${head}<div class="pills">${verdict}${halves}${triedPill}</div>${tiles}
      ${s.n ? `<div class="grid2"><div><h3>Running profit, $ at ${o.contracts} contracts a leg</h3>${pnlChart(trades, o.contracts)}</div>
        <div><h3>What if your order takes a few minutes to fill?</h3><p class="hint" style="margin-bottom:6px">Real orders take time. Each row is the same rule filled later.</p>${delayTable(delays, o, minutes)}</div></div>` : delayTable(delays, o, minutes)}
      ${kinds}
      <div id="pick"></div>
      ${s.n ? `<details class="more"><summary>Every trade (${s.n})</summary><p class="hint" style="margin-bottom:8px">Click a row to see both sites' prices for that game above.</p><div class="tablewrap" id="table"></div></details>` : ""}
      ${honesty(o)}`;
    if (s.n) { drawTable(); if (S.pick == null) S.pick = bestExample(); drawPick(); }
  }

  function delayTable(delays, o, minutes) {
    const rows = delays.map(({ d, s }) => `<tr${d === o.delay ? ' class="on"' : ""}><td>${d ? `${d * minutes} min` : "Instant (optimistic)"}</td>
      <td class="n">${s.n || 0}</td><td class="n ${sign(s.mean)}">${s.n ? cents(s.mean, 2) : "–"}</td><td class="n">${s.n ? `${cents(s.lo)} to ${cents(s.hi)}` : "–"}</td><td class="n">${s.n ? pct(s.won) : "–"}</td></tr>`).join("");
    return `<div class="tablewrap"><table><thead><tr><th>Fill delay</th><th class="n">Trades</th><th class="n">Per contract</th><th class="n">95% range</th><th class="n">Won</th></tr></thead><tbody>${rows}</tbody></table></div>
      <p class="hint">Same rule, filled later. Real edges fade slowly; snapshot noise vanishes after one step.</p>`;
  }

  function honesty(o) {
    const notes = [];
    if (o.delay === 0) notes.push("A fill delay of 0 buys at the same snapshot that triggered the rule. No real system can do that; treat it as the ceiling.");
    const buysPoly = S.strat === "lock" || (S.strat === "gap" && o.buyOn === "poly") || (S.strat === "lag" && o.leader === "kalshi");
    if (buysPoly && S.src === "us") notes.push(`Polymarket US buys pay its real best ask, sampled every ${S.grid === "1" ? "minute" : "5 minutes"}. Gaps shorter than that don't show here; the trading program's live recordings catch those.`);
    else if (buysPoly) notes.push(`Polymarket buys pay its last price plus ${o.halfSpread}¢. Its real ask at that moment isn't recorded.`);
    notes.push("Results are per contract and assume the size was there. Thin books often show a price for only a few contracts.");
    return `<div class="compare">${notes.map(esc).join(" ")}</div>`;
  }

  // ------------------------------------------------------------------ running profit chart
  function pnlChart(T, n) {
    const W = 560, H = 210, L = 54, R = 10, Tp = 10, B = 24;
    let cum = 0; const ys = [0, ...T.map((t) => (cum += (t.net * n) / 100))];
    const lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo) * 0.08 || 1, y0 = lo - pad, y1 = hi + pad;
    const X = (i) => L + ((W - L - R) * i) / Math.max(1, ys.length - 1), Y = (v) => Tp + (H - Tp - B) * (1 - (v - y0) / (y1 - y0));
    const ticks = niceTicks(y0, y1, 4);
    const path = ys.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("");
    const color = cum >= 0 ? "var(--good)" : "var(--bad)";
    return `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Running profit over ${T.length} trades, ending at ${money(cum)}">
      ${ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${Y(t) + 4}" text-anchor="end">${money(t)}</text>`).join("")}
      <line x1="${L}" x2="${W - R}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--ink-3)"/>
      <path d="${path}L${X(ys.length - 1)},${Y(0)}L${X(0)},${Y(0)}Z" fill="${color}" opacity=".1"/>
      <path d="${path}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>
      <text x="${L}" y="${H - 6}">${esc(T[0].game.date)}</text><text x="${W - R}" y="${H - 6}" text-anchor="end">${esc(T[T.length - 1].game.date)}</text></svg></div>`;
  }
  function niceTicks(a, b, n) {
    const raw = (b - a) / n, mag = 10 ** Math.floor(Math.log10(Math.abs(raw) || 1)), e = raw / mag;
    const step = (e >= 7.5 ? 10 : e >= 3.5 ? 5 : e >= 1.5 ? 2 : 1) * mag, out = [];
    for (let t = Math.ceil(a / step) * step; t <= b + 1e-9; t += step) out.push(Math.abs(t) < 1e-9 ? 0 : t);
    return out;
  }

  // ------------------------------------------------------------------ trade table
  const legText = (l, g) => `${INST[l.inst] || l.inst} ${esc(g.codes[l.side] || g.names[l.side])} @ ${l.buy == null ? "–" : l.buy.toFixed(1)}¢`;
  const minuteOf = (g, i) => Math.round((g.t0 + i * g.step - g.start) / 60);
  const clock = (m) => (m < 0 ? `${-m} min before` : `min ${m}`);
  const SORTS = { date: (t) => t.game.start, net: (t) => t.net, seen: (t) => t.edgeSeen ?? t.gapSeen ?? Math.abs(t.leaderMove || 0) };
  function drawTable() {
    const el = $("table"); if (!el) return;
    const key = tableSort.replace("-", ""), dir = tableSort[0] === "-" ? -1 : 1;
    const order = trades.map((t, k) => k).sort((a, b) => dir * (SORTS[key](trades[a]) - SORTS[key](trades[b])));
    const seenLabel = { lock: "Locked profit seen", gap: "Gap seen", lag: "Leader move" }[S.strat];
    const arrow = (k) => (key === k ? (dir > 0 ? " ↑" : " ↓") : "");
    el.innerHTML = `<table><thead><tr><th data-sort="date" class="click">Game${arrow("date")}</th><th>Signal</th><th class="n click" data-sort="seen">${seenLabel}${arrow("seen")}</th><th>Bought</th><th>Outcome</th><th class="n click" data-sort="net">Per contract${arrow("net")}</th></tr></thead><tbody>
      ${order.slice(0, 400).map((k) => { const t = trades[k], g = t.game, seen = SORTS.seen(t);
        return `<tr class="click${k === S.pick ? " on" : ""}" data-t="${k}"><td>${esc(g.date)} ${esc(g.codes[1])} @ ${esc(g.codes[0])} <span class="hint">${esc(g.league.toUpperCase())}</span></td>
          <td>${clock(minuteOf(g, t.i))}</td><td class="n">${cents(seen)}</td><td>${t.legs.map((l) => legText(l, g)).join(" + ")}</td>
          <td>${esc(KIND[t.kind] || t.kind)}</td><td class="n ${sign(t.net)}">${cents(t.net, 2)}</td></tr>`; }).join("")}</tbody></table>
      ${trades.length > 400 ? `<p class="hint" style="padding:8px 10px">Showing 400 of ${trades.length}. Sort to see the rest.</p>` : ""}`;
  }
  // Start on an informative game: the trade whose result is closest to the strategy's average.
  function bestExample() {
    if (!trades.length) return null;
    const m = trades.reduce((s, t) => s + t.net, 0) / trades.length;
    return trades.reduce((b, t, k) => (Math.abs(t.net - m) < Math.abs(trades[b].net - m) ? k : b), 0);
  }

  // ------------------------------------------------------------------ one game, both venues
  function drawPick() {
    const el = $("pick"); if (!el) return;
    document.querySelectorAll("#table tr.on").forEach((r) => r.classList.remove("on"));
    const row = document.querySelector(`#table tr[data-t="${S.pick}"]`); if (row) row.classList.add("on");
    const t = trades[S.pick]; if (!t) { el.innerHTML = ""; return; }
    const g = t.game, o = opts();
    el.innerHTML = `<div class="gamecard"><div class="gamehead"><h3>${esc(g.names[1])} at ${esc(g.names[0])} · ${esc(g.date)}</h3>
      <span class="pill ${t.net > 0 ? "good" : "bad"}">${esc(KIND[t.kind] || t.kind)} <i>${cents(t.net, 2)}</i></span></div>
      ${gameChart(g, t, o)}
      <div class="legend"><span><i class="sw" style="background:var(--accent)"></i>Kalshi mid and bid–ask band, ${esc(g.codes[0])}</span>
        <span><i class="sw" style="background:var(--warn)"></i>Polymarket (dashed), ${esc(g.codes[0])}</span>
        <span><i class="sw" style="background:var(--line)"></i>Polymarket ignored (start blackout)</span>
        <span>● signal ◆ fill ✕ exit</span><span>${esc(g.codes[g.won])} won</span></div>
      <p class="hint">${tradeStory(t, g, o)}</p></div>`;
  }
  function tradeStory(t, g, o) {
    const at = (i) => clock(minuteOf(g, i));
    const legs = t.legs.map((l) => `${INST[l.inst]} ${g.codes[l.side]} at ${l.buy == null ? "no fill" : l.buy.toFixed(1) + "¢"} (seen ${isNaN(l.seen) ? "–" : l.seen.toFixed(1) + "¢"})`).join(" and ");
    const exit = t.exitAt != null ? ` Sold at ${t.sell.toFixed(1)}¢ ${at(t.exitAt)}.` : t.kind === "locked" ? " Both legs held to the result: one pays $1." : t.held ? ` Held to the result: ${g.codes[g.won]} won.` : "";
    return esc(`Signal ${at(t.i)}, filled ${at(t.e)}: ${legs}.${exit} Fees ${t.fees.toFixed(2)}¢ per contract.`);
  }
  function gameChart(g, t, o) {
    const W = 860, H = 240, L = 34, R = 10, Tp = 8, B = 22;
    const n = g.n, X = (i) => L + ((W - L - R) * i) / Math.max(1, n - 1), Y = (c) => Tp + (H - Tp - B) * (1 - c / 100);
    const kb = g.k[0].bid, ka = g.k[0].ask, ok = (i) => A.kLive(g, 0, i);
    // Kalshi band: one closed polygon per run of live samples.
    let band = "", run = [];
    const flush = () => { if (run.length) band += `<path d="M${run.map((i) => `${X(i).toFixed(1)},${Y(ka[i]).toFixed(1)}`).join("L")}L${run.slice().reverse().map((i) => `${X(i).toFixed(1)},${Y(kb[i]).toFixed(1)}`).join("L")}Z" fill="var(--accent)" opacity=".3"/>`; run = []; };
    for (let i = 0; i < n; i++) { if (ok(i)) run.push(i); else flush(); } flush();
    const line = (pick) => { let d = "", pen = false; for (let i = 0; i < n; i++) { const v = pick(i); if (isNaN(v)) { pen = false; continue; } d += `${pen ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`; pen = true; } return d; };
    const kMid = line((i) => (ok(i) ? (kb[i] + ka[i]) / 2 : NaN));
    const pOk = line((i) => (A.pLive(g, i, o) ? g.p[i] : NaN)), pAll = line((i) => (g.p[i] > 0 && g.p[i] < 100 ? g.p[i] : NaN));
    const iStart = Math.round((g.start - g.t0) / g.step), iEnd = Math.min(n - 1, Math.round((g.start + o.polyBlackout * 60 - g.t0) / g.step));
    const hours = []; for (let m = -60; ; m += 60) { const i = (g.start + m * 60 - g.t0) / g.step; if (i > n - 1) break; if (i >= 0) hours.push([i, m]); }
    const ySide = (l, i) => (l.side === 0 ? l.buy ?? l.seen : 100 - (l.buy ?? l.seen));   // plotted on team A's scale
    const marks = t.legs.map((l) => {
      const y = ySide(l, t.e);
      return isNaN(y) ? "" : `<circle cx="${X(t.i)}" cy="${Y(l.side === 0 ? l.seen : 100 - l.seen)}" r="4" fill="var(--ink)"/><rect x="${X(t.e) - 4.5}" y="${Y(y) - 4.5}" width="9" height="9" transform="rotate(45 ${X(t.e)} ${Y(y)})" fill="var(--ink)" stroke="var(--sheet)" stroke-width="1.5"/>`;
    }).join("");
    const exit = t.exitAt != null ? (() => { const l = t.legs[0], y = l.side === 0 ? t.sell : 100 - t.sell;
      return `<text x="${X(t.exitAt)}" y="${Y(y) + 4}" text-anchor="middle" style="fill:var(--ink);font-size:14px">✕</text>`; })() : "";
    return `<div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Kalshi and Polymarket prices for ${esc(g.codes[0])} during the game">
      ${[0, 25, 50, 75, 100].map((c) => `<line x1="${L}" x2="${W - R}" y1="${Y(c)}" y2="${Y(c)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${Y(c) + 4}" text-anchor="end">${c}</text>`).join("")}
      ${iStart >= 0 && iStart < n ? `<rect x="${X(iStart)}" y="${Tp}" width="${Math.max(0, X(iEnd) - X(iStart))}" height="${H - Tp - B}" fill="var(--line-2)"/><line x1="${X(iStart)}" x2="${X(iStart)}" y1="${Tp}" y2="${H - B}" stroke="var(--ink-3)" stroke-dasharray="3 3"/>` : ""}
      ${hours.map(([i, m]) => `<text x="${X(i)}" y="${H - 6}" text-anchor="middle">${m === 0 ? "start" : m < 0 ? `${m}m` : `+${m / 60}h`}</text>`).join("")}
      ${band}<path d="${kMid}" fill="none" stroke="var(--accent)" stroke-width="1.4"/><path d="${pAll}" fill="none" stroke="var(--warn)" stroke-width="1" opacity=".35"/><path d="${pOk}" fill="none" stroke="var(--warn)" stroke-width="1.6" stroke-dasharray="5 3"/>
      <line x1="${X(t.i)}" x2="${X(t.i)}" y1="${Tp}" y2="${H - B}" stroke="var(--ink)" opacity=".25"/>${marks}${exit}</svg></div>`;
  }

  // ------------------------------------------------------------------ export for the live trading program
  function exportStrategy() {
    const o = opts(), s = A.summary(trades, o.contracts), st = STRATS[S.strat];
    const params = Object.fromEntries(Object.keys(A.STRATS[S.strat].params).map((k) => [k, o[k]]));
    const name = `${st.name} ${S.strat === "lock" ? `${o.legA}/${o.legB} ≥${o.minEdge}¢` : S.strat === "gap" ? `${o.buyOn} gap ≥${o.gap}¢` : `${o.leader} leads ${o.move}¢`}`;
    const file = {
      format: "arblab.strategy/1", kind: "arb", name, created: new Date().toISOString(), source_url: location.href,
      rule: { strategy: S.strat, params, window: o.window, leagues: S.leagues.map((l) => ({ id: l, series: LG()[l].series })) },
      execution: { delay_samples: o.delay, grid_seconds: S.grid === "1" ? 60 : 300, exec: o.exec, contracts: o.contracts,
        poly_source: S.src, poly_fee: o.polyFee, poly_half_spread: S.src === "us" ? 0 : o.halfSpread, poly_blackout_min: o.polyBlackout, paper: true },
      backtest: s.n ? { games: games.length, trades: s.n, mean_cents: +s.mean.toFixed(3), ci95_cents: [+s.lo.toFixed(3), +s.hi.toFixed(3)],
        win_rate: +s.won.toFixed(4), fees_cents: +s.fees.toFixed(3), variants_tried: tried.size, data_built: IX.built } : { trades: 0 },
    };
    const blob = new Blob([JSON.stringify(file, null, 2) + "\n"], { type: "application/json" });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: `${name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}.arblab.json` });
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    window.ARBLAB_EXPORT = file;                     // for tests
    flash($("export"), "Downloaded");
  }

  // ------------------------------------------------------------------ start
  function eyebrow() {
    const ids = leagueIds(), total = ids.reduce((s, l) => s + (LG()[l].n5 || 0), 0);
    $("eyebrow").textContent = `Kalshi × ${S.src === "us" ? "Polymarket US" : "Polymarket (international)"} · ${total.toLocaleString()} matched games · ${ids.length} leagues`;
  }
  readHash(); wireStatic(); drawControls(); eyebrow(); run();
})();
