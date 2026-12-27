(function () {
  const ALL = window.DATASETS, $ = (id) => document.getElementById(id);
  // Two pages share this engine: the strategy builder (all-sports price paths) and the case studies (the original research).
  const MODE = document.body.dataset.mode === "build" ? "build" : "research";
  const DS = Object.fromEntries(Object.entries(ALL).filter(([k]) => (MODE === "build") === (k === "paths")));
  const PRESETS = window.PRESETS.map((p, i) => Object.assign({ i }, p)).filter((p) => DS[p.ds]);
  const STAKE = 10;
  const S = { ds: Object.keys(DS)[0], moment: null, side: null, pmin: 1, pmax: 99, filters: [], from: "", to: "",
              take: "all", n: 1000, seed: 1, tab: "bet", x: null, bins: 5, preset: null, params: {}, exit: {}, leg2: null };

  // ---------------------------------------------------------------- math
  const fee = (p, c) => Math.ceil(0.07 * c * p * (1 - p) * 100 - 1e-9) / 100;
  const pnl = (p, won) => { const c = STAKE / p; return (won ? c - STAKE : -STAKE) - fee(p, c); };
  const sellPnl = (p, q) => { const c = STAKE / p; return c * q - STAKE - fee(p, c) - fee(q, c); };   // sold early at q: fee both ways
  const odds = (p) => p >= 0.5 ? "−" + Math.round(100 * p / (1 - p)) : "+" + Math.round(100 * (1 - p) / p);
  const pct = (v, d = 1) => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%";
  const money = (v) => (v > 0 ? "+$" : v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 });
  const median = (a) => { const s = [...a].sort((x, y) => x - y); return s.length ? s[Math.floor((s.length - 1) / 2)] : NaN; };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  function rng(seed) { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }

  const ds = () => DS[S.ds];
  const col = (k) => ds().cols.find((c) => c.key === k);
  const moment = () => ds().moments.find((m) => m.id === S.moment) || ds().moments[0];
  const momentAt = () => moment().at ?? 0;
  const sides = () => (ds().sidesFor ? ds().sidesFor(S.moment) : ds().sides);
  const val = (b, k) => (b.x && k in b.x ? b.x[k] : b.r[k]);
  const fmtVal = (c, v) => v == null ? "—" : c.type === "bool" ? (v ? "Yes" : "No") : c.pct ? (v * 100).toFixed(0) + "¢" : typeof v === "number" ? +v.toFixed(1) : v;

  // ---------------------------------------------------------------- the strategy as a link, and saved strategies
  const KEYS = ["ds", "moment", "side", "pmin", "pmax", "filters", "from", "to", "take", "n", "seed", "params", "exit", "leg2"];
  const snapshot = () => { const o = {}; KEYS.forEach((k) => (o[k] = S[k])); if (ds().leagues) o.on = ds().leagues.filter((l) => ds().on[l]); return o; };
  function restore(o) {
    if (!o || !DS[o.ds]) return false;
    KEYS.forEach((k) => { if (o[k] !== undefined) S[k] = JSON.parse(JSON.stringify(o[k])); });
    if (o.on && DS[o.ds].leagues) DS[o.ds].leagues.forEach((l) => (DS[o.ds].on[l] = o.on.includes(l)));
    S.preset = null; return true;
  }
  // A strategy file the trading program runs live (format: arblab/strategy.py). Only the builder's own rules.
  function exportStrategy() {
    toHash();
    if (S.leg2) { const n = $("exportnote"); if (n) n.innerHTML = "<b>Two-buy positions can't be exported yet:</b> the trading program runs one buy per game. Remove the second buy to export the first one."; return null; }
    const st = stats(bets(sample())), r = (v) => (v == null || isNaN(v) ? null : +v.toFixed(4));
    const name = (($("savename") || {}).value || "").trim() || describe();
    const doc = {
      format: "arblab.strategy/1", name, kind: "game", created: new Date().toISOString(), source_url: location.href,
      rule: { leagues: ds().leagues.filter((l) => ds().on[l]), moment: S.moment, side: S.side, params: S.params, exit: S.exit,
              pmin: S.pmin, pmax: S.pmax, filters: S.filters },
      execution: { venue: "kalshi", fill: "first live ask 1-3 samples after the trigger (pre-game: the ask at that moment)",
                   sample_minutes: 2, stake_in_backtest: STAKE },
      backtest: st ? { bets: st.n, win_rate: r(st.won), roi: r(st.roi), roi_lo: r(st.lo), roi_hi: r(st.hi), net: r(st.net),
                       staked: st.staked, first_date: st.d1, last_date: st.d3, halves: [r(st.r1), r(st.r2)],
                       sample: { from: S.from || null, to: S.to || null, take: S.take, n: S.n } } : null,
    };
    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "strategy";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2) + "\n"], { type: "application/json" }));
    a.download = slug + ".arblab.json"; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    return doc;
  }
  window.ARBLAB_EXPORT = exportStrategy;
  const toHash = () => { try { history.replaceState(null, "", "#" + encodeURIComponent(JSON.stringify(snapshot()))); } catch (e) {} };
  const fromHash = () => { try { return location.hash.length > 1 && restore(JSON.parse(decodeURIComponent(location.hash.slice(1)))); } catch (e) { return false; } };
  const STORE = "edgelab-saved-" + MODE;
  const saved = () => { try { return JSON.parse(localStorage.getItem(STORE) || "[]"); } catch (e) { return []; } };
  const setSaved = (a) => { try { localStorage.setItem(STORE, JSON.stringify(a)); } catch (e) {} };

  // ---------------------------------------------------------------- sample → filters → bets
  function sample() {
    let rows = ds().rows.filter((r) => (!S.from || r.date >= S.from) && (!S.to || r.date <= S.to));
    const n = Math.max(1, S.n | 0);
    if (S.take === "recent") rows = [...rows].sort((a, b) => b.date.localeCompare(a.date)).slice(0, n);
    if (S.take === "random") { const R = rng(S.seed); rows = rows.map((r) => [R(), r]).sort((a, b) => a[0] - b[0]).slice(0, n).map((x) => x[1]); }
    return rows;
  }
  function passes(v, f) {
    const c = col(f.key); if (!c) return true;
    if (c.type === "text") return !f.val || (v != null && String(v).toLowerCase().includes(String(f.val).toLowerCase()));
    if (v == null) return false;
    if (c.type === "bool") return f.val === "" || f.val == null || v === (f.val === true || f.val === "true");
    if (c.type === "cat") return !f.val || v === f.val;
    const lo = f.min === "" || f.min == null ? -Infinity : +f.min, hi = f.max === "" || f.max == null ? Infinity : +f.max;
    return c.type === "date" ? (!f.min || v >= f.min) && (!f.max || v <= f.max) : v >= lo && v <= hi;
  }
  function bets(rows, over) {
    if (over) { const keep = {}; KEYS.forEach((k) => (keep[k] = S[k])); Object.assign(S, over); try { return bets(rows); } finally { Object.assign(S, keep); } }
    const out = [], stat = S.filters.filter((f) => !(col(f.key) || {}).dyn), dyn = S.filters.filter((f) => (col(f.key) || {}).dyn);
    for (const r of rows) {
      if (!stat.every((f) => passes(r[f.key], f))) continue;
      const b = ds().bet(r, S.moment, S.side, S.params, S.exit);
      if (!b || b.p == null || !(b.p > 0.009 && b.p < 0.991)) continue;
      if (b.p * 100 < S.pmin - 1e-9 || b.p * 100 > S.pmax + 1e-9) continue;
      if (!dyn.every((f) => passes(b.x ? b.x[f.key] : null, f))) continue;
      b.r = r; b.net = b.sell != null ? sellPnl(b.p, b.sell) : pnl(b.p, b.won);
      if (b.sell != null) { b.held = b.won; b.won = b.net > 0; }
      b.stake = STAKE;
      // A second buy in the same game: one position, judged as a whole (both stakes, both fees, one payout each).
      const L2 = S.leg2;
      if (L2 && MODE === "build") {
        const c = ds().bet(r, L2.moment, L2.side, L2.params || {}, {}, Math.max(0, b.e));
        if (c && c.p != null && c.p > 0.009 && c.p < 0.991) {
          const n2 = pnl(c.p, c.won);
          b.leg2 = c; b.kind = c.s === b.s ? "double" : "hedge";
          b.net += n2; b.stake += STAKE; b.won = b.net > 0;
          b.pick = `${b.pick} ${Math.round(b.p * 100)}¢, then ${c.pick} ${Math.round(c.p * 100)}¢`;
        } else b.kind = "one";
      }
      out.push(b);
    }
    return out.sort((a, b) => a.r.date.localeCompare(b.r.date));
  }
  function stats(B) {
    const n = B.length; if (!n) return null;
    const nets = B.map((b) => b.net), mean = nets.reduce((s, x) => s + x, 0) / n;
    const staked = B.reduce((s, b) => s + (b.stake || STAKE), 0), ms = staked / n;     // average stake per game
    const sd = Math.sqrt(nets.reduce((s, x) => s + (x - mean) ** 2, 0) / Math.max(1, n - 1));
    const half = Math.floor(n / 2), h1 = nets.slice(0, half), h2 = nets.slice(half);
    const avg = (a) => a.length ? a.reduce((s, x) => s + x, 0) / a.length / ms : NaN;
    return { n, won: B.filter((b) => b.won).length / n, odds: odds(median(B.map((b) => b.p))), staked,
             net: mean * n, roi: mean / ms, lo: (mean - 1.96 * sd / Math.sqrt(n)) / ms, hi: (mean + 1.96 * sd / Math.sqrt(n)) / ms,
             r1: avg(h1), r2: avg(h2), d1: B[0].r.date, d2: B[half]?.r.date, d3: B[n - 1].r.date, n1: h1.length, n2: h2.length };
  }

  // ---------------------------------------------------------------- controls
  function fillSelect(el, items, val) { el.innerHTML = items.map((i) => `<option value="${esc(i.id)}"${i.id === val ? " selected" : ""}>${esc(i.label)}</option>`).join(""); }
  function renderDatasetButtons() {
    $("dataset").innerHTML = Object.entries(DS).map(([k, d]) => `<button aria-pressed="${k === S.ds}" data-ds="${k}">${esc(d.label)}</button>`).join("");
    $("dataset").hidden = Object.keys(DS).length < 2;
  }
  function renderPresets() {
    const groups = {};
    PRESETS.forEach((p, i) => (groups[p.ds] = groups[p.ds] || []).push(`<option value="${i}"${S.preset === i ? " selected" : ""}>${esc(p.label)}</option>`));
    $("preset").innerHTML = `<option value="">${MODE === "build" ? "Load an example strategy…" : "Load a strategy from the research…"}</option>` +
      Object.entries(groups).map(([k, o]) => `<optgroup label="${esc(DS[k].label)}">${o.join("")}</optgroup>`).join("");
  }
  function catValues(key) {
    const counts = {}; ds().rows.forEach((r) => { if (r[key] != null) counts[r[key]] = (counts[r[key]] || 0) + 1; });
    return Object.entries(counts).sort((a, b) => b[1] - a[1]).map((e) => e[0]);
  }
  function renderFilters() {
    const allowed = ds().cols.filter((c) => c.at <= momentAt());
    $("filters").innerHTML = S.filters.map((f, i) => {
      const c = col(f.key) || allowed[0];
      const opts = allowed.map((a) => `<option value="${a.key}"${a.key === c.key ? " selected" : ""}>${esc(a.label)}</option>`).join("");
      let vals;
      if (c.type === "bool") vals = `<div class="vals one"><select data-i="${i}" data-f="val"><option value="true"${f.val === true || f.val === "true" ? " selected" : ""}>Yes</option><option value="false"${f.val === false || f.val === "false" ? " selected" : ""}>No</option></select></div>`;
      else if (c.type === "text") vals = `<div class="vals one"><input type="text" placeholder="e.g. Lakers" data-i="${i}" data-f="val" value="${esc(f.val ?? "")}"></div>`;
      else if (c.type === "cat") vals = `<div class="vals one"><select data-i="${i}" data-f="val">${catValues(c.key).map((v) => `<option${v === String(f.val) ? " selected" : ""}>${esc(v)}</option>`).join("")}</select></div>`;
      else { const t = c.type === "date" ? "date" : "number", st = c.pct ? ' step="0.01"' : ' step="1"';
        vals = `<div class="vals"><input type="${t}"${st} placeholder="min" data-i="${i}" data-f="min" value="${esc(f.min ?? "")}"><input type="${t}"${st} placeholder="max" data-i="${i}" data-f="max" value="${esc(f.max ?? "")}"></div>`; }
      return `<div class="filter"><select data-i="${i}" data-f="key">${opts}</select><button class="x" data-rm="${i}" aria-label="Remove condition">×</button>${vals}${c.pct ? '<span class="hint" style="grid-column:1/-1">Prices as decimals: 0.70 = 70¢ = −233</span>' : ""}</div>`;
    }).join("") || `<p class="hint">No conditions. Every ${ds().unit.replace(/s$/, "")} in the sample counts.</p>`;
  }
  function syncControls() {
    const d = ds();
    renderDatasetButtons(); renderPresets();
    if (!d.moments.some((m) => m.id === S.moment)) S.moment = d.moments[0].id;
    if (!sides().some((s) => s.id === S.side)) S.side = sides()[0].id;
    fillSelect($("moment"), d.moments, S.moment); fillSelect($("side"), sides(), S.side);
    const ps = moment().params || [];
    ps.forEach((p) => { if (S.params[p.id] == null) S.params[p.id] = p.def; });
    $("params").innerHTML = ps.map((p) => `<label class="field"><span>${esc(p.label)}</span>${p.options
      ? `<select data-p="${p.id}">${p.options.map((o) => `<option value="${o.id}"${o.id === S.params[p.id] ? " selected" : ""}>${esc(o.label[0].toUpperCase() + o.label.slice(1))}</option>`).join("")}</select>`
      : `<input type="number" data-p="${p.id}" min="${p.min}" max="${p.max}" value="${esc(S.params[p.id])}">`}</label>`).join("");
    $("params").hidden = !ps.length;
    $("exitpanel").hidden = !(d.exits && momentAt() > 0);
    for (const k of ["tp", "sl", "tm"]) $("exit-" + k).value = S.exit[k] ?? "";
    $("leaguebox").hidden = !d.leagues;
    if (d.leagues) $("leagues").innerHTML = d.leagues.map((l) => `<button class="chip" aria-pressed="${!!d.on[l]}" data-lg="${l}" title="${d.meta[l].n.toLocaleString()} games, ${d.meta[l].first} to ${d.meta[l].last}">${esc(d.meta[l].label)} <i>${d.meta[l].n.toLocaleString()}</i></button>`).join("");
    $("dsnote").textContent = d.note || ""; $("dsnote").hidden = !d.note;
    const dates = d.rows.map((r) => r.date).sort();
    if (!dates.length) dates.push("2025-01-01");
    for (const id of ["from", "to"]) { $(id).min = dates[0]; $(id).max = dates[dates.length - 1]; }
    $("from").value = S.from || dates[0]; $("to").value = S.to || dates[dates.length - 1];
    $("take").value = S.take; $("n").value = S.n; $("n").disabled = S.take === "all"; $("reshuffle").hidden = S.take !== "random";
    $("pmin").value = S.pmin; $("pmax").value = S.pmax;
    $("oddsnote").textContent = `${S.pmin}¢–${S.pmax}¢ is ${odds(Math.max(.01, S.pmin / 100))} to ${odds(Math.min(.99, S.pmax / 100))} in sportsbook odds.`;
    renderFilters();
    if ($("leg2moment")) {             // the optional second buy (builder only): in-game moments, its own side and settings
      const ins = d.moments.filter((m) => (m.at ?? 0) > 0);
      if (S.leg2 && !ins.some((m) => m.id === S.leg2.moment)) S.leg2 = null;
      $("leg2moment").innerHTML = `<option value="">No second buy</option>` + ins.map((m) => `<option value="${esc(m.id)}"${S.leg2 && S.leg2.moment === m.id ? " selected" : ""}>${esc(m.label)}</option>`).join("");
      const on = !!S.leg2; $("leg2more").hidden = !on;
      if (on) {
        const m = leg2Moment(), sd = d.sidesFor ? d.sidesFor(m.id) : d.sides, ps = m.params || [];
        if (!sd.some((x) => x.id === S.leg2.side)) S.leg2.side = sd[0].id;
        S.leg2.params = S.leg2.params || {}; ps.forEach((p) => { if (S.leg2.params[p.id] == null) S.leg2.params[p.id] = p.def; });
        fillSelect($("leg2side"), sd, S.leg2.side);
        $("leg2params").innerHTML = ps.map((p) => `<label class="field"><span>${esc(p.label)}</span>${p.options
          ? `<select data-p2="${p.id}">${p.options.map((o) => `<option value="${o.id}"${o.id === S.leg2.params[p.id] ? " selected" : ""}>${esc(o.label[0].toUpperCase() + o.label.slice(1))}</option>`).join("")}</select>`
          : `<input type="number" data-p2="${p.id}" min="${p.min}" max="${p.max}" value="${esc(S.leg2.params[p.id])}">`}</label>`).join("");
        $("leg2params").hidden = !ps.length;
      }
    }
    if (!S.x || !col(S.x)) S.x = d.defaultX;
    $("xcol").innerHTML = d.cols.filter((c) => c.type !== "date" && c.type !== "text").map((c) =>
      `<option value="${c.key}"${c.key === S.x ? " selected" : ""}>${esc(c.label)}${c.at > momentAt() ? " (after your bet)" : ""}</option>`).join("");
    $("bins").value = S.bins;
    for (const t of ["bet", "link", "scan", "mine"]) { $("tab-" + t).setAttribute("aria-selected", S.tab === t); $("view-" + t).hidden = S.tab !== t; }
  }

  // ---------------------------------------------------------------- charts (plain SVG)
  function pnlChart(B) {
    const W = 640, H = 220, L = 52, R = 12, T = 12, Bm = 26;
    let cum = 0; const pts = B.map((b, i) => ({ i, y: (cum += b.net), b }));
    const ys = [0, ...pts.map((p) => p.y)], lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo) * 0.08 || 10;
    const y0 = lo - pad, y1 = hi + pad, X = (i) => L + (W - L - R) * (pts.length > 1 ? i / (pts.length - 1) : 0.5), Y = (v) => T + (H - T - Bm) * (1 - (v - y0) / (y1 - y0));
    const ticks = niceTicks(y0, y1, 4);
    const grid = ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line-2)"/><text x="${L - 8}" y="${Y(t) + 4}" text-anchor="end">${money(t)}</text>`).join("");
    const line = pts.map((p, k) => `${k ? "L" : "M"}${X(p.i).toFixed(1)},${Y(p.y).toFixed(1)}`).join("");
    const area = pts.length ? `${line}L${X(pts[pts.length - 1].i)},${Y(0)}L${X(0)},${Y(0)}Z` : "";
    const end = pts[pts.length - 1], color = end && end.y >= 0 ? "var(--good)" : "var(--bad)";
    return `<div class="chart" data-kind="pnl"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Running profit over ${B.length} bets">
      ${grid}<line x1="${L}" x2="${W - R}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--ink-3)" stroke-width="1"/>
      <path d="${area}" fill="${color}" opacity=".10"/><path d="${line}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>
      ${end ? `<circle cx="${X(end.i)}" cy="${Y(end.y)}" r="4" fill="${color}" stroke="var(--sheet)" stroke-width="2"/>` : ""}
      <text x="${L}" y="${H - 6}">${esc(B[0]?.r.date || "")}</text><text x="${W - R}" y="${H - 6}" text-anchor="end">${esc(end?.b.r.date || "")}</text>
      <line class="cross" x1="0" x2="0" y1="${T}" y2="${H - Bm}" stroke="var(--ink-3)" stroke-dasharray="3 3" opacity="0"/>
      <rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - Bm}" fill="transparent" class="hit"/></svg><div class="tip" hidden></div></div>`;
  }
  function niceTicks(a, b, n) {
    const step0 = (b - a) / n, mag = 10 ** Math.floor(Math.log10(Math.abs(step0) || 1)), err = step0 / mag;
    const step = (err >= 7.5 ? 10 : err >= 3.5 ? 5 : err >= 1.5 ? 2 : 1) * mag, out = [];
    for (let t = Math.ceil(a / step) * step; t <= b; t += step) out.push(Math.abs(t) < 1e-9 ? 0 : t);
    return out;
  }
  function wirePnl(root, B) {
    const ch = root.querySelector('[data-kind="pnl"]'); if (!ch || !B.length) return;
    const svg = ch.querySelector("svg"), tip = ch.querySelector(".tip"), cross = svg.querySelector(".cross");
    let cum = 0; const cums = B.map((b) => (cum += b.net));
    const move = (ev) => {
      const rc = svg.getBoundingClientRect(), vx = (ev.clientX - rc.left) / rc.width * 640;
      const i = Math.max(0, Math.min(B.length - 1, Math.round((vx - 52) / (640 - 64) * (B.length - 1))));
      const x = 52 + (640 - 64) * (B.length > 1 ? i / (B.length - 1) : .5), b = B[i];
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("opacity", 1);
      tip.hidden = false; tip.style.left = (x / 640 * rc.width) + "px"; tip.style.top = "30px";
      tip.innerHTML = `Bet ${i + 1} · ${esc(b.r.date)}<br>${esc(b.pick)} at ${Math.round(b.p * 100)}¢ · ${b.won ? "won" : "lost"} ${money(b.net)}<br>Running total ${money(cums[i])}`;
    };
    svg.addEventListener("pointermove", move); svg.addEventListener("pointerleave", () => { tip.hidden = true; cross.setAttribute("opacity", 0); });
  }
  function linkChart(G) {
    const W = 640, H = 240, L = 40, R = 12, T = 14, Bm = 44, n = G.length, bw = (W - L - R) / n;
    const Y = (v) => T + (H - T - Bm) * (1 - v);
    const grid = [0, .25, .5, .75, 1].map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${Y(t) + 4}" text-anchor="end">${t * 100}%</text>`).join("");
    const bars = G.map((g, i) => {
      const x = L + i * bw + bw * 0.18, w = bw * 0.64, top = Y(g.won), mk = Y(g.price);
      return `<g class="bar" data-i="${i}"><rect x="${L + i * bw}" y="${T}" width="${bw}" height="${H - T - Bm}" fill="transparent"/>
        <path d="M${x},${Y(0)}V${top + 4}Q${x},${top} ${x + 4},${top}H${x + w - 4}Q${x + w},${top} ${x + w},${top + 4}V${Y(0)}Z" fill="var(--accent)" opacity=".85"/>
        <line x1="${x - 4}" x2="${x + w + 4}" y1="${mk}" y2="${mk}" stroke="var(--ink)" stroke-width="2.5"/>
        <text x="${L + i * bw + bw / 2}" y="${H - 26}" text-anchor="middle">${esc(g.label)}</text>
        <text x="${L + i * bw + bw / 2}" y="${H - 12}" text-anchor="middle">n=${g.n}</text></g>`;
    }).join("");
    return `<div class="legend"><span><i class="sw" style="background:var(--accent)"></i>How often your pick actually won</span><span><i class="sw" style="background:var(--ink);height:3px"></i>What the Kalshi price implied</span></div>
      <div class="chart" data-kind="link"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Win rate versus market price by group">${grid}${bars}
      <line x1="${L}" x2="${W - R}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--ink-3)"/></svg><div class="tip" hidden></div></div>`;
  }
  function wireLink(root, G) {
    const ch = root.querySelector('[data-kind="link"]'); if (!ch) return;
    const tip = ch.querySelector(".tip"), svg = ch.querySelector("svg");
    svg.querySelectorAll(".bar").forEach((el) => {
      el.addEventListener("pointerenter", () => {
        const g = G[+el.dataset.i], rc = svg.getBoundingClientRect(), n = G.length;
        tip.hidden = false; tip.style.left = ((40 + (+el.dataset.i + .5) * (588 / n)) / 640 * rc.width) + "px"; tip.style.top = "20px";
        tip.innerHTML = `${esc(g.label)} · ${g.n} bets<br>Won ${(g.won * 100).toFixed(1)}% · price said ${(g.price * 100).toFixed(1)}%<br>Return ${pct(g.roi)}`;
      });
      el.addEventListener("pointerleave", () => (tip.hidden = true));
    });
  }

  // ---------------------------------------------------------------- views
  const sideLabel = () => sides().find((s) => s.id === S.side).label.toLowerCase();
  const momentLabel = () => { const m = moment(); return typeof m.phrase === "function" ? m.phrase(S.params) : m.phrase || m.label.toLowerCase(); };
  // The optional second buy, in words: ", then buying the team that triggered it the first time either team drops 5¢ within 2 minutes"
  const leg2Moment = () => S.leg2 && ds().moments.find((m) => m.id === S.leg2.moment);
  const leg2Label = () => { const m = leg2Moment(); if (!m) return ""; const sd = (ds().sidesFor ? ds().sidesFor(m.id) : ds().sides).find((x) => x.id === S.leg2.side);
    const who = S.leg2.side === "trig" && /crash|drop/.test(m.id) ? "the side whose price fell" : S.leg2.side === "trig" && /spike|rise/.test(m.id) ? "the side whose price jumped" : sd ? sd.label.toLowerCase() : "a team";
    return `, then buying ${who} ${typeof m.phrase === "function" ? m.phrase(S.leg2.params || {}) : m.phrase || m.label.toLowerCase()}`; };
  const exitLabel = () => { const e = S.exit, a = []; if (+e.tp) a.push(`selling at +${+e.tp}¢`); if (+e.sl) a.push(`stopping out at −${+e.sl}¢`); if (+e.tm) a.push(`selling after ${+e.tm} minutes`);
    return a.length && ds().exits && momentAt() > 0 ? ` (${a.join(", ")}, otherwise holding to the end)` : ""; };
  function renderBet(rows) {
    const B = bets(rows), st = stats(B), v = $("view-bet"), pre = S.preset != null ? PRESETS[S.preset] : null;
    const compare = pre && pre.ds === S.ds && pre.orig ? `<p class="compare"><b>Original research result</b> for “${esc(pre.label)}”: ${esc(pre.orig)}. That run used a smaller, older data pull; the numbers above use the fresh one.</p>` : "";
    if (!st) { v.innerHTML = compare + `<div class="empty">No bets match these settings. Try widening the price range or removing a condition.</div>`; return; }
    const luck = st.lo > 0 ? ["good", "Likely a real edge", "even the low end of the likely range is profitable"]
      : st.hi < 0 ? ["bad", "Reliably loses", "even the high end of the likely range loses money"]
      : ["warn", "Could be luck", `the likely range runs from ${pct(st.lo)} to ${pct(st.hi)}`];
    const halves = st.n < 20 ? ["", "Too few bets to split", ""] : st.r1 > 0 && st.r2 > 0 ? ["good", "Held up in both halves", ""] : st.r1 < 0 && st.r2 < 0 ? ["bad", "Lost in both halves", ""] : ["warn", "Only worked in one half", ""];
    const buckets = [[1, 20], [20, 40], [40, 60], [60, 80], [80, 99]].map(([a, b]) => {
      const x = B.filter((q) => q.p * 100 >= a && q.p * 100 < (b === 99 ? 100 : b)), s = stats(x);
      return s ? `<tr><td>${a}–${b}¢ <span class="hint">(${odds(a / 100)} to ${odds(Math.min(.99, b / 100))})</span></td><td class="n">${s.n}</td><td class="n">${(s.won * 100).toFixed(1)}%</td><td class="n ${s.roi >= 0 ? "pos" : "neg"}">${pct(s.roi)}</td></tr>` : "";
    }).join("");
    const recent = B.slice(-60).reverse().map((b) => `<tr><td>${esc(b.r.date)}</td><td>${esc(b.r.match)}</td><td>${esc(b.pick)}</td><td class="n">${Math.round(b.p * 100)}¢ <span class="hint">${odds(b.p)}</span></td><td>${b.sell != null ? "Sold " + Math.round(b.sell * 100) + "¢" : b.won ? "Won" : "Lost"}</td><td class="n ${b.net >= 0 ? "pos" : "neg"}">${money(b.net)}</td></tr>`).join("");
    // One plain verdict first, for someone who reads nothing else.
    const verdict = st.n < 30 ? ["warn", "Too few bets", `Only ${st.n} bets matched, which is too few to tell skill from luck. Widen the price range or add leagues.`]
      : st.lo > 0 && st.r1 > 0 && st.r2 > 0 ? ["good", "Promising", "It made money, the profit is unlikely to be luck, and it worked in both halves of the data. Before real money, it still needs to work on new games (see Results)."]
      : st.lo > 0 ? ["warn", "Mixed", "It made money overall, but only in one half of the data. That often means luck."]
      : st.hi < 0 ? ["bad", "Loses money", "Even the most generous reading loses money after fees. Don't trade this."]
      : st.roi > 0 ? ["warn", "Could be luck", "It made a little money, but a result this size happens by chance all the time. Not proven."]
      : ["bad", "Loses money", "It lost money after fees. The loss could partly be bad luck, but there's no sign of an edge."];
    v.innerHTML = `<div style="display:grid;gap:16px">
      <div class="verdict ${verdict[0]}"><b class="v">${verdict[1]}</b><span>${verdict[2]}</span></div>
      <p class="headline">${S.leg2 ? "Buying" : "Betting"} <b>${esc(sideLabel())}</b> ${esc(momentLabel())}${esc(exitLabel())}${esc(leg2Label())} in <b>${st.n.toLocaleString()}</b> ${ds().unit} would have ${st.net >= 0 ? "made" : "lost"} <b class="${st.net >= 0 ? "pos" : "neg"}">${money(st.net).replace(/^[+−]/, "")}</b> on $${st.staked.toLocaleString()} staked, a <b class="${st.roi >= 0 ? "pos" : "neg"}">${pct(st.roi)}</b> return.</p>
      ${compare}${S.leg2 ? hedgeHTML(B) : ""}
      <div class="tiles">
        <div class="tile"><span>Bets</span><b>${st.n.toLocaleString()}</b></div>
        <div class="tile"><span>${exitLabel() ? "Made money" : "Won"}</span><b>${(st.won * 100).toFixed(1)}%</b></div>
        <div class="tile"><span>Typical odds</span><b>${st.odds}</b></div>
        <div class="tile"><span>Staked</span><b>$${st.staked.toLocaleString()}</b></div>
        <div class="tile"><span>Net</span><b class="${st.net >= 0 ? "pos" : "neg"}">${money(st.net)}</b></div>
        <div class="tile"><span>Return</span><b class="${st.roi >= 0 ? "pos" : "neg"}">${pct(st.roi)}</b></div>
      </div>
      <div class="pills"><span class="pill ${luck[0]}"><i>${luck[1]}</i> ${luck[2]}</span>
        <span class="pill ${halves[0]}"><i>${halves[1]}</i> ${st.n >= 20 ? `${esc(st.d1)} → ${esc(st.d2)}: ${pct(st.r1)} · ${esc(st.d2)} → ${esc(st.d3)}: ${pct(st.r2)}` : ""}</span></div>
      <div><h3 style="margin-bottom:8px">Running profit, bet by bet</h3>${pnlChart(B)}</div>
      ${SWEEP[S.moment] ? `<div id="sweepout"><button class="btn" id="sweep">Check sensitivity: rerun at other thresholds</button></div>` : ""}
      <div class="grid2">
        <div><h3 style="margin-bottom:8px">By the price you paid</h3><div class="tablewrap"><table><thead><tr><th>Price</th><th class="n">Bets</th><th class="n">Won</th><th class="n">Return</th></tr></thead><tbody>${buckets}</tbody></table></div>
          <p class="hint" style="margin-top:8px">Long shots (cheap prices) usually lose more than favorites. That's the favorite-longshot bias.</p></div>
        <div><h3 style="margin-bottom:8px">Latest bets</h3><div class="tablewrap" style="max-height:320px;overflow-y:auto"><table><thead><tr><th>Date</th><th>Game</th><th>Pick</th><th class="n">Price</th><th>Result</th><th class="n">P&amp;L</th></tr></thead><tbody>${recent}</tbody></table></div></div>
      </div></div>`;
    wirePnl(v, B);
  }
  // How the second buy played out: hedged (bought the other side), doubled up (same side again), or never triggered.
  function hedgeHTML(B) {
    const part = (k) => B.filter((b) => b.kind === k), row = (k, label, why) => { const x = part(k); if (!x.length) return "";
      const net = x.reduce((a, b) => a + b.net, 0), stake = x.reduce((a, b) => a + b.stake, 0);
      return `<tr><td><b>${label}</b><div class="hint">${why}</div></td><td class="n">${x.length.toLocaleString()}</td><td class="n ${net >= 0 ? "pos" : "neg"}">${(net < 0 ? "−$" : "+$") + Math.abs(net / x.length).toFixed(2)}</td><td class="n ${net >= 0 ? "pos" : "neg"}">${pct(net / stake)}</td></tr>`; };
    return `<div><h3 style="margin-bottom:8px">The position, game by game</h3><div class="tablewrap"><table><thead><tr><th>What happened</th><th class="n">Games</th><th class="n">Profit per game</th><th class="n">Return</th></tr></thead><tbody>
      ${row("hedge", "Hedged", "the second buy was the other side, so you held both")}${row("double", "Doubled up", "the second buy was the same side again: not a hedge")}${row("one", "Only the first buy", "the second buy's trigger never happened")}
      </tbody></table></div><p class="hint" style="margin-top:6px">Every game counts as one position: $10 on the first buy, plus $10 on the second if it happened, both at the real ask after Kalshi's fee.</p></div>`;
  }
  function groups(B, key = S.x, k = Math.max(2, +S.bins)) {
    const c = col(key);
    const has = B.filter((b) => val(b, key) != null);
    let G;
    if (c.type === "num") {
      const vals = has.map((b) => val(b, key)).sort((a, b) => a - b);
      const cuts = [...new Set(Array.from({ length: k - 1 }, (_, i) => vals[Math.floor(vals.length * (i + 1) / k)]))];
      const edges = [-Infinity, ...cuts, Infinity];
      G = edges.slice(0, -1).map((lo, i) => {
        const hi = edges[i + 1], x = has.filter((b) => val(b, key) >= lo && val(b, key) < hi);
        const a = x.length ? Math.min(...x.map((b) => val(b, key))) : lo, z = x.length ? Math.max(...x.map((b) => val(b, key))) : hi;
        return { label: a === z ? fmtVal(c, a) : `${fmtVal(c, a)}–${fmtVal(c, z)}`, x, f: { key, min: a, max: z } };
      });
    } else {
      const keys = [...new Set(has.map((b) => String(val(b, key))))];
      G = keys.map((v) => ({ label: c.type === "bool" ? (v === "true" ? "Yes" : "No") : v, x: has.filter((b) => String(val(b, key)) === v),
                             f: { key, val: c.type === "bool" ? v === "true" : v } }))
        .sort((a, b) => b.x.length - a.x.length).slice(0, 12);
    }
    return G.filter((g) => g.x.length).map((g) => { const s = stats(g.x);
      return { label: g.label, f: g.f, n: s.n, won: s.won, price: g.x.reduce((t, b) => t + b.p, 0) / s.n, roi: s.roi, lo: s.lo, hi: s.hi, r1: s.r1, r2: s.r2 }; });
  }
  function renderLink(rows) {
    const B = bets(rows), out = $("linkout"), c = col(S.x);
    if (!B.length) { out.innerHTML = `<div class="empty">No bets match these settings.</div>`; return; }
    const G = groups(B);
    const best = [...G].filter((g) => g.n >= 30).sort((a, b) => (b.won - b.price) - (a.won - a.price))[0];
    const later = c.at > momentAt();
    out.innerHTML = `<div style="display:grid;gap:14px;margin-top:14px">
      <p class="headline">Does <b>${esc(c.label.toLowerCase())}</b> change how often <b>${esc(sideLabel())}</b> wins, compared with what Kalshi's price ${esc(momentLabel())} expected?</p>
      ${later ? `<p class="compare">This is only known <b>after</b> you'd place the bet, so it can show a link but can't be a strategy on its own.</p>` : ""}
      ${linkChart(G)}
      <div class="tablewrap"><table><thead><tr><th>${esc(c.label)}</th><th class="n">Bets</th><th class="n">Won</th><th class="n">Price implied</th><th class="n">Gap</th><th class="n">Return</th><th class="n">Likely range</th></tr></thead><tbody>
      ${G.map((g) => `<tr><td>${esc(g.label)}</td><td class="n">${g.n}</td><td class="n">${(g.won * 100).toFixed(1)}%</td><td class="n">${(g.price * 100).toFixed(1)}%</td><td class="n ${g.won - g.price >= 0 ? "pos" : "neg"}">${pct(g.won - g.price)}</td><td class="n ${g.roi >= 0 ? "pos" : "neg"}">${pct(g.roi)}</td><td class="n">${pct(g.lo, 0)} to ${pct(g.hi, 0)}</td></tr>`).join("")}
      </tbody></table></div>
      <p class="hint">${best ? `Biggest gap: <b>${esc(best.label)}</b>, where picks won ${pct(best.won - best.price)} more often than the price implied (${best.n} bets). ` : ""}A gap only matters if it survives the fee and a fresh sample. Check it in <b>Test a bet</b>, then split the dates.</p></div>`;
    wireLink(out, G);
  }
  // Strongest links: split the current bet by every condition you could know in time, and rank the groups.
  // (The error is floored at "one more win would have moved the average this much", so a group that never won can't look infinitely strong.)
  let SCAN = [];
  function renderScan(rows) {
    const B = bets(rows), out = $("view-scan");
    if (!B.length) { out.innerHTML = `<div class="empty">No bets match these settings.</div>`; return; }
    const used = new Set(S.filters.map((f) => f.key)), all = [];
    for (const c of ds().cols) {
      if (c.at > momentAt() || c.type === "date" || c.type === "text" || used.has(c.key)) continue;
      for (const g of groups(B, c.key, 4)) if (g.n >= 40) all.push(Object.assign(g, { col: c, z: g.roi / Math.max((g.hi - g.lo) / 3.92, 1 / Math.max(0.02, g.price) / g.n) }));
    }
    SCAN = all.sort((a, b) => Math.abs(b.z) - Math.abs(a.z)).slice(0, 25);
    const strong = all.filter((g) => Math.abs(g.z) > 1.96).length;
    out.innerHTML = `<div style="display:grid;gap:14px">
      <p class="headline">Which conditions change the result of betting <b>${esc(sideLabel())}</b> ${esc(momentLabel())}?</p>
      <p class="compare">This split your ${B.length.toLocaleString()} bets ${all.length} different ways and ranked them. <b>${strong}</b> look stronger than luck usually allows; with ${all.length} tries you'd expect about <b>${Math.round(all.length * 0.05)}</b> to look that strong by luck alone. Trust a row more when it held in both halves, and re-test it on a random or later sample.</p>
      <div class="tablewrap"><table><thead><tr><th>Only when…</th><th class="n">Bets</th><th class="n">Won</th><th class="n">Price implied</th><th class="n">Return</th><th class="n">Likely range</th><th>Both halves</th><th></th></tr></thead><tbody>
      ${SCAN.map((g, i) => `<tr><td>${esc(g.col.label)}: <b>${esc(g.label)}</b></td><td class="n">${g.n}</td><td class="n">${(g.won * 100).toFixed(1)}%</td><td class="n">${(g.price * 100).toFixed(1)}%</td>
        <td class="n ${g.roi >= 0 ? "pos" : "neg"}">${pct(g.roi)}</td><td class="n">${pct(g.lo, 0)} to ${pct(g.hi, 0)}</td>
        <td>${g.r1 > 0 && g.r2 > 0 ? '<span class="pos">Won both</span>' : g.r1 < 0 && g.r2 < 0 ? '<span class="neg">Lost both</span>' : "Mixed"}</td>
        <td><button class="btn" data-scan="${i}">Add</button></td></tr>`).join("") || `<tr><td colspan="8" class="empty">No group has 40 or more bets. Widen the sample.</td></tr>`}
      </tbody></table></div>
      <p class="hint">“Add” puts that condition on your bet so you can see the profit curve in <b>Test a bet</b>. Only conditions you would know at the moment you bet are tried.</p></div>`;
  }
  // Sensitivity: rerun the strategy across a range of thresholds. A real edge changes smoothly; a lucky one is a spike.
  const SWEEP = { below: [10, 90, 10], above: [50, 95, 5], drop: [5, 45, 5], rise: [5, 45, 5], crash: [5, 40, 5], spike: [5, 40, 5], t: [10, 170, 20] };
  function sweepHTML(rows) {
    const key = S.moment === "t" ? "t" : "x", sw = SWEEP[S.moment]; if (!sw) return "";
    const G = [];
    for (let v = sw[0]; v <= sw[1]; v += sw[2]) { const st = stats(bets(rows, { params: Object.assign({}, S.params, { [key]: v }) })); if (st) G.push({ v, st }); }
    if (!G.length) return "";
    const W = 640, H = 200, L = 46, R = 10, T = 12, Bm = 34, m = Math.max(0.05, ...G.map((g) => Math.abs(g.st.roi))) * 1.15, bw = (W - L - R) / G.length;
    const Y = (v) => T + (H - T - Bm) * (1 - (v + m) / (2 * m)), cur = +S.params[key];
    const bars = G.map((g, i) => { const y = Math.min(Y(g.st.roi), Y(0)), h = Math.max(1, Math.abs(Y(g.st.roi) - Y(0)));
      return `<rect x="${L + i * bw + bw * .18}" y="${y}" width="${bw * .64}" height="${h}" rx="3" fill="${g.v === cur ? "var(--accent)" : g.st.roi >= 0 ? "var(--good)" : "var(--bad)"}" opacity="${g.v === cur ? 1 : .55}"><title>${g.v}: ${pct(g.st.roi)} on ${g.st.n} bets</title></rect>
        <text x="${L + i * bw + bw / 2}" y="${H - 18}" text-anchor="middle">${g.v}</text><text x="${L + i * bw + bw / 2}" y="${H - 5}" text-anchor="middle">n=${g.st.n}</text>`; }).join("");
    const grid = [-m, -m / 2, 0, m / 2, m].map((t) => `<line x1="${L}" x2="${W - R}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--line-2)"/><text x="${L - 6}" y="${Y(t) + 4}" text-anchor="end">${pct(t, 0)}</text>`).join("");
    return `<div><h3 style="margin-bottom:6px">Sensitivity: the same strategy at other thresholds</h3>
      <div class="chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Return at each threshold">${grid}${bars}</svg></div>
      <p class="hint">Highlighted bar is your setting (${esc(moment().params.find((q) => q.id === key).label.toLowerCase())}). If only one bar looks good and its neighbors don't, it is probably luck.</p></div>`;
  }
  function renderMine(rows) {
    const list = saved(), v = $("view-mine");
    const rowsHTML = list.map((o, i) => { const same = o.s.ds === S.ds, st = same ? stats(bets(rows, o.s)) : null;
      return `<tr><td class="wrap"><b>${esc(o.name)}</b><br><span class="hint">${esc(o.desc)}</span></td>
        <td class="n">${st ? st.n : "—"}</td><td class="n ${st ? (st.roi >= 0 ? "pos" : "neg") : ""}">${st ? pct(st.roi) : "—"}</td><td class="n">${st ? `${pct(st.lo, 0)} to ${pct(st.hi, 0)}` : same ? "no bets" : "other dataset"}</td>
        <td class="n">${st && st.n >= 20 ? `${pct(st.r1, 0)} / ${pct(st.r2, 0)}` : "—"}</td><td><button class="btn" data-load="${i}">Load</button> <button class="btn" data-del="${i}">Delete</button></td></tr>`; }).join("");
    v.innerHTML = `<div style="display:grid;gap:14px">
      <p class="headline">Save strategies as you go and compare them side by side on the same games.</p>
      <div class="controls"><label class="field"><span>Name for the current strategy</span><input type="text" id="savename" placeholder="e.g. Fade 15¢ spikes, NBA"></label><div><button class="btn primary" id="save">Save current strategy</button></div></div>
      ${list.length ? `<div class="tablewrap"><table><thead><tr><th>Strategy</th><th class="n">Bets</th><th class="n">Return</th><th class="n">Likely range</th><th class="n">Halves</th><th></th></tr></thead><tbody>${rowsHTML}</tbody></table></div>
        <p class="hint">Every saved strategy is rerun on the sample chosen on the left (dates${ds().leagues ? ", leagues" : ""} and sample size), with its own bet, price range and conditions. Saved in this browser only.</p>`
      : `<div class="empty">Nothing saved yet. Set up a strategy on the left, name it, and save it.</div>`}</div>`;
  }
  const describe = () => `${sides().find((x) => x.id === S.side).label} · ${typeof moment().phrase === "function" ? moment().phrase(S.params) : moment().label}${S.filters.length ? ` · ${S.filters.length} condition${S.filters.length > 1 ? "s" : ""}` : ""}${S.pmin > 1 || S.pmax < 99 ? ` · ${S.pmin}–${S.pmax}¢` : ""}`;

  function render() {
    if (ds().ensure && !ds().ensure(render)) { syncControls(); $("samplenote").textContent = "Loading price paths…";
      $(S.tab === "link" ? "linkout" : "view-" + S.tab).innerHTML = `<div class="empty">Loading price paths…</div>`; return; }
    syncControls();
    const rows = sample();
    const all = ds().rows.length;
    $("samplenote").textContent = `${rows.length.toLocaleString()} of ${all.toLocaleString()} ${ds().unit} in the sample.`;
    if (S.tab === "bet") renderBet(rows); else if (S.tab === "link") renderLink(rows); else if (S.tab === "scan") renderScan(rows); else renderMine(rows);
    toHash();
  }

  // ---------------------------------------------------------------- events
  document.addEventListener("click", (e) => {
    const t = e.target.closest("button"); if (!t) return;
    if (t.dataset.ds) { Object.assign(S, { ds: t.dataset.ds, moment: null, side: null, filters: [], from: "", to: "", x: null, preset: null, pmin: 1, pmax: 99, params: {}, exit: {} }); render(); }
    else if (t.dataset.lg) { const on = ds().on; on[t.dataset.lg] = !on[t.dataset.lg]; if (!Object.values(on).some(Boolean)) on[t.dataset.lg] = true; S.from = S.to = ""; render(); }
    else if (t.id === "allleagues") { const d = ds(), all = d.leagues.every((l) => d.on[l]); d.leagues.forEach((l) => (d.on[l] = !all)); if (all) d.on[d.leagues[0]] = true; S.from = S.to = ""; render(); }
    else if (t.dataset.scan != null) { const f = SCAN[+t.dataset.scan].f; S.filters.push(Object.assign({}, f)); S.preset = null; S.tab = "bet"; render(); }
    else if (t.dataset.rm != null) { S.filters.splice(+t.dataset.rm, 1); S.preset = null; render(); }
    else if (t.id === "addfilter") { const c = ds().cols.find((c) => c.at <= momentAt() && c.type !== "date"); S.filters.push({ key: c.key }); render(); }
    else if (t.id === "reshuffle") { S.seed++; render(); }
    else if (t.id === "scratch") { Object.assign(S, { moment: null, side: null, filters: [], from: "", to: "", take: "all", pmin: 1, pmax: 99, preset: null, tab: "bet", params: {}, exit: {}, leg2: null }); render(); }
    else if (["tab-bet", "tab-link", "tab-scan", "tab-mine"].includes(t.id)) { S.tab = t.id.slice(4); render(); }
    else if (t.id === "sweep") { $("sweepout").innerHTML = `<div class="empty">Running…</div>`; setTimeout(() => ($("sweepout").innerHTML = sweepHTML(sample())), 20); }
    else if (t.id === "copylink") { toHash(); const done = () => { t.textContent = "Link copied"; setTimeout(() => (t.textContent = "Copy link to this strategy"), 1600); };
      try { navigator.clipboard.writeText(location.href).then(done, done); } catch (err) { done(); } }
    else if (t.id === "export") { exportStrategy(); t.textContent = "Exported"; setTimeout(() => (t.textContent = "Export for live paper trading"), 1600); }
    else if (t.id === "save") { const a = saved(), name = ($("savename").value || "").trim() || `Strategy ${a.length + 1}`; a.push({ name, desc: describe(), s: snapshot() }); setSaved(a); render(); }
    else if (t.dataset.study) { const i = PRESETS.findIndex((p) => p.label === t.dataset.study); if (i >= 0) { $("preset").value = i; $("preset").dispatchEvent(new Event("change", { bubbles: true })); document.querySelector(".bench").scrollIntoView({ behavior: "smooth" }); } }
    else if (t.dataset.load != null) { restore(saved()[+t.dataset.load].s); S.tab = "bet"; render(); }
    else if (t.dataset.del != null) { const a = saved(); a.splice(+t.dataset.del, 1); setSaved(a); render(); }
  });
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.dataset.p) { S.params[t.dataset.p] = t.type === "number" ? Math.min(+t.max, Math.max(+t.min, +t.value || 0)) : t.value; S.preset = null; render(); return; }
    if (t.dataset.p2) { S.leg2.params[t.dataset.p2] = t.type === "number" ? Math.min(+t.max, Math.max(+t.min, +t.value || 0)) : t.value; S.preset = null; render(); return; }
    if (t.id === "leg2moment") { S.leg2 = t.value ? { moment: t.value, side: "trig", params: {} } : null; S.preset = null; render(); return; }
    if (t.id === "leg2side") { S.leg2.side = t.value; S.preset = null; render(); return; }
    if (t.id.startsWith("exit-")) { S.exit[t.id.slice(5)] = t.value === "" ? null : Math.max(0, +t.value); S.preset = null; render(); return; }
    if (t.dataset.i != null) {
      const f = S.filters[+t.dataset.i];
      if (t.dataset.f === "key") { S.filters[+t.dataset.i] = { key: t.value }; const c = col(t.value); if (c.type === "bool") S.filters[+t.dataset.i].val = true; if (c.type === "text") S.filters[+t.dataset.i].val = ""; if (c.type === "cat") S.filters[+t.dataset.i].val = catValues(c.key)[0]; }
      else f[t.dataset.f] = t.value;
      S.preset = null; render(); return;
    }
    const map = { from: "from", to: "to", take: "take", moment: "moment", side: "side", xcol: "x", bins: "bins" };
    if (map[t.id]) { S[map[t.id]] = t.value; if (t.id === "moment") { S.params = {}; S.filters = S.filters.filter((f) => (col(f.key) || {}).at <= momentAt()); } if (!["xcol", "bins"].includes(t.id)) S.preset = null; render(); }
    else if (t.id === "n") { S.n = Math.max(10, +t.value || 1000); render(); }
    else if (t.id === "pmin" || t.id === "pmax") { S[t.id] = Math.min(99, Math.max(1, +t.value || (t.id === "pmin" ? 1 : 99))); S.preset = null; render(); }
    else if (t.id === "preset" && t.value !== "") {
      const p = PRESETS[+t.value];
      Object.assign(S, { ds: p.ds, moment: p.moment, side: p.side, pmin: p.pmin || 1, pmax: p.pmax || 99, from: p.from || "", to: p.to || "",
                         take: "all", filters: p.filters.map((f) => Object.assign({}, f)), preset: +t.value, tab: "bet", x: null,
                         params: Object.assign({}, p.params), exit: Object.assign({}, p.exit), leg2: p.leg2 ? JSON.parse(JSON.stringify(p.leg2)) : null });
      render();
    }
  });
  $("built").textContent = MODE === "build" ? `Price paths built ${window.EDGE_SPORTS_INDEX.built}.` : `Score data built ${window.EDGE_DATA.built}.`;
  if (!fromHash()) {
    const start = Math.max(0, PRESETS.findIndex((p) => p.label === (MODE === "build" ? "Buy the favorite when it falls to 30¢" : "Bet against set-1 winner at −233 to −400")));
    const p = PRESETS[start];
    Object.assign(S, { ds: p.ds, moment: p.moment, side: p.side, filters: p.filters.map((f) => Object.assign({}, f)), preset: start,
                       params: Object.assign({}, p.params), exit: Object.assign({}, p.exit), pmin: p.pmin || 1, pmax: p.pmax || 99, from: p.from || "", to: p.to || "" });
  }
  window.addEventListener("hashchange", () => { if (fromHash()) render(); });

  // ---------------------------------------------------------------- "describe your idea" (app/idea.js)
  // Applies a parsed rule to the builder and runs it. Returns the rule as the builder reads it back.
  function applyRule(r) {
    if (MODE !== "build") return null;
    Object.assign(S, { moment: r.moment, side: r.side, params: Object.assign({}, r.params), pmin: r.pmin, pmax: r.pmax,
                       exit: Object.assign({}, r.exit), filters: r.filters.map((f) => Object.assign({}, f)),
                       from: "", to: "", take: "all", preset: null, tab: "bet", leg2: r.leg2 ? JSON.parse(JSON.stringify(r.leg2)) : null });
    if (r.leagues && r.leagues.length && ds().leagues) { const on = ds().on; ds().leagues.forEach((l) => (on[l] = r.leagues.includes(l))); }
    if (!sides().some((x) => x.id === S.side)) S.side = sides()[0].id;
    render();
    return `${sideLabel()[0].toUpperCase() + sideLabel().slice(1)}, ${momentLabel()}${exitLabel()}${leg2Label()}${S.pmin > 1 || S.pmax < 99 ? `, when the price you pay is ${S.pmin}–${S.pmax}¢` : ""}.`;
  }
  window.ARBLAB_APPLY = applyRule;
  const ideaBox = $("idea");
  if (ideaBox && window.ARBLAB_IDEA) {
    const ASK = window.ARBLAB_ASK, list = (xs, cls = "") => xs.length ? `<ul${cls ? ` class="${cls}"` : ""}>${xs.map((h) => `<li>${esc(h)}</li>`).join("")}</ul>` : "";
    const where = () => { const lgs = ds().leagues.filter((l) => ds().on[l]).map((l) => ds().meta[l].label); return lgs.length === ds().leagues.length ? "Every league." : lgs.join(", ") + "."; };
    const show = (html) => { $("ideaout").innerHTML = html + `<p class="hint">Not what you meant? Say it another way, or change the boxes below; the result updates as you go.</p>`; $("ideaout").hidden = false;
      document.querySelector(".sheet").scrollIntoView({ behavior: "smooth", block: "start" }); };
    // The built-in reader: no key needed, but it only knows set phrases.
    const builtIn = (txt, why) => { const out = window.ARBLAB_IDEA.parse(txt), said = applyRule(out.rule);
      show(`${why ? `<p class="miss">${esc(why)}</p>` : ""}<p><b>Testing:</b> ${esc(said)} <span class="hint">${esc(where())}</span></p>${list(out.heard)}${list(out.missed, "miss")}`); };
    let busy = false;
    const run = async () => {
      const txt = ideaBox.value.trim(); if (!txt) { ideaBox.focus(); return; }
      if (!(ASK && ASK.hasKey())) return builtIn(txt);
      if (busy) return; busy = true; $("ideago").disabled = true;
      $("ideaout").innerHTML = `<p class="thinking">Claude is reading your idea…</p>`; $("ideaout").hidden = false;
      try {
        const r = await ASK.read(txt, ds()); applyRule(r.rule);
        show(`${r.testable ? "" : `<p class="miss"><b>This builder can't really test that.</b> ${esc(r.instead || "")} Below is the closest thing it can test.</p>`}
          <p><b>Testing:</b> ${esc(r.summary)} <span class="hint">${esc(where())}</span></p>
          ${r.swaps.length ? `<p class="hint" style="margin:0">Swapped in, because the data is prices only:</p>${list(r.swaps)}` : ""}
          ${r.missed.length ? `<p class="hint" style="margin:0">Left out:</p>${list(r.missed, "miss")}` : ""}`);
      } catch (e) { builtIn(txt, `Claude couldn't read it (${e.message}), so the built-in reader tried instead.`); }
      finally { busy = false; $("ideago").disabled = false; }
    };
    const readerLine = () => { if (!$("readerline")) return;
      $("readerline").innerHTML = ASK && ASK.hasKey()
        ? `Ideas are read by Claude with your API key. <button class="linkbtn" id="keyoff">Stop using it</button>`
        : `The built-in reader only knows set phrases. <button class="linkbtn" id="keyon">Let Claude read any idea</button> (needs your own API key, a few cents an idea).`; };
    document.addEventListener("click", (e) => {
      const id = e.target.id;
      if (id === "keyon") { $("keybox").hidden = false; $("keyin").focus(); }
      else if (id === "keycancel") { $("keybox").hidden = true; $("keyin").value = ""; }
      else if (id === "keysave") { const v = $("keyin").value.trim(); if (!/^sk-ant-/.test(v)) { $("keyin").focus(); $("keyin").setCustomValidity("An Anthropic key starts with sk-ant-"); $("keyin").reportValidity(); return; }
        ASK.setKey(v); $("keyin").value = ""; $("keybox").hidden = true; readerLine(); }
      else if (id === "keyoff") { ASK.clearKey(); readerLine(); }
    });
    if ($("keyin")) $("keyin").addEventListener("input", () => $("keyin").setCustomValidity(""));
    readerLine();
    $("ideago").addEventListener("click", run);
    ideaBox.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); run(); } });
    document.querySelectorAll("[data-example]").forEach((b) => b.addEventListener("click", () => { ideaBox.value = b.dataset.example; run(); }));
  }
  render();
})();
