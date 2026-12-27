// ArbLab arbitrage engine: tests trading rules that use BOTH venues on the same game, Kalshi and Polymarket.
// Pure functions, no page code, so the same file runs in the browser (app/arb.html) and in Node (the tests compare
// it with the Python mirror in arblab/arb.py).
//
// A game holds, on one time grid (`step` seconds, starting an hour before the scheduled start):
//   k[s].bid / k[s].ask  Kalshi's best bid and ask on team s's own market (Kalshi lists each team as a yes/no market)
//   p                    Polymarket's price for team A (last trade / midpoint; team B's is 100 - p)
//   pb / pa              Polymarket US only: team A's real best bid and ask (from the book), so no spread is assumed
// All prices are in cents. A missing value is NaN.
//
// Rules every strategy follows (docs/LEAKAGE.md):
//   * a decision at sample i reads only samples 0..i;
//   * orders fill `delay` samples later, at that sample's prices (delay 0 is an optimistic same-snapshot upper bound);
//   * one trade per game, so results can be judged game by game.
(function (root) {
  "use strict";
  const NAN = NaN;

  // ------------------------------------------------------------------ fees (dollars for the whole order)
  const ceilTo = (x, unit) => Math.ceil(x / unit - 1e-9) * unit;
  const FEES = {
    kalshi: (p, n) => ceilTo(0.07 * n * p * (1 - p), 0.01),                     // taker, rounded up to the cent
    us: (p, n) => ceilTo(0.0695 * n * p * (1 - p), 0.01),                  // Polymarket US API taker (rounding unpublished: up to the cent)
    intl: (p, n, rate) => ceilTo((rate || 0) * n * p * (1 - p), 0.0001),   // international: the market's own rate
    none: () => 0,
  };
  // Fee per contract, in cents, for an order of n contracts at price c (cents).
  function feeCents(venue, c, n, o, rate) {
    if (isNaN(c)) return NAN;
    if (venue === "kalshi") return 100 * FEES.kalshi(c / 100, n) / n;
    return 100 * FEES[o.polyFee](c / 100, n, rate) / n;
  }

  // ------------------------------------------------------------------ data
  function decoder(alphabet) {
    const code = {}; [...alphabet].forEach((ch, i) => (code[ch] = i / 2));      // one character per half cent
    return (s) => { const a = new Float64Array(s.length); for (let i = 0; i < s.length; i++) { const v = code[s[i]]; a[i] = v === undefined ? NAN : v; } return a; };
  }
  function build(table, index, league, step) {
    const dec = decoder(index.alphabet), ix = Object.fromEntries(table.cols.map((c, i) => [c, i]));
    return table.rows.map((r) => {
      const g = (k) => r[ix[k]];
      return { league, step, start: g("start"), date: g("date"), names: [g("A"), g("B")], codes: [g("codeA"), g("codeB")],
        won: g("won"), polyRate: g("poly_fee"), slug: g("slug"), event: g("event"), t0: g("start") - index.before_min * 60,
        k: [{ bid: dec(g("kAb")), ask: dec(g("kAa")) }, { bid: dec(g("kBb")), ask: dec(g("kBa")) }], p: dec(g("p")),
        n: g("p").length, ...("pb" in ix ? { pb: dec(g("pb")), pa: dec(g("pa")) } : {}) };
    });
  }

  // ------------------------------------------------------------------ prices at one sample
  // A Kalshi book is live with a two-sided quote at most 30 cents wide; a Polymarket price is live strictly inside (0, 100).
  const kLive = (g, s, i) => g.k[s].ask[i] - g.k[s].bid[i] <= 30 && g.k[s].bid[i] > 0 && g.k[s].ask[i] < 100;
  // Polymarket clears resting orders when a game starts; the prints in the next minutes are stale or one-off trades,
  // so its price isn't used for `polyBlackout` minutes from the scheduled start.
  // With a real book (Polymarket US), it needs a two-sided quote: 0 < bid <= ask < 100.
  const hasBook = (g) => !!g.pa;
  const pLive = (g, i, o) => {
    if (hasBook(g) ? !(g.pb[i] > 0 && g.pa[i] < 100 && g.pb[i] <= g.pa[i]) : !(g.p[i] > 0 && g.p[i] < 100)) return false;
    const t = g.t0 + i * g.step;
    return !(o && t >= g.start && t < g.start + o.polyBlackout * 60); };
  const polyMid = (g, s, i) => (s === 0 ? g.p[i] : 100 - g.p[i]);

  // Ways to back team s, and what each costs to buy (cents) or pays to sell. NaN when not available.
  //   kalshi_yes: YES on team s's own market
  //   kalshi_no:  NO on the other team's market (pays if the other team doesn't win, which is team s in a two-team game)
  //   poly:       team s's outcome on Polymarket: at its real ask (Polymarket US), or the price plus an assumed
  //               half-spread (international, which has no recorded bid or ask)
  const INSTRUMENTS = ["kalshi_yes", "kalshi_no", "poly"];
  const venueOf = (inst) => (inst === "poly" ? "poly" : "kalshi");
  function buyPrice(g, inst, s, i, o) {
    if (inst === "kalshi_yes") return kLive(g, s, i) ? g.k[s].ask[i] : NAN;
    if (inst === "kalshi_no") return kLive(g, 1 - s, i) ? 100 - g.k[1 - s].bid[i] : NAN;
    if (!pLive(g, i, o)) return NAN;
    if (hasBook(g)) return s === 0 ? g.pa[i] : 100 - g.pb[i];
    return Math.min(99.5, polyMid(g, s, i) + o.halfSpread);
  }
  function sellPrice(g, inst, s, i, o) {
    if (inst === "kalshi_yes") return kLive(g, s, i) ? g.k[s].bid[i] : NAN;
    if (inst === "kalshi_no") return kLive(g, 1 - s, i) ? 100 - g.k[1 - s].ask[i] : NAN;
    if (!pLive(g, i, o)) return NAN;
    if (hasBook(g)) return s === 0 ? g.pb[i] : 100 - g.pa[i];
    return Math.max(0.5, polyMid(g, s, i) - o.halfSpread);
  }
  const allIn = (g, inst, s, i, o) => { const c = buyPrice(g, inst, s, i, o); return c + feeCents(venueOf(inst), c, o.contracts, o, g.polyRate); };
  // The cheapest way to buy team s among `insts`: [instrument, price], price NaN if none is available.
  function cheapest(g, insts, s, i, o) {
    return insts.reduce((b, inst) => { const c = buyPrice(g, inst, s, i, o); return c < b[1] || (isNaN(b[1]) && !isNaN(c)) ? [inst, c] : b; },
      [insts[0], NAN]);
  }
  // Mid used as a venue's "fair price" for team s.
  function mid(g, venue, s, i, o) {
    if (venue === "poly") return pLive(g, i, o) ? polyMid(g, s, i) : NAN;
    return kLive(g, s, i) ? (g.k[s].bid[i] + g.k[s].ask[i]) / 2 : NAN;
  }

  // Which samples a strategy may act on.
  const WINDOWS = { pre: "Before the start", live: "During the game", all: "Any time" };
  function inWindow(g, i, w) {
    const t = g.t0 + i * g.step;
    return w === "all" || (w === "pre" ? t < g.start : t >= g.start);
  }

  // ------------------------------------------------------------------ strategies
  // Each returns one trade for the game, or null:
  //   { i: sample seen, e: sample filled, legs: [{inst, side, buy, fee}], close: {...} or null, net: cents per contract, ... }
  const STRATS = {};

  // 1. Lock: buy team A on one instrument and team B on another for less than 100 cents all-in. Exactly one side
  //    pays 100 at the end, so the difference is locked in, whoever wins. (Same-venue Kalshi pairs are the classic
  //    Dutch book; Kalshi + Polymarket pairs are cross-venue arbitrage.)
  STRATS.lock = {
    label: "Lock: buy both sides for under $1",
    params: { legA: "best", legB: "best", minEdge: 1 },
    run(g, o) {
      const pick = (leg, s, i) => (leg === "best" ? INSTRUMENTS : [leg]).reduce((b, inst) => {
        const c = allIn(g, inst, s, i, o); return c < b[1] ? [inst, c] : b; }, [null, Infinity]);
      let misses = 0;
      for (let i = 0; i + o.delay < g.n; i++) {
        if (!inWindow(g, i, o.window)) continue;
        const [a, ca] = pick(o.legA, 0, i), [b, cb] = pick(o.legB, 1, i);
        if (!a || !b || !(100 - ca - cb >= o.minEdge)) continue;
        const t = fillPair(g, o, i, [{ inst: a, side: 0 }, { inst: b, side: 1 }], 100 - ca - cb);
        if (t.kind !== "missed") return Object.assign(t, { misses });
        misses++;                                       // limit orders didn't fill: keep watching
      }
      return null;
    },
  };
  // Fill both legs `delay` samples later. "market": both fill at the new prices. "limit": each leg fills only if its new
  // price is no worse than the price seen; if just one fills, it is sold back at once (legging risk).
  function fillPair(g, o, i, legs, edgeSeen) {
    const e = i + o.delay;
    const seen = legs.map((l) => buyPrice(g, l.inst, l.side, i, o));
    const now = legs.map((l) => buyPrice(g, l.inst, l.side, e, o));
    const fills = legs.map((l, k) => !isNaN(now[k]) && (o.exec === "market" || now[k] <= seen[k] + 1e-9));
    const fee = (l, c) => feeCents(venueOf(l.inst), c, o.contracts, o, g.polyRate);
    const out = { i, e, edgeSeen, legs: legs.map((l, k) => ({ ...l, seen: seen[k], buy: fills[k] ? now[k] : null })) };
    if (fills.every(Boolean)) {
      const cost = legs.reduce((s, l, k) => s + now[k] + fee(l, now[k]), 0);
      return Object.assign(out, { kind: "locked", net: 100 - cost, fees: legs.reduce((s, l, k) => s + fee(l, now[k]), 0) });
    }
    if (!fills.some(Boolean)) return Object.assign(out, { kind: "missed", net: 0, fees: 0 });
    // one leg filled: sell it back on the same sample (its bid), paying fees both ways
    const k = fills.indexOf(true), l = legs[k], back = sellPrice(g, l.inst, l.side, e, o);
    const f = fee(l, now[k]) + (isNaN(back) ? 0 : fee(l, back));
    const net = isNaN(back) ? (g.won === l.side ? 100 : 0) - now[k] - f : back - now[k] - f;
    return Object.assign(out, { kind: "legged", net, fees: f });
  }

  // 2. Gap: when one venue is cheaper than the other venue's fair price by at least `gap` cents, buy on the cheap venue.
  //    Mechanism: two order books with no shared market makers drift apart; the deeper book is the better estimate.
  STRATS.gap = {
    label: "Gap: buy the venue that's cheaper than the other",
    params: { buyOn: "kalshi", gap: 4, exit: "hold", close: 1, hold: 30 },
    run(g, o) {
      const ref = o.buyOn === "kalshi" ? "poly" : "kalshi";
      const insts = o.buyOn === "kalshi" ? ["kalshi_yes", "kalshi_no"] : ["poly"];
      for (let i = 0; i + o.delay < g.n; i++) {
        if (!inWindow(g, i, o.window)) continue;
        for (const s of [0, 1]) {
          const fair = mid(g, ref, s, i, o);
          const best = cheapest(g, insts, s, i, o);
          if (!(fair - best[1] >= o.gap)) continue;
          return openAndClose(g, o, i, { inst: best[0], side: s }, { ref, fair, gapSeen: fair - best[1] });
        }
      }
      return null;
    },
  };

  // 3. Lead-lag: when one venue moves `move` cents within `window_min` minutes and the other hasn't followed by at least
  //    `lag` cents, buy on the lagging venue in the direction of the move. Mechanism: news reaches the venues' traders
  //    at different speeds; the lagging book's stale quotes are the opportunity.
  STRATS.lag = {
    label: "Lead-lag: follow the venue that moved first",
    params: { leader: "poly", move: 6, lag: 4, minutes: 10, exit: "time", hold: 15, close: 1 },
    run(g, o) {
      const follower = o.leader === "poly" ? "kalshi" : "poly";
      const w = Math.max(1, Math.round((o.minutes * 60) / g.step));
      const insts = follower === "kalshi" ? ["kalshi_yes", "kalshi_no"] : ["poly"];
      for (let i = w; i + o.delay < g.n; i++) {
        if (!inWindow(g, i, o.window)) continue;
        const dL = mid(g, o.leader, 0, i, o) - mid(g, o.leader, 0, i - w, o);
        const dF = mid(g, follower, 0, i, o) - mid(g, follower, 0, i - w, o);
        if (!(Math.abs(dL) >= o.move) || !(Math.abs(dL - dF) >= o.lag) || Math.sign(dL - dF) !== Math.sign(dL)) continue;
        const s = dL > 0 ? 0 : 1;
        const best = cheapest(g, insts, s, i, o);
        if (isNaN(best[1])) continue;
        return openAndClose(g, o, i, { inst: best[0], side: s }, { ref: o.leader, leaderMove: dL, followerMove: dF });
      }
      return null;
    },
  };

  // Buy one leg `delay` samples after it is seen, then hold to the result or close it:
  //   exit "hold": to the result; "converge": sell when the gap to the other venue is within `close` cents;
  //   "time": sell after `hold` minutes; "converge" also gives up after `hold` minutes.
  function openAndClose(g, o, i, leg, info) {
    const e = i + o.delay, buy = buyPrice(g, leg.inst, leg.side, e, o);
    if (isNaN(buy) || buy < 1 || buy > 99) return null;
    const v = venueOf(leg.inst), fee = (c) => feeCents(v, c, o.contracts, o, g.polyRate);
    const t = { i, e, ...info, legs: [{ ...leg, seen: buyPrice(g, leg.inst, leg.side, i, o), buy }], kind: "held" };
    if (o.exit !== "hold") {
      const h = Math.max(1, Math.round((o.hold * 60) / g.step));
      for (let j = e + 1; j < g.n; j++) {
        const sell = sellPrice(g, leg.inst, leg.side, j, o);
        if (isNaN(sell)) continue;
        const refMid = mid(g, info.ref, leg.side, j, o);
        const converged = o.exit === "converge" && refMid - sell <= o.close;
        if (converged || j - e >= h) {
          return Object.assign(t, { kind: converged ? "converged" : "timed out", exitAt: j, sell,
            net: sell - buy - fee(buy) - fee(sell), fees: fee(buy) + fee(sell) });
        }
      }
    }
    const payout = g.won === leg.side ? 100 : 0;
    return Object.assign(t, { net: payout - buy - fee(buy), fees: fee(buy), held: true });
  }

  // ------------------------------------------------------------------ running a strategy on many games
  const DEFAULTS = { window: "all", delay: 1, contracts: 10, halfSpread: 1, polyFee: "us", exec: "market", polyBlackout: 10 };
  function options(strat, o) { return Object.assign({}, DEFAULTS, STRATS[strat].params, o || {}); }
  function run(games, strat, o) {
    const opt = options(strat, o), out = [];
    for (const g of games) {
      const t = STRATS[strat].run(g, opt);
      if (t) { t.game = g; out.push(t); }
    }
    return out.sort((a, b) => a.game.start - b.game.start);
  }
  // Per-contract results in cents, judged game by game (one trade per game).
  function summary(trades, contracts) {
    const done = trades, n = done.length;
    if (!n) return { n: 0 };
    const nets = done.map((t) => t.net), mean = nets.reduce((s, x) => s + x, 0) / n;
    const sd = Math.sqrt(nets.reduce((s, x) => s + (x - mean) ** 2, 0) / Math.max(1, n - 1));
    const half = Math.floor(n / 2), avg = (a) => (a.length ? a.reduce((s, x) => s + x, 0) / a.length : NAN);
    const staked = done.reduce((s, t) => s + t.legs.reduce((a, l) => a + (l.buy || 0), 0), 0);
    return { n, mean, lo: mean - (1.96 * sd) / Math.sqrt(n), hi: mean + (1.96 * sd) / Math.sqrt(n),
      won: done.filter((t) => t.net > 0).length / n, total: (mean * n * contracts) / 100, roi: (mean * n) / staked,
      fees: done.reduce((s, t) => s + t.fees, 0) / n, h1: avg(nets.slice(0, half)), h2: avg(nets.slice(half)),
      kinds: done.reduce((m, t) => ((m[t.kind] = (m[t.kind] || 0) + 1), m), {}) };
  }

  const API = { STRATS, DEFAULTS, INSTRUMENTS, WINDOWS, FEES, feeCents, build, decoder, buyPrice, sellPrice, mid, kLive, pLive, hasBook, options, run, summary };
  if (typeof module !== "undefined" && module.exports) module.exports = API; else root.ARB = API;
})(typeof window !== "undefined" ? window : globalThis);
