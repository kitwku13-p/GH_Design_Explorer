// The selected model, large, on the map and the comment list: the contact sheet's detail pane (_detail.html,
// the same look), filled from the model data (/api/p/<id>/points, or window.GHDE_POINTS in the exported copy).
// sheet.js fills the same pane from its rows on the contact sheet. The view shown large is shared with the sheet.
// Use: ghdePane.show(id), ghdePane.data() -> Promise of the points data (map.js reuses it). Fires "ghde:select".
(function () {
  const pane = document.getElementById("dpane");
  const main = document.querySelector("main[data-project]");
  if (!pane || !main || main.classList.contains("sheet")) return;
  const project = main.dataset.project;
  const STATIC = !!window.GHDE_STATIC || location.protocol === "file:" || !document.querySelector("header[data-project]");
  const $ = (sel) => pane.querySelector(sel);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const big = new Intl.NumberFormat("ja-JP", { notation: "compact", maximumSignificantDigits: 4 });
  const fmt = (v) => typeof v !== "number" || !isFinite(v) ? (v == null ? "–" : String(v))
    : Math.abs(v) >= 1e6 ? big.format(v) : new Intl.NumberFormat("ja-JP", { maximumSignificantDigits: 6 }).format(v);
  const store = {
    get: (k, d) => { try { return localStorage.getItem(k) || d; } catch (e) { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ } },
  };
  const PICK_ICON = '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2h8v12l-4-3-4 3z"/></svg>';
  const pickKey = "ghde.pick." + project;
  const picks = () => { try { return new Set(JSON.parse(localStorage.getItem(pickKey) || "[]")); } catch (e) { return new Set(); } };

  // the header height, so the sticky pane starts below the sticky header (as on the sheet)
  const bar = document.querySelector("header.bar");
  if (bar) new ResizeObserver(() => document.documentElement.style.setProperty("--hdr", bar.offsetHeight + "px")).observe(bar);

  let loaded = null, data = null, cur = null, view = store.get("ghde.sheet.hero", "");
  const load = () => loaded || (loaded = (window.GHDE_POINTS ? Promise.resolve(window.GHDE_POINTS)
    : fetch("/api/p/" + encodeURIComponent(project) + "/points").then((r) => r.json())).then((d) => (data = d)));

  const tabsBox = $("#dtabs");
  function buildTabs() {
    if (tabsBox.children.length) return;
    const has3d = data.points.some((p) => p.mesh);
    tabsBox.innerHTML = (has3d ? '<button type="button" data-key="3d">3D</button>' : "") +
      data.views.map((v) => '<button type="button" data-key="v:' + esc(v.key) + '">' + esc(v.label) + "</button>").join("");
    if (!has3d) { $(".d3d")?.remove(); $("#sync3d")?.closest("label")?.remove(); }
  }
  const keys = () => [...tabsBox.querySelectorAll("[data-key]")].map((b) => b.dataset.key);

  function show3d(p) {
    window.ghdeDetail3d = p ? { mesh: p.mesh, view: (p.views || {})[Object.keys(p.views || {})[0]] || null, model: p.id } : null;
    document.dispatchEvent(new CustomEvent("ghde:3d", { detail: window.ghdeDetail3d }));
  }

  function render() {
    const p = cur;
    if (!p) return;
    if (!keys().includes(view)) view = keys().find((k) => k.startsWith("v:") && p.images[k.slice(2)]) || keys()[0] || "";
    tabsBox.querySelectorAll("[data-key]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.key === view));
    pane.setAttribute("aria-label", p.id + " の詳細");
    const firstImage = data.views.find((v) => p.images[v.key]);
    const applyView = view.startsWith("v:") && p.images[view.slice(2)] ? view.slice(2) : firstImage && firstImage.key;
    const applyLabel = (data.views.find((v) => v.key === applyView) || {}).label || applyView;
    const on = picks().has(p.id);
    $(".dhead").innerHTML = '<header class="mhead"><h2 class="mid">' + esc(p.id) + "</h2>" +
      (on ? '<span class="pickmark">' + PICK_ICON + "候補</span>" : "") +
      '<span class="mactions"><button type="button" class="btn sm pick-btn" aria-pressed="' + on + '" title="' +
      (on ? "候補から外す" : "候補に追加") + '（自分用の印。このブラウザに保存）">' + PICK_ICON + "候補</button>" +
      (p.mesh ? '<a class="btn sm" href="' + esc(p.viewer) + '" title="全画面の 3D ビューアで開く">3D 全画面 ↗</a>' : "") +
      (!STATIC && applyView ? '<button class="btn sm primary apply-btn" data-model="' + esc(p.id) + '" data-view="' + esc(applyView) +
        '" data-label="' + esc(applyLabel) + '" title="' + esc(p.id + " / " + applyLabel) + ' を Rhino / Grasshopper に適用">Rhino に適用</button>' : "") +
      "</span></header>";
    const rows = (o) => Object.entries(o || {}).map(([k, v]) => "<dt>" + esc(k) + "</dt><dd>" + esc(fmt(v)) + "</dd>").join("");
    $(".dfacts").innerHTML = '<div class="facts"><dl><dt class="fh">パラメータ</dt><dd class="fh"></dd>' + rows(p.seeds) + "</dl>" +
      (Object.keys(p.metrics || {}).length ? '<dl><dt class="fh">評価指標</dt><dd class="fh"></dd>' + rows(p.metrics) + "</dl>" : "") + "</div>";
    const img = $(".dimg"), missing = $(".dmissing");
    img.hidden = missing.hidden = true;
    if (view === "3d") {
      if (p.mesh) return show3d(p);
      missing.textContent = "3D なし";
      missing.hidden = false;
      return show3d(null);
    }
    show3d(null);
    const src = p.images[view.slice(2)];
    if (src) { img.src = src; img.alt = p.id; img.hidden = false; }
    else { missing.textContent = "–"; missing.hidden = false; }
  }

  // the selected model goes along with the page links (?m=), like on the sheet and the map
  function carry(id) {
    const withM = (href) => { const u = new URL(href, location.href); u.searchParams.set("m", id); return u.href; };
    try { history.replaceState(null, "", withM(location.href)); } catch (e) { /* file:// pages may refuse */ }
    document.querySelectorAll(".sharenav a").forEach((a) => { a.href = withM(a.dataset.base || (a.dataset.base = a.getAttribute("href"))); });
  }

  async function show(id) {
    await load();
    const p = data.points.find((x) => x.id === id);
    if (!p) return;
    buildTabs();
    pane.hidden = false;
    cur = p;
    render();
    carry(p.id);
    document.dispatchEvent(new CustomEvent("ghde:select", { detail: p.id }));
  }

  tabsBox.addEventListener("click", (e) => {
    const b = e.target.closest("[data-key]");
    if (!b) return;
    view = b.dataset.key;
    store.set("ghde.sheet.hero", view);
    render();
  });
  pane.addEventListener("click", (e) => {
    if (!cur || !e.target.closest(".pick-btn")) return;
    const s = picks();
    if (s.has(cur.id)) s.delete(cur.id); else s.add(cur.id);
    store.set(pickKey, JSON.stringify([...s]));
    render();
    document.dispatchEvent(new CustomEvent("ghde:picks")); // the map redraws its marks
  });
  const help = $(".dhelp");
  if (help) help.textContent = (STATIC ? "" : "［Rhino に適用］: 大きく表示中の視点で適用 · ") + "候補はコンタクトシートと共通です";

  window.ghdePane = { show, data: load, current: () => cur && cur.id };
})();
