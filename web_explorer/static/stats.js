// Descriptive statistics for the evaluation-metric map (map.js). Plain functions, no DOM: also run by tests (node).
(function (root) {
  // quantile with linear interpolation between order statistics (= Excel QUARTILE.INC / numpy default)
  function quantile(sorted, q) {
    const pos = (sorted.length - 1) * q, i = Math.floor(pos), f = pos - i;
    return i + 1 < sorted.length ? sorted[i] + f * (sorted[i + 1] - sorted[i]) : sorted[i];
  }

  // n, mean, sample variance / sd (n − 1), coefficient of variation, five-number summary
  function describe(values) {
    const v = values.filter((x) => typeof x === "number" && Number.isFinite(x));
    const n = v.length;
    if (!n) return { n: 0 };
    const mean = v.reduce((a, b) => a + b, 0) / n;
    const variance = n > 1 ? v.reduce((a, x) => a + (x - mean) ** 2, 0) / (n - 1) : NaN;
    const sd = Math.sqrt(variance);
    const s = v.slice().sort((a, b) => a - b);
    return { n, mean, variance, sd, cv: mean !== 0 ? sd / Math.abs(mean) : NaN,
      min: s[0], q1: quantile(s, 0.25), median: quantile(s, 0.5), q3: quantile(s, 0.75), max: s[n - 1] };
  }

  // the (x, y) pairs where both values exist, with their centred sums of squares / products
  function moments(xs, ys) {
    const p = [];
    for (let i = 0; i < xs.length; i++) {
      if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) p.push([xs[i], ys[i]]);
    }
    const n = p.length;
    const mx = n ? p.reduce((a, q) => a + q[0], 0) / n : NaN, my = n ? p.reduce((a, q) => a + q[1], 0) / n : NaN;
    let sxy = 0, sxx = 0, syy = 0;
    for (const [x, y] of p) { sxy += (x - mx) * (y - my); sxx += (x - mx) ** 2; syy += (y - my) ** 2; }
    return { n, mx, my, sxy, sxx, syy };
  }

  // Pearson r over the pairs where both values exist; NaN when undefined (fewer than 3 pairs or a constant)
  function pearson(xs, ys) {
    const m = moments(xs, ys);
    if (m.n < 3) return { r: NaN, n: m.n };
    return { r: m.sxx && m.syy ? m.sxy / Math.sqrt(m.sxx * m.syy) : NaN, n: m.n };
  }

  // least-squares line y = slope * x + intercept and its R² (= r²); NaN when undefined (as pearson)
  function linreg(xs, ys) {
    const m = moments(xs, ys);
    if (m.n < 3 || !m.sxx) return { slope: NaN, intercept: NaN, r2: NaN, n: m.n };
    const slope = m.sxy / m.sxx;
    return { slope, intercept: m.my - slope * m.mx, r2: m.syy ? (m.sxy * m.sxy) / (m.sxx * m.syy) : NaN, n: m.n };
  }

  // Weighted least squares: each point pulls on the line in proportion to its weight (>= 0). r2 is the weighted R²;
  // n counts the points with a positive weight. Points with a missing value or weight are skipped.
  function wlinreg(xs, ys, ws) {
    const idx = [];
    for (let i = 0; i < xs.length; i++)
      if (Number.isFinite(xs[i]) && Number.isFinite(ys[i]) && Number.isFinite(ws[i]) && ws[i] > 0) idx.push(i);
    const W = idx.reduce((s, i) => s + ws[i], 0);
    const none = { slope: NaN, intercept: NaN, r2: NaN, n: idx.length };
    if (idx.length < 3 || !(W > 0)) return none;
    const mx = idx.reduce((s, i) => s + ws[i] * xs[i], 0) / W, my = idx.reduce((s, i) => s + ws[i] * ys[i], 0) / W;
    let sxx = 0, sxy = 0, syy = 0;
    for (const i of idx) {
      const dx = xs[i] - mx, dy = ys[i] - my;
      sxx += ws[i] * dx * dx;
      sxy += ws[i] * dx * dy;
      syy += ws[i] * dy * dy;
    }
    if (!sxx) return none;
    const slope = sxy / sxx;
    return { slope, intercept: my - slope * mx, r2: syy ? (sxy * sxy) / (sxx * syy) : NaN, n: idx.length };
  }

  // Pareto front: true for each (x, y) no other point beats in both (>= in both and > in one).
  // xMax / yMax: larger is better on that axis. Points with a missing value are never on the front.
  function pareto(xs, ys, xMax, yMax) {
    const on = xs.map(() => false), idx = [];
    for (let i = 0; i < xs.length; i++) if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) idx.push(i);
    const a = (i) => (xMax ? xs[i] : -xs[i]), b = (i) => (yMax ? ys[i] : -ys[i]); // both "larger is better"
    idx.sort((i, j) => a(j) - a(i) || b(j) - b(i));
    let best = -Infinity; // best b among points with a strictly larger a
    for (let k = 0; k < idx.length;) {
      let e = k;
      while (e < idx.length && a(idx[e]) === a(idx[k])) e++;
      const top = b(idx[k]); // same a: only the largest b can survive (ties all do)
      if (top > best) for (let t = k; t < e && b(idx[t]) === top; t++) on[idx[t]] = true;
      best = Math.max(best, top);
      k = e;
    }
    return on;
  }

  // Saturating curve y = a + c·exp(−(x − x0)/τ), x0 = smallest x: a is the plateau, c the gap to it at x0.
  // For a fixed τ the model is linear in (a, c), so τ is searched (log grid, then golden section) and (a, c) solved exactly.
  // xp = x0 + τ·ln(1/(1 − level)): where the curve has covered `level` (e.g. 0.95) of its rise from x0 to the plateau.
  // sat = false when the best τ sits at the top of the search range (the data never levels off: xp means nothing).
  function satfit(xs, ys, level) {
    const p = [];
    for (let i = 0; i < xs.length; i++) if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) p.push([xs[i], ys[i]]);
    const n = p.length, none = { n, a: NaN, c: NaN, tau: NaN, x0: NaN, xp: NaN, r2: NaN, sat: false };
    if (n < 4) return none;
    const x0 = Math.min(...p.map((q) => q[0])), span = Math.max(...p.map((q) => q[0])) - x0;
    if (!(span > 0)) return none;
    const solve = (tau) => { // least squares for (a, c) at this τ
      let sz = 0, sy = 0, szz = 0, szy = 0;
      for (const [x, y] of p) { const z = Math.exp(-(x - x0) / tau); sz += z; sy += y; szz += z * z; szy += z * y; }
      const d = n * szz - sz * sz;
      if (!(Math.abs(d) > 1e-12)) return { sse: Infinity };
      const c = (n * szy - sz * sy) / d, a = (sy - c * sz) / n;
      let sse = 0;
      for (const [x, y] of p) sse += (y - a - c * Math.exp(-(x - x0) / tau)) ** 2;
      return { a, c, sse };
    };
    const lo = Math.log(span / 100), hi = Math.log(span * 10), G = 80;
    let bi = 0, best = Infinity;
    for (let i = 0; i <= G; i++) { const s = solve(Math.exp(lo + (hi - lo) * i / G)).sse; if (s < best) { best = s; bi = i; } }
    let u = lo + (hi - lo) * Math.max(0, bi - 1) / G, v = lo + (hi - lo) * Math.min(G, bi + 1) / G; // golden section on log τ
    const g = (Math.sqrt(5) - 1) / 2;
    for (let k = 0; k < 40; k++) {
      const m1 = v - g * (v - u), m2 = u + g * (v - u);
      if (solve(Math.exp(m1)).sse < solve(Math.exp(m2)).sse) v = m2; else u = m1;
    }
    const tau = Math.exp((u + v) / 2), f = solve(tau);
    const my = p.reduce((s, q) => s + q[1], 0) / n, sst = p.reduce((s, q) => s + (q[1] - my) ** 2, 0);
    return { n, a: f.a, c: f.c, tau, x0, xp: x0 + tau * Math.log(1 / (1 - level)), r2: sst ? 1 - f.sse / sst : NaN,
      sat: bi < G && Number.isFinite(f.sse) };
  }

  // Bootstrap percentile interval (2.5 % – 97.5 %) of satfit's xp: refit on B resamples of the pairs (seeded, so the
  // same data always gives the same interval). ok = resamples that levelled off; the interval uses only those.
  function satboot(xs, ys, level, B, seed) {
    const idx = [];
    for (let i = 0; i < xs.length; i++) if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) idx.push(i);
    let s = seed >>> 0 || 1;
    const rnd = () => { s = (s + 0x6d2b79f5) >>> 0; let t = s; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; // mulberry32
    const got = [];
    for (let b = 0; b < B; b++) {
      const bx = [], by = [];
      for (let k = 0; k < idx.length; k++) { const i = idx[Math.floor(rnd() * idx.length)]; bx.push(xs[i]); by.push(ys[i]); }
      const f = satfit(bx, by, level);
      if (f.sat) got.push(f.xp);
    }
    got.sort((a, b) => a - b);
    return { B, ok: got.length, lo: got.length ? quantile(got, 0.025) : NaN, hi: got.length ? quantile(got, 0.975) : NaN };
  }

  // wording for |r| (common rule of thumb)
  function strength(r) {
    if (!Number.isFinite(r)) return "計算できません";
    const a = Math.abs(r), sign = r > 0 ? "正" : "負";
    if (a >= 0.7) return "強い" + sign + "の相関";
    if (a >= 0.4) return sign + "の相関";
    if (a >= 0.2) return "弱い" + sign + "の相関";
    return "ほぼ相関なし";
  }

  const api = { quantile, describe, pearson, linreg, wlinreg, pareto, satfit, satboot, strength };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.GHDEStats = api;
})(this);
