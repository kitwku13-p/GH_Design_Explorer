// Evaluation-metric map: scatter of models by two metrics. Click a point to select it (the shared detail pane on the right, dpane.js),
// whose [Rhino に適用] applies it as on the contact sheet. The selected model travels to the other pages (?m=).
(function () {
  const main = document.querySelector("main.map");
  if (!main) return;
  const project = main.dataset.project;
  const api = (a) => "/api/p/" + encodeURIComponent(project) + "/" + a;
  const $ = (id) => document.getElementById(id);
  const svg = $("plot"), tip = $("tip");
  const xsel = $("xsel"), ysel = $("ysel"), vsel = $("vsel"), csel = $("csel"), cweight = $("cweight"), cwdir = $("cwdir");
  const pchk = $("pareto"), xdir = $("xdir"), ydir = $("ydir"), schk = $("sat"), slvl = $("satlvl");
  const only = $("pickonly");
  let pool = []; // the models the whole page shows: all, or only the 候補
  let satMemo = {}; // bootstrap is ~0.5 s: computed once per axes / level, not on every resize
  const NS = "http://www.w3.org/2000/svg";
  const R = 5, R_ACTIVE = 7, HIT = 24; // marker radius, hover/selected radius, nearest-point hit distance (px)

  let data = null, scaled = [], hover = null, selected = null;
  let dirs = {}; // metric name -> "max" | "min" (which way is better, for the Pareto front)
  const brushes = {}; // parallel coordinates: metric name -> [lo, hi]; a model outside any of them is filtered out
  const kept = (p) => Object.entries(brushes).every(([k, [lo, hi]]) => typeof p.metrics[k] === "number" && p.metrics[k] >= lo && p.metrics[k] <= hi);
  let pcpPaths = new Map();
  // metrics used by the parallel coordinates, the statistics and the correlations: their order, and those left out
  let order = [], off = new Set();
  const shown = () => order.filter((k) => !off.has(k));

  function say(msg, isErr) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.toggle("err", !!isErr);
    t.classList.add("show");
    clearTimeout(say.t);
    say.t = setTimeout(() => t.classList.remove("show"), isErr ? 8000 : 3500);
  }
  const big = new Intl.NumberFormat("ja-JP", { notation: "compact", maximumSignificantDigits: 4 });  // 27.9億
  const fmt = (v) => {
    if (v === undefined || v === null || Number.isNaN(v)) return "–";
    const a = Math.abs(v);
    if (a >= 1e6) return big.format(v);
    if (a !== 0 && a < 1e-3) return v.toExponential(3);
    return new Intl.NumberFormat("ja-JP", { maximumSignificantDigits: 6 }).format(v);
  };
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const el = (name, attrs, parent) => {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };

  // "nice" axis ticks
  function ticks(lo, hi, n) {
    if (lo === hi) { const d = Math.abs(lo) || 1; lo -= d * 0.5; hi += d * 0.5; }
    const raw = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
    const start = Math.floor(lo / step) * step, end = Math.ceil(hi / step) * step;
    const out = [];
    for (let v = start; v <= end + step * 1e-9; v += step) out.push(+v.toPrecision(12));
    return { lo: start, hi: end, values: out };
  }

  // ------------------------------------------------------------------ load
  async function load() {
    // embedded in the read-only export; else loaded once for the map and the detail pane (dpane.js)
    data = window.GHDE_POINTS || await (window.ghdePane ? window.ghdePane.data() : fetch(api("points")).then((r) => r.json()));
    pool = data.points;
    const asked = data.points.find((p) => p.id === new URLSearchParams(location.search).get("m"));
    if (asked) carry(asked.id); // kept for the way back even when there is no plot to select it in
    const names = data.metrics.map((m) => m.name);
    const label = (m) => m.name + (m.label ? "（" + m.label + "）" : "");
    for (const s of [xsel, ysel]) s.innerHTML = data.metrics.map((m) => "<option>" + esc(m.name) + "</option>").join("");
    xsel.querySelectorAll("option").forEach((o, i) => (o.title = label(data.metrics[i])));
    csel.innerHTML = '<option value="">なし</option>' + data.metrics.map((m) => "<option>" + esc(m.name) + "</option>").join("");
    vsel.innerHTML = data.views.map((v) => '<option value="' + esc(v.key) + '">' + esc(v.label) + "</option>").join("");
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem("ghde.map." + project) || "{}"); } catch (e) { /* ignore */ }
    xsel.value = names.includes(saved.x) ? saved.x : names[0] || "";
    ysel.value = names.includes(saved.y) ? saved.y : names[1] || names[0] || "";
    if (saved.v && data.views.some((v) => v.key === saved.v)) vsel.value = saved.v;
    csel.value = names.includes(saved.c) ? saved.c : "";
    cweight.checked = !!saved.cw;
    cwdir.value = saved.cwd === "min" ? "min" : "max";
    pchk.checked = !!saved.p;
    schk.checked = !!saved.s;
    only.checked = !!saved.po;
    slvl.value = ["0.9", "0.95", "0.99"].includes(saved.sl) ? saved.sl : "0.95";
    dirs = saved.dirs && typeof saved.dirs === "object" ? saved.dirs : {};
    order = (Array.isArray(saved.order) ? saved.order.filter((k) => names.includes(k)) : []);
    order = order.concat(names.filter((k) => !order.includes(k))); // metrics added since come last
    off = new Set(Array.isArray(saved.off) ? saved.off.filter((k) => names.includes(k)) : []);
    renderPick();

    const missing = data.points.filter((p) => !(xsel.value in p.metrics) || !(ysel.value in p.metrics)).length;
    const canCompute = !window.GHDE_STATIC && data.configured.length > 0 && project !== "_";
    $("compute").hidden = !canCompute;
    statsTable(shown());
    if (names.length < 2) {
      $("empty").hidden = false;
      $("empty").innerHTML = names.length === 0
        ? "<p>このプロジェクトには評価指標の値がありません。</p>" +
          (canCompute ? "<p>［評価指標を計算］で、パネルで設定した指標（" + esc(data.configured.join(", ")) + "）を各モデルについて計算できます（1モデル数秒）。</p>"
                      : "<p>Rhino のパネル［評価指標］タブで指標を2つ以上選んで保存してから、生成または［評価指標を計算］を行ってください。</p>")
        : "<p>散布図には評価指標が2つ以上必要です（現在: " + esc(names.join(", ")) + "）。パネルの［評価指標］タブで追加して［評価指標を計算］してください。</p>";
      $("mapgrid").hidden = true;
      $("tableview").hidden = true;
      return;
    }
    $("empty").hidden = true;
    $("mapgrid").hidden = false;
    $("tableview").hidden = false;
    draw();
    const first = asked || pool[0] || data.points[0]; // e.g. opened from the contact sheet with a model selected
    if (first) select(first);
    if (missing) say(missing + " 個のモデルには選んだ指標の値がないため表示していません", false);
  }

  function remember() {
    try { localStorage.setItem("ghde.map." + project, JSON.stringify({ x: xsel.value, y: ysel.value, c: csel.value, cw: cweight.checked, cwd: cwdir.value, v: vsel.value, p: pchk.checked, s: schk.checked, sl: slvl.value, po: only.checked, dirs, order, off: [...off] })); } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ draw
  function draw() {
    const xk = xsel.value, yk = ysel.value;
    let picks = new Set(); // the contact sheet's 候補 (sheet.js)
    try { picks = new Set(JSON.parse(localStorage.getItem("ghde.pick." + project) || "[]")); } catch (e) { /* ignore */ }
    pool = only.checked ? data.points.filter((p) => picks.has(p.id)) : data.points;
    const pts = pool.filter((p) => typeof p.metrics[xk] === "number" && typeof p.metrics[yk] === "number");
    const box = svg.parentElement.getBoundingClientRect();
    const W = Math.max(320, box.width), H = Math.round(Math.min(620, Math.max(300, W * 0.62)));
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("width", W);
    svg.setAttribute("height", H);
    while (svg.childNodes.length > 1) svg.removeChild(svg.lastChild); // keep <title>
    const m = { l: 76, r: 18, t: 14, b: 50 };
    const xs = pts.map((p) => p.metrics[xk]), ys = pts.map((p) => p.metrics[yk]);
    const span = (vs) => (vs.length ? [Math.min(...vs), Math.max(...vs)] : [0, 1]); // no 候補 yet: empty axes
    const tx = ticks(...span(xs), Math.max(3, Math.floor((W - m.l - m.r) / 110)));
    const ty = ticks(...span(ys), Math.max(3, Math.floor((H - m.t - m.b) / 60)));
    const sx = (v) => m.l + (v - tx.lo) / (tx.hi - tx.lo) * (W - m.l - m.r);
    const sy = (v) => H - m.b - (v - ty.lo) / (ty.hi - ty.lo) * (H - m.t - m.b);

    const grid = el("g", { class: "grid" }, svg);
    tx.values.forEach((v) => {
      el("line", { x1: sx(v), x2: sx(v), y1: m.t, y2: H - m.b }, grid);
      el("text", { x: sx(v), y: H - m.b + 18, "text-anchor": "middle", class: "tick" }, grid).textContent = fmt(v);
    });
    ty.values.forEach((v) => {
      el("line", { x1: m.l, x2: W - m.r, y1: sy(v), y2: sy(v) }, grid);
      el("text", { x: m.l - 8, y: sy(v) + 4, "text-anchor": "end", class: "tick" }, grid).textContent = fmt(v);
    });
    el("text", { x: (m.l + W - m.r) / 2, y: H - 8, "text-anchor": "middle", class: "axislabel" }, svg).textContent = xk;
    el("text", { x: 14, y: (m.t + H - m.b) / 2, "text-anchor": "middle", class: "axislabel",
      transform: "rotate(-90 14 " + (m.t + H - m.b) / 2 + ")" }, svg).textContent = yk;

    // least-squares line over the plotted x range (behind the points, clipped to the plot area)
    const fit = xk === yk ? null : S.linreg(xs, ys);
    if (fit && Number.isFinite(fit.slope)) {
      const clip = el("clipPath", { id: "plotarea" }, svg);
      el("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b }, clip);
      const x0 = Math.min(...xs), x1 = Math.max(...xs);
      el("line", { x1: sx(x0), y1: sy(fit.slope * x0 + fit.intercept), x2: sx(x1), y2: sy(fit.slope * x1 + fit.intercept),
        class: "regline", "clip-path": "url(#plotarea)" }, svg);
      el("text", { x: m.l + 10, y: m.t + 18, class: "regeq" }, svg).textContent = equation(fit) + "　R² = " + r2txt(fit.r2);
    }

    // Pareto front: the models no other model beats on both axes (in the chosen better directions)
    $("paretodirs").hidden = !pchk.checked;
    xdir.value = dirs[xk] === "min" ? "min" : "max";
    ydir.value = dirs[yk] === "min" ? "min" : "max";
    const front = pchk.checked && xk !== yk ? S.pareto(xs, ys, xdir.value === "max", ydir.value === "max") : pts.map(() => false);
    svg.classList.toggle("paretoon", pchk.checked && xk !== yk);
    if (pchk.checked && xk !== yk) {
      const fp = pts.filter((p, i) => front[i]).sort((a, b) => a.metrics[xk] - b.metrics[xk] || a.metrics[yk] - b.metrics[yk]);
      el("polyline", { points: fp.map((p) => sx(p.metrics[xk]) + "," + sy(p.metrics[yk])).join(" "), class: "paretoline" }, svg);
    }

    if (only.checked && !pts.length)
      el("text", { x: (m.l + W - m.r) / 2, y: (m.t + H - m.b) / 2, "text-anchor": "middle", class: "axislabel" }, svg).textContent =
        "表示できる候補がありません（右の詳細欄の［候補］で印を付けます）";
    // a third metric as the point colour, with its scale in the top right corner
    const ck = csel.value, cs = ck ? colorScale(pts.map((p) => p.metrics[ck])) : null;
    if (cs) legend(cs, ck, W - m.r - 190, m.t + 6);
    // ... and as the weight of a second regression line: weight = the colour value scaled to 0..1 (the chosen way round)
    $("cwbox").hidden = !cs;
    const wfit = cs && cweight.checked && xk !== yk ? S.wlinreg(xs, ys, pts.map((p) => {
      const v = p.metrics[ck];
      if (typeof v !== "number") return 0;
      const t = cs.hi > cs.lo ? (v - cs.lo) / (cs.hi - cs.lo) : 1;
      return cwdir.value === "min" ? 1 - t : t;
    })) : null;
    if (wfit && Number.isFinite(wfit.slope)) {
      const x0 = Math.min(...xs), x1 = Math.max(...xs);
      el("line", { x1: sx(x0), y1: sy(wfit.slope * x0 + wfit.intercept), x2: sx(x1), y2: sy(wfit.slope * x1 + wfit.intercept),
        class: "wregline", "clip-path": "url(#plotarea)" }, svg);
      el("text", { x: m.l + 10, y: m.t + 36, class: "regeq wregeq" }, svg).textContent =
        "重みづけ（" + ck + "）: " + equation(wfit) + "　R² = " + r2txt(wfit.r2);
    }
    // saturating curve: where y stops rising (or falling) with x, and the bootstrap interval of that x
    $("satbox").hidden = !schk.checked;
    let sat = null;
    if (schk.checked && xk !== yk) {
      const key = xk + "\n" + yk + "\n" + slvl.value + "\n" + pts.length + (only.checked ? "\n" + pts.map((p) => p.id) : "");
      sat = satMemo[key] || (satMemo[key] = { f: S.satfit(xs, ys, +slvl.value), ci: S.satboot(xs, ys, +slvl.value, 500, 1) });
      const { f, ci } = sat, pct = Math.round(+slvl.value * 100) + "%";
      if (Number.isFinite(f.a)) {
        const x0 = Math.min(...xs), x1 = Math.max(...xs), yAt = (x) => f.a + f.c * Math.exp(-(x - f.x0) / f.tau);
        if (!svg.querySelector("#plotarea")) {
          const clip = el("clipPath", { id: "plotarea" }, svg);
          el("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b }, clip);
        }
        if (f.sat && Number.isFinite(ci.lo))
          el("rect", { x: sx(ci.lo), y: m.t, width: Math.max(1, sx(ci.hi) - sx(ci.lo)), height: H - m.t - m.b, class: "satband", "clip-path": "url(#plotarea)" }, svg);
        if (f.sat) el("line", { x1: sx(f.xp), x2: sx(f.xp), y1: m.t, y2: H - m.b, class: "satmark", "clip-path": "url(#plotarea)" }, svg);
        el("polyline", { points: Array.from({ length: 61 }, (_, i) => { const x = x0 + (x1 - x0) * i / 60; return sx(x) + "," + sy(yAt(x)); }).join(" "),
          class: "satline", "clip-path": "url(#plotarea)" }, svg);
        sat.txt = f.sat
          ? "飽和曲線: 上限 " + coef(f.a) + "、" + pct + " 到達 x = " + fmt(f.xp) +
            (Number.isFinite(ci.lo) ? "（95%CI " + fmt(ci.lo) + "〜" + fmt(ci.hi) + "）" : "") + "　R² = " + r2txt(f.r2) +
            (f.xp > x1 ? "　※観測範囲の外（外挿）" : "") + (ci.ok < ci.B ? "　※頭打ちしない再標本 " + (ci.B - ci.ok) + "/" + ci.B : "")
          : "飽和曲線: この範囲では頭打ちしていません";
        el("text", { x: m.l + 10, y: m.t + (wfit ? 54 : 36), class: "regeq sateq" }, svg).textContent = sat.txt;
      }
    }
    const dots = el("g", { class: "dots" }, svg);
    scaled = pts.map((p, i) => ({ p, x: sx(p.metrics[xk]), y: sy(p.metrics[yk]), front: front[i],
      c: el("circle", { cx: sx(p.metrics[xk]), cy: sy(p.metrics[yk]), r: R, class: "dot" + (front[i] ? " front" : "") + (picks.has(p.id) ? " picked" : "") + (kept(p) ? "" : " out") +
        (cs && typeof p.metrics[ck] !== "number" ? " nocolor" : ""),
        style: cs && typeof p.metrics[ck] === "number" ? "fill:" + cs.color(p.metrics[ck]) : null }, dots), picked: picks.has(p.id) }));
    svg.classList.toggle("brushed", Object.keys(brushes).length > 0);
    refreshMarks();
    const nf = front.filter(Boolean).length;
    $("plotted").textContent = pts.length + " / " + data.points.length + " モデル" + (svg.classList.contains("paretoon") ? "（パレート解 " + nf + "）" : "");
    table(pts, xk, yk, front);
    const c = S.pearson(pts.map((p) => p.metrics[xk]), pts.map((p) => p.metrics[yk]));
    $("xycorr").textContent = xk === yk ? "" : "相関係数 r = " + (Number.isFinite(c.r) ? c.r.toFixed(2) : "–") + "（" + S.strength(c.r) + "）" +
      (fit && Number.isFinite(fit.slope) ? "　回帰直線 " + equation(fit) + "（R² = " + r2txt(fit.r2) + "）" : "") +
      (wfit && Number.isFinite(wfit.slope) ? "　重みづけ " + equation(wfit) + "（R² = " + r2txt(wfit.r2) + "）" : "") +
      (sat && sat.txt ? "　" + sat.txt : "");
    statsTable(shown());
    corrMatrix();
    pcp(picks);
  }

  // ------------------------------------------------------------------ which metrics, in which order
  function renderPick() {
    $("mpick").hidden = order.length < 2;
    $("mpicklist").innerHTML = order.map((k, i) =>
      '<li class="' + (off.has(k) ? "off" : "") + '" data-k="' + esc(k) + '" title="ドラッグで順番を変えます"><label><input type="checkbox" data-k="' + esc(k) + '"' + (off.has(k) ? "" : " checked") + "> " + esc(k) + "</label>" +
      '<button type="button" class="btn sm" data-i="' + i + '" data-d="-1" aria-label="' + esc(k) + ' を前へ"' + (i ? "" : " disabled") + ">←</button>" +
      '<button type="button" class="btn sm" data-i="' + i + '" data-d="1" aria-label="' + esc(k) + ' を後ろへ"' + (i < order.length - 1 ? "" : " disabled") + ">→</button></li>").join("");
  }
  function pickChanged(focus) {
    for (const k of Object.keys(brushes)) if (off.has(k)) delete brushes[k]; // a hidden axis filters nothing
    remember();
    renderPick();
    if (focus) $("mpicklist").querySelector(focus)?.focus(); // keyboard users keep their place
    draw();
  }
  $("mpicklist").addEventListener("change", (e) => {
    const k = e.target.dataset.k;
    if (k === undefined) return;
    if (e.target.checked) off.delete(k); else off.add(k);
    pickChanged('input[data-k="' + CSS.escape(k) + '"]');
  });
  $("mpicklist").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-d]");
    if (!b) return;
    const i = +b.dataset.i, j = i + +b.dataset.d;
    if (j < 0 || j >= order.length) return;
    [order[i], order[j]] = [order[j], order[i]];
    pickChanged('button[data-i="' + j + '"][data-d="' + b.dataset.d + '"]:not([disabled])');
  });
  $("mpickreset").addEventListener("click", () => {
    order = data.metrics.map((m) => m.name);
    off = new Set();
    pickChanged();
  });

  // drag a chip to reorder: the chips move as it passes over them, the plots follow on release.
  // Pointer events, so mouse, pen and touch alike; the arrows stay for the keyboard.
  const plist = $("mpicklist");
  let dragLi = null, start = null, moved = false, eatClick = false;
  plist.addEventListener("pointerdown", (e) => {
    const li = e.target.closest("li");
    if (!li || e.button !== 0 || e.target.closest("button")) return;
    dragLi = li;
    start = [e.clientX, e.clientY];
    moved = false;
  });
  plist.addEventListener("pointermove", (e) => {
    if (dragLi && !moved && !e.buttons) dragLi = null; // pressed, then released outside the list
    if (!dragLi) return;
    if (!moved && Math.hypot(e.clientX - start[0], e.clientY - start[1]) < 5) return; // a click is not a drag
    if (!moved) {
      moved = true;
      dragLi.classList.add("dragging");
      dragLi.setPointerCapture(e.pointerId); // only now: captured from the press, a plain click would miss the checkbox
    }
    const over = document.elementsFromPoint(e.clientX, e.clientY).find((el) => el.parentNode === plist && el !== dragLi);
    if (!over) return;
    const r = over.getBoundingClientRect();
    plist.insertBefore(dragLi, e.clientX > r.left + r.width / 2 ? over.nextSibling : over); // the half it is on
  });
  const drop = () => {
    if (!dragLi) return;
    const li = dragLi;
    dragLi = null;
    if (!moved) return;
    li.classList.remove("dragging");
    eatClick = true; // the click that ends a drag on the label would toggle the checkbox
    setTimeout(() => (eatClick = false), 0);
    order = [...plist.children].map((x) => x.dataset.k);
    pickChanged();
  };
  plist.addEventListener("pointerup", drop);
  plist.addEventListener("pointercancel", drop);
  plist.addEventListener("click", (e) => { if (eatClick) { e.preventDefault(); e.stopPropagation(); } }, true);

  // ------------------------------------------------------------------ colour by a metric
  // blue → teal → green → amber → red: mid-luminance stops that stay visible on the light and the dark theme
  const STOPS = [[58, 111, 216], [69, 176, 196], [143, 209, 106], [242, 193, 78], [228, 87, 46]];
  function colorScale(values) {
    const vs = values.filter((v) => typeof v === "number");
    if (!vs.length) return null;
    const lo = Math.min(...vs), hi = Math.max(...vs);
    const color = (v) => {
      const t = hi > lo ? (v - lo) / (hi - lo) * (STOPS.length - 1) : (STOPS.length - 1) / 2;
      const i = Math.min(STOPS.length - 2, Math.floor(t)), f = t - i;
      return "rgb(" + STOPS[i].map((c, j) => Math.round(c + (STOPS[i + 1][j] - c) * f)).join(",") + ")";
    };
    return { lo, hi, color };
  }
  function legend(cs, name, x, y) {
    const g = el("g", { class: "clegend" }, svg);
    const grad = el("linearGradient", { id: "cgrad" }, el("defs", {}, g));
    STOPS.forEach((c, i) => el("stop", { offset: i / (STOPS.length - 1), "stop-color": "rgb(" + c.join(",") + ")" }, grad));
    el("text", { x, y: y + 10, class: "clabel" }, g).textContent = name;
    el("rect", { x, y: y + 16, width: 180, height: 10, rx: 3, fill: "url(#cgrad)" }, g);
    el("text", { x, y: y + 40, class: "tick" }, g).textContent = fmt(cs.lo);
    el("text", { x: x + 180, y: y + 40, "text-anchor": "end", class: "tick" }, g).textContent = fmt(cs.hi);
  }

  // ------------------------------------------------------------------ parallel coordinates (3+ metrics)
  const pcpSvg = $("pcp");
  let drag = null;
  function pcp(picks) {
    const names = shown();
    $("pcpbox").hidden = names.length < 3;
    if (names.length < 3) return;
    const pts = pool.filter((p) => names.every((k) => typeof p.metrics[k] === "number"));
    const box = pcpSvg.parentElement.getBoundingClientRect();
    const W = Math.max(480, box.width - 16), H = 310, m = { l: 40, r: 40, t: 38, b: 34 };
    pcpSvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    pcpSvg.setAttribute("width", W);
    pcpSvg.setAttribute("height", H);
    while (pcpSvg.childNodes.length > 1) pcpSvg.removeChild(pcpSvg.lastChild);
    const ax = names.map((k, i) => {
      const vs = pts.map((p) => p.metrics[k]);
      let lo = vs.length ? Math.min(...vs) : 0, hi = vs.length ? Math.max(...vs) : 0;
      if (lo === hi) { lo -= 1; hi += 1; }
      return { k, x: m.l + (W - m.l - m.r) * i / (names.length - 1), lo, hi };
    });
    const y = (a, v) => H - m.b - (v - a.lo) / (a.hi - a.lo) * (H - m.t - m.b);
    const inv = (a, py) => a.lo + (H - m.b - py) / (H - m.t - m.b) * (a.hi - a.lo);
    const lines = el("g", { class: "lines" }, pcpSvg);
    pcpPaths = new Map();
    let n = 0;
    for (const p of pts) {
      const ok = kept(p);
      if (ok) n++;
      const path = el("path", { d: ax.map((a, i) => (i ? "L" : "M") + a.x.toFixed(1) + " " + y(a, p.metrics[a.k]).toFixed(1)).join(" "),
        class: "pl" + (ok ? "" : " out") + (picks.has(p.id) ? " picked" : "") + (p.id === selected ? " sel" : "") }, lines);
      el("title", {}, path).textContent = p.id;
      path.addEventListener("click", () => select(p));
      pcpPaths.set(p.id, path);
    }
    lines.querySelectorAll(".picked").forEach((e) => lines.appendChild(e)); // candidates and the selection on top
    lines.querySelectorAll(".sel").forEach((e) => lines.appendChild(e));
    for (const a of ax) {
      const g = el("g", { class: "axis" }, pcpSvg);
      el("line", { x1: a.x, x2: a.x, y1: m.t, y2: H - m.b }, g);
      el("text", { x: a.x, y: m.t - 20, "text-anchor": "middle", class: "axislabel" }, g).textContent = a.k;
      el("text", { x: a.x, y: m.t - 5, "text-anchor": "middle", class: "tick" }, g).textContent = fmt(a.hi);
      el("text", { x: a.x, y: H - m.b + 14, "text-anchor": "middle", class: "tick" }, g).textContent = fmt(a.lo);
      const b = brushes[a.k];
      if (b) el("rect", { x: a.x - 8, width: 16, y: y(a, b[1]), height: Math.max(2, y(a, b[0]) - y(a, b[1])), class: "brush" }, g);
      const hit = el("rect", { x: a.x - 14, width: 28, y: m.t, height: H - m.t - m.b, class: "hit" }, g);
      hit.addEventListener("pointerdown", (ev) => {
        const py = local(ev).y;
        drag = { k: a.k, y0: py, y1: py };
        hit.setPointerCapture(ev.pointerId);
      });
      hit.addEventListener("pointermove", (ev) => {
        if (!drag || drag.k !== a.k) return;
        drag.y1 = local(ev).y;
        const r = g.querySelector(".brush") || el("rect", { x: a.x - 8, width: 16, class: "brush" }, g);
        r.setAttribute("y", Math.min(drag.y0, drag.y1));
        r.setAttribute("height", Math.max(2, Math.abs(drag.y1 - drag.y0)));
      });
      hit.addEventListener("pointerup", () => {
        if (!drag || drag.k !== a.k) return;
        const d = drag;
        drag = null;
        if (Math.abs(d.y1 - d.y0) < 4) delete brushes[a.k]; // a click clears this axis
        else brushes[a.k] = [inv(a, Math.max(d.y0, d.y1)), inv(a, Math.min(d.y0, d.y1))];
        draw();
      });
    }
    const any = Object.keys(brushes).length > 0;
    pcpSvg.classList.toggle("brushed", any);
    $("pcpclear").hidden = !any;
    $("pcpcount").textContent = any ? n + " / " + pts.length + " 案が条件に合います" : pts.length + " 案";
  }
  function local(ev) {
    const pt = pcpSvg.createSVGPoint();
    pt.x = ev.clientX;
    pt.y = ev.clientY;
    return pt.matrixTransform(pcpSvg.getScreenCTM().inverse());
  }
  $("pcpclear").addEventListener("click", () => { for (const k in brushes) delete brushes[k]; draw(); });

  // ------------------------------------------------------------------ statistics (stats.js)
  const S = window.GHDEStats;
  // "y = 0.0123x + 745.2" in the map's number format (a negative term with a real minus sign)
  const r2txt = (v) => (Number.isFinite(v) ? v.toFixed(3) : "–"); // all-equal y: no R²
  // coefficients to 4 significant digits (27.9億 style when large), like the rest of the map
  const coef = (v) => (Math.abs(v) >= 1e6 ? big.format(v) : v !== 0 && Math.abs(v) < 1e-3 ? v.toExponential(3) : String(+v.toPrecision(4)));
  const equation = (f) => "y = " + coef(f.slope) + "x " + (f.intercept < 0 ? "− " + coef(-f.intercept) : "+ " + coef(f.intercept));
  const col = (k) => pool.map((p) => p.metrics[k]);
  function statsTable(names) {
    $("stats").hidden = !names.length;
    if (!names.length) return;
    const pct = (v) => (Number.isFinite(v) ? (v * 100).toFixed(1) + "%" : "–");
    const cols = [["n", "件数"], ["mean", "平均"], ["sd", "標準偏差"], ["variance", "分散"], ["cv", "変動係数"],
      ["min", "最小"], ["q1", "第1四分位"], ["median", "中央値"], ["q3", "第3四分位"], ["max", "最大"]];
    $("stattable").innerHTML = "<thead><tr><th>評価指標</th>" + cols.map(([, l]) => "<th>" + l + "</th>").join("") + "</tr></thead><tbody>" +
      names.map((k) => {
        const d = S.describe(col(k));
        return "<tr><th scope=\"row\">" + esc(k) + "</th>" + cols.map(([c]) => "<td>" +
          (c === "n" ? d.n : c === "cv" ? pct(d.cv) : fmt(d[c])) + "</td>").join("") + "</tr>";
      }).join("") + "</tbody>";
  }
  // pairwise Pearson r; a cell click puts that pair on the axes
  function corrMatrix() {
    const names = shown();
    const box = $("corrbox");
    box.hidden = names.length < 3; // with two metrics the r under the plot says it all
    if (box.hidden) return;
    const cols = names.map(col);
    $("corrtable").innerHTML = "<thead><tr><th></th>" + names.map((n) => '<th scope="col">' + esc(n) + "</th>").join("") + "</tr></thead><tbody>" +
      names.map((a, i) => '<tr><th scope="row">' + esc(a) + "</th>" + names.map((b, j) => {
        if (i === j) return '<td class="diag">–</td>';
        const r = S.pearson(cols[i], cols[j]).r, ok = Number.isFinite(r);
        const on = (xsel.value === b && ysel.value === a) ? " on" : "";
        return '<td class="r' + on + '" style="--r:' + (ok ? r : 0) + '"><button type="button" data-x="' + esc(b) + '" data-y="' + esc(a) +
          '" title="' + esc(b + " × " + a + ": " + S.strength(r)) + '">' + (ok ? r.toFixed(2) : "–") + "</button></td>";
      }).join("") + "</tr>").join("") + "</tbody>";
  }
  $("corrtable").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-x]");
    if (!b) return;
    xsel.value = b.dataset.x;
    ysel.value = b.dataset.y;
    remember();
    draw();
    $("mapgrid").scrollIntoView({ behavior: "smooth", block: "start" });
  });

  function refreshMarks() {
    pcpPaths.forEach((path, id) => {
      path.classList.toggle("sel", id === selected);
      if (id === selected) path.parentNode.appendChild(path);
    });
    scaled.forEach((s) => {
      const on = s.p.id === selected, hv = hover && s.p.id === hover.p.id;
      s.c.setAttribute("r", on || hv ? R_ACTIVE : R);
      s.c.classList.toggle("sel", on);
      s.c.classList.toggle("hov", !!hv);
      if (on || hv) s.c.parentNode.appendChild(s.c); // bring to front
    });
  }

  // ------------------------------------------------------------------ hover / click (nearest point)
  function nearest(ev) {
    const pt = svg.createSVGPoint();
    pt.x = ev.clientX; pt.y = ev.clientY;
    const loc = pt.matrixTransform(svg.getScreenCTM().inverse());
    let best = null, bd = HIT * HIT;
    for (const s of scaled) {
      const d = (s.x - loc.x) ** 2 + (s.y - loc.y) ** 2;
      if (d <= bd) { bd = d; best = s; }
    }
    return best;
  }
  // points too close to tell apart: clicking again steps through them
  const stack = (s) => (s ? scaled.filter((o) => Math.hypot(o.x - s.x, o.y - s.y) <= R) : []);
  const top = (s) => stack(s).find((o) => o.p.id === selected) || s; // of a stack, the selected one is what shows
  function thumb(p) {
    const v = vsel.value in p.images ? vsel.value : Object.keys(p.images)[0];
    return v ? p.images[v] : null;
  }
  svg.addEventListener("pointermove", (ev) => {
    const s = top(nearest(ev));
    if ((s && s.p.id) === (hover && hover.p.id)) return;
    showTip(s);
  });
  function showTip(s) {
    hover = s;
    refreshMarks();
    svg.style.cursor = s ? "pointer" : "default";
    if (!s) { tip.hidden = true; return; }
    const img = thumb(s.p), same = stack(s);
    const from = same.indexOf(s), next = same.slice(from).concat(same.slice(0, from)); // shown first, then in click order
    const ids = next.slice(0, 8).map((o) => (o === s ? "<b>" + esc(o.p.id) + "</b>" : esc(o.p.id))).join("、") + (same.length > 8 ? " ほか" : "");
    tip.innerHTML = (img ? '<img src="' + img + '" alt="">' : "") +
      "<b>" + esc(s.p.id) + "</b><br>" + esc(xsel.value) + ": " + fmt(s.p.metrics[xsel.value]) +
      "<br>" + esc(ysel.value) + ": " + fmt(s.p.metrics[ysel.value]) +
      (csel.value ? "<br>" + esc(csel.value) + ": " + fmt(s.p.metrics[csel.value]) : "") + (s.front ? "<br><b>パレート解</b>" : "") + (s.picked ? '<br><b class="pickmark"><svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2h8v12l-4-3-4 3z"/></svg>候補</b>' : "") +
      (same.length > 1 ? "<br>ここに " + same.length + " 案（クリックで次の案）: " + ids : "");
    tip.hidden = false;
    const box = svg.parentElement.getBoundingClientRect(), r = svg.getBoundingClientRect();
    const scale = r.width / svg.viewBox.baseVal.width;
    let left = r.left - box.left + s.x * scale + 14, y = r.top - box.top + s.y * scale + 14;
    if (left + 230 > box.width) left -= 250;
    if (y + 220 > box.height) y -= 230;
    tip.style.left = Math.max(0, left) + "px";
    tip.style.top = Math.max(0, y) + "px";
  }
  svg.addEventListener("pointerleave", () => { hover = null; tip.hidden = true; refreshMarks(); });
  svg.addEventListener("click", (ev) => {
    const s = nearest(ev);
    if (!s) return;
    const same = stack(s), i = same.findIndex((o) => o.p.id === selected);
    const next = i < 0 ? s : same[(i + 1) % same.length];
    select(next.p);
    showTip(next);
  });

  // the selected model stays in this page's URL and goes along with the page links (?m=)
  function carry(id) {
    const withM = (href) => { const u = new URL(href, location.href); u.searchParams.set("m", id); return u.href; };
    try { history.replaceState(null, "", withM(location.href)); } catch (e) { /* file:// pages may refuse */ }
    document.querySelectorAll(".sharenav a").forEach((a) => { a.href = withM(a.dataset.base || (a.dataset.base = a.getAttribute("href"))); });
  }

  function select(p) {
    selected = p.id;
    refreshMarks();
    showDetail(p);
    carry(p.id);
  }

  function showDetail(p) {
    if (window.ghdePane) window.ghdePane.show(p.id);
  }
  document.addEventListener("ghde:picks", () => { if (data && !$("mapgrid").hidden) draw(); }); // 候補 toggled in the pane

  // ------------------------------------------------------------------ table view (accessible alternative)
  let sortKey = null, sortDir = 1;
  function table(pts, xk, yk, front) {
    const head = $("ptable").querySelector("thead"), body = $("ptable").querySelector("tbody");
    const isFront = new Set(pts.filter((p, i) => front[i]).map((p) => p.id));
    const cols = [["id", "モデル"], [xk, xk + "（X）"], [yk, yk + "（Y）"]].concat(isFront.size ? [["front", "パレート解"]] : []);
    head.innerHTML = "<tr>" + cols.map(([k, l]) => '<th><button class="th" data-k="' + esc(k) + '">' + esc(l) +
      (sortKey === k ? (sortDir > 0 ? " ▲" : " ▼") : "") + "</button></th>").join("") + "<th></th></tr>";
    const val = (p, k) => (k === "id" ? p.id : k === "front" ? +isFront.has(p.id) : p.metrics[k]);
    const sorted = pts.slice().sort((a, b) => !sortKey ? 0 :
      (val(a, sortKey) > val(b, sortKey) ? 1 : val(a, sortKey) < val(b, sortKey) ? -1 : 0) * sortDir);
    body.innerHTML = sorted.map((p) => '<tr data-id="' + esc(p.id) + '"><td>' + esc(p.id) + "</td><td>" + fmt(p.metrics[xk]) +
      "</td><td>" + fmt(p.metrics[yk]) + "</td>" + (isFront.size ? "<td>" + (isFront.has(p.id) ? "◆" : "") + "</td>" : "") + '<td><button class="btn sm" data-pick="' + esc(p.id) + '">選択</button></td></tr>').join("");
  }
  $("ptable").addEventListener("click", (e) => {
    const th = e.target.closest("button.th");
    if (th) {
      sortDir = sortKey === th.dataset.k ? -sortDir : 1;
      sortKey = th.dataset.k;
      return draw();
    }
    const b = e.target.closest("button[data-pick]");
    if (b) select(data.points.find((p) => p.id === b.dataset.pick)); // applying to Rhino: the detail pane
  });

  // all models' parameters and metrics as CSV (UTF-8 with BOM so Excel reads the Japanese names)
  $("csvAll").addEventListener("click", () => {
    // a leading = + - @ in a text cell would run as a formula in Excel: prefix ' (numbers stay numbers)
    const cell = (v) => typeof v === "number" ? (Number.isFinite(v) ? String(v) : "") :
      '"' + String(v ?? "").replace(/^([=+\-@\t\r])/, "'$1").replace(/"/g, '""') + '"';
    const pkeys = [...new Set(data.points.flatMap((p) => Object.keys(p.seeds || {})))];
    const mkeys = data.metrics.map((m) => m.name);
    const mhead = mkeys.map((k) => (pkeys.includes(k) ? k + "（評価指標）" : k)); // a metric may share a parameter's name
    const lines = [["案"].concat(pkeys, mhead).map(cell).join(",")].concat(data.points.map((p) =>
      [p.id].concat(pkeys.map((k) => (p.seeds || {})[k]), mkeys.map((k) => p.metrics[k])).map(cell).join(",")));
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv" }));
    a.download = "models_" + project + ".csv";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });

  // ------------------------------------------------------------------ controls
  [xsel, ysel, csel, cweight, cwdir, schk, slvl].forEach((s) => s.addEventListener("change", () => { remember(); draw(); }));
  vsel.addEventListener("change", remember);
  pchk.addEventListener("change", () => { remember(); draw(); });
  only.addEventListener("change", () => { remember(); draw(); });
  [[xdir, xsel], [ydir, ysel]].forEach(([d, s]) => d.addEventListener("change", () => { dirs[s.value] = d.value; remember(); draw(); }));
  window.addEventListener("resize", () => { if (data && !$("mapgrid").hidden) draw(); });
  $("compute").addEventListener("click", () => {
    // the panel's metrics, each with how many models still lack it: those start checked
    $("computeList").innerHTML = data.configured.map((n) => {
      const lack = data.points.filter((p) => !(n in p.metrics)).length;
      return '<label class="fl chk"><input type="checkbox" value="' + esc(n) + '"' + (lack ? " checked" : "") + "> " + esc(n) +
        ' <span class="muted">（' + (lack ? "値のない案 " + lack + " / " + data.points.length : "全案で計算済み・計算し直す") + "）</span></label>";
    }).join("");
    $("computeDlg").returnValue = "";
    $("computeDlg").showModal();
  });
  $("computeDlg").addEventListener("close", async () => {
    if ($("computeDlg").returnValue !== "ok") return;
    const names = [...$("computeList").querySelectorAll("input:checked")].map((c) => c.value);
    if (!names.length) return say("計算する評価指標を選んでください", true);
    const r = await fetch(api("compute_metrics"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ metrics: names }) });
    const d = await r.json().catch(() => ({ ok: false, error: "HTTP " + r.status }));
    if (!d.ok) return say(d.error, true);
    say("計算を開始しました。完了すると Rhino に通知が出ます。完了後にこのページを再読み込みしてください。");
  });

  load().catch((e) => {
    say("データを読み込めません: " + e.message, true);
    $("empty").innerHTML = "<p>データを読み込めませんでした。ページを再読み込みしてください。</p>";
  });
})();
