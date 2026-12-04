// Full-page 3D viewer (same engine as the contact sheet / map).
import { Engine, loadGLB } from "ghde/lib3d";

const main = document.querySelector("main.viewer");
const project = main.dataset.project;
const api = (a) => "/api/p/" + encodeURIComponent(project) + "/" + a;
const $ = (id) => document.getElementById(id);
const stage = $("stage"), status = $("vstatus"), empty = $("vempty"), detail = $("vdetail");

function say(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.toggle("err", !!isErr);
  t.classList.add("show");
  clearTimeout(say.t);
  say.t = setTimeout(() => t.classList.remove("show"), isErr ? 8000 : 3500);
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v) => {
  if (typeof v !== "number") return esc(v);
  const a = Math.abs(v);
  if (a >= 1e6) return new Intl.NumberFormat("ja-JP", { notation: "compact", maximumSignificantDigits: 4 }).format(v);  // 27.9億
  return a !== 0 && a < 1e-3 ? v.toExponential(3) : new Intl.NumberFormat("ja-JP", { maximumSignificantDigits: 6 }).format(v);
};

const engine = new Engine({ background: "--bg", edges: true });
stage.prepend(engine.canvas);
const resize = () => engine.setSize(stage.clientWidth, stage.clientHeight);
new ResizeObserver(resize).observe(stage);
resize();
engine.start();
window.ghdeViewer = engine; // for debugging from the console (engine.render(), engine.getView(), ...)

let points = [], current = null, currentView = null, firstLoad = true;

function renderViews(p) {
  $("views").innerHTML = Object.entries(p.views || {}).map(([k, v]) =>
    '<button class="btn sm" data-view="' + esc(k) + '">' + esc(v.label || k) + "</button>").join("") +
    '<button class="btn sm" data-view="" title="全体表示（F）">全体</button>';
}
$("views").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-view]");
  if (!b) return;
  currentView = b.dataset.view || null;
  engine.look(currentView ? current.views[currentView] : null);
});

// parts of the model (one per GH source chosen in Rhino) can be shown / hidden
function renderParts() {
  const names = engine.model.children.map((o, i) => o.name || "形状 " + (i + 1));
  $("parts").hidden = names.length < 2;
  $("parts").innerHTML = names.map((n, i) => '<label><input type="checkbox" data-part="' + i + '" checked> ' + esc(n) + "</label>").join("");
}
$("parts").addEventListener("change", (e) => {
  const i = e.target.dataset.part;
  if (i === undefined) return;
  engine.model.children[+i].visible = e.target.checked;
  engine.rebuildEdges();
  engine.edgeGroup.children.forEach((o, k) => { o.visible = engine.model.children[k]?.visible !== false; });
});

function renderDetail(p) {
  const rows = (obj) => Object.entries(obj || {}).map(([k, v]) => "<dt>" + esc(k) + "</dt><dd>" + fmt(v) + "</dd>").join("");
  const st = p.mesh_stats;
  detail.innerHTML = "<h2>" + esc(p.id) + "</h2>" +
    (Object.keys(p.metrics || {}).length ? "<h3>評価指標</h3><dl>" + rows(p.metrics) + "</dl>" : "") +
    "<h3>パラメータ</h3><dl>" + rows(p.seeds) + "</dl>" +
    (st ? '<p class="muted">メッシュ: ' + fmt(st.faces) + " 面 / " + fmt(Math.round(st.bytes / 1024)) + " KB</p>" : "") +
    (window.GHDE_STATIC ? "" : '<button class="btn primary" id="apply">Rhino に適用</button>' +
      (p.mesh ? ' <a class="btn" href="' + p.mesh + '" download="' + esc(p.id) + '.glb">glb を保存</a>' : ""));
  $("apply")?.addEventListener("click", () => applyToRhino(p));
}

async function applyToRhino(p) {
  const view = currentView || Object.keys(p.views || {})[0];
  say(p.id + " を Rhino / Grasshopper に適用中…");
  try {
    const r = await fetch(api("restore"), { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: p.id, view }) });
    const d = await r.json();
    if (!d.ok) throw new Error(d.error || "HTTP " + r.status);
    say(p.id + " を適用しました（" + d.solve_sec + "s）");
  } catch (e) {
    say("適用に失敗: " + e.message, true);
  }
}

async function show(id) {
  const p = points.find((q) => q.id === id);
  if (!p) return;
  current = p;
  $("mid").textContent = p.id;
  document.title = document.title.replace(/^\S+/, p.id);
  history.replaceState(null, "", window.GHDE_STATIC ? "?m=" + encodeURIComponent(p.id)
    : location.pathname.replace(/[^/]+$/, encodeURIComponent(p.id)));
  // back to the sheet / map with this model selected
  document.querySelectorAll("a.back, .sharenav a").forEach((a) => {
    const u = new URL(a.dataset.base || (a.dataset.base = a.getAttribute("href")), location.href);
    u.searchParams.set("m", p.id);
    a.href = u.href;
  });
  renderDetail(p);
  renderViews(p);
  const i = points.indexOf(p);
  $("prev").disabled = i <= 0;
  $("next").disabled = i >= points.length - 1;
  engine.setModel(null);
  renderParts();
  if (!p.mesh) {
    status.textContent = "";
    empty.hidden = false;
    empty.innerHTML = "<p>このモデルには 3D メッシュが保存されていません。</p>" + (project !== "_" && !window.GHDE_STATIC ?
      "<p>Rhino が起動していれば、このプロジェクトの全モデルのメッシュを後から作成できます（1 モデル数秒）。</p>" +
      '<button class="btn primary" id="build">3D メッシュを作成</button>' : "");
    $("build")?.addEventListener("click", buildMeshes);
    if (firstLoad && engine.context.children.length) { firstLoad = false; engine.look(null); }
    return;
  }
  empty.hidden = true;
  status.textContent = "読み込み中…";
  try {
    const g = await loadGLB(p.mesh);
    if (current !== p) return; // moved on meanwhile
    engine.setWireframe($("tWire").checked);
    engine.setModel(g);
    renderParts();
    status.textContent = fmt(p.mesh_stats?.faces || 0) + " 面";
    if (firstLoad) {
      firstLoad = false;
      currentView = Object.keys(p.views || {})[0] || null;
      engine.look(currentView ? p.views[currentView] : null);
    }
  } catch (e) {
    status.textContent = "";
    say("3D データを読み込めません: " + e.message, true);
  }
}

async function buildMeshes() {
  if (!confirm("このプロジェクトの全モデル（" + points.length + " 個）について、Rhino で再計算して 3D メッシュを作成します。開始しますか？")) return;
  const r = await fetch(api("build_meshes"), { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  const d = await r.json().catch(() => ({ ok: false, error: "HTTP " + r.status }));
  if (!d.ok) return say(d.error, true);
  say("作成を開始しました。完了すると Rhino に通知が出ます。完了後にこのページを再読み込みしてください。");
}

$("tContext").addEventListener("change", (e) => { engine.context.visible = e.target.checked; });
$("tEdges").addEventListener("change", (e) => { engine.showEdges = e.target.checked; engine.rebuildEdges(); });
$("tWire").addEventListener("change", (e) => engine.setWireframe(e.target.checked));
const step = (k) => { const i = points.indexOf(current) + k; if (points[i]) show(points[i].id); };
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select")) return;
  if (e.key === "ArrowLeft") step(-1);
  else if (e.key === "ArrowRight") step(1);
  else if (e.key === "f" || e.key === "F") engine.look(null);
});

const data = window.GHDE_POINTS || await (await fetch(api("points"))).json(); // embedded in the read-only export
points = data.points;
if (main.dataset.context) {
  try { engine.setContext(await loadGLB(main.dataset.context)); } catch (e) { $("tContext").disabled = true; }
} else {
  $("tContext").disabled = true;
  $("tContext").checked = false;
}
await show(main.dataset.model || new URLSearchParams(location.search).get("m") || points[0]?.id);
