// Project list: filter / sort / rename / memo / open folder / delete (to the Recycle Bin).
(function () {
  const list = document.getElementById("plist");
  if (!list) return;
  const items = () => Array.from(list.querySelectorAll(".pitem"));
  const toast = document.getElementById("toast");
  const dlg = document.getElementById("dlg");

  function say(msg, isErr) {
    toast.textContent = msg;
    toast.classList.toggle("err", !!isErr);
    toast.classList.add("show");
    clearTimeout(say.t);
    say.t = setTimeout(() => toast.classList.remove("show"), isErr ? 8000 : 3500);
  }

  async function post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
    let d = {};
    try { d = await r.json(); } catch (e) { /* non-JSON error page */ }
    if (!r.ok && d.ok === undefined) d = { ok: false, error: "HTTP " + r.status };
    return d;
  }
  const api = (id, action) => "/api/p/" + encodeURIComponent(id) + "/" + action;

  // ---- dialog helper: resolves with the form element on OK, null on cancel
  function ask(title, html, okLabel, danger) {
    document.getElementById("dlgtitle").textContent = title;
    document.getElementById("dlgbody").innerHTML = html;
    const ok = document.getElementById("dlgok");
    ok.textContent = okLabel || "OK";
    ok.classList.toggle("danger", !!danger);
    ok.classList.toggle("primary", !danger);
    dlg.returnValue = "";
    dlg.showModal();
    const first = dlg.querySelector("#dlgbody input, #dlgbody textarea");
    if (first) { first.focus(); if (first.select) first.select(); }
    return new Promise((resolve) => {
      dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok" ? dlg : null), { once: true });
    });
  }
  // not a submit button: Enter in a field must press OK (the form's first submit button), not cancel
  // the published site's list has no dialog (read-only): this file runs there too
  if (dlg) document.getElementById("dlgcancel").addEventListener("click", () => dlg.close("cancel"));
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ---- filter & sort
  const q = document.getElementById("q");
  const sort = document.getElementById("sort");
  function apply() {
    const term = (q.value || "").trim().toLowerCase();
    const arr = items();
    arr.forEach((li) => {
      const hay = (li.dataset.name + " " + li.dataset.memo + " " + li.dataset.id).toLowerCase();
      li.hidden = term && !hay.includes(term);
    });
    const key = sort.value;
    arr.sort((a, b) => {
      if (key === "name") return a.dataset.name.localeCompare(b.dataset.name, "ja");
      if (key === "count") return (+b.dataset.count) - (+a.dataset.count);
      const c = (a.dataset.created || "").localeCompare(b.dataset.created || "");
      return key === "old" ? c : -c;
    });
    arr.forEach((li) => list.appendChild(li));
    try { localStorage.setItem("ghde.sort", key); } catch (e) { /* storage unavailable */ }
    updateSel();
  }

  // ---- selection
  const selall = document.getElementById("selall");
  const delsel = document.getElementById("delsel");
  const selected = () => items().filter((li) => !li.hidden && li.querySelector(".psel:checked"));
  function updateSel() {
    if (!delsel) return;
    const n = selected().length;
    delsel.disabled = n === 0;
    delsel.textContent = n ? "選択を削除 (" + n + ")" : "選択を削除";
    items().forEach((li) => li.classList.toggle("sel", !!li.querySelector(".psel:checked")));
  }
  list.addEventListener("change", (e) => { if (e.target.classList.contains("psel")) updateSel(); });
  if (selall) selall.addEventListener("change", () => {
    items().filter((li) => !li.hidden).forEach((li) => {
      const c = li.querySelector(".psel"); if (c) c.checked = selall.checked;
    });
    updateSel();
  });

  async function deleteIds(lis) {
    const names = lis.map((li) => "<li>" + esc(li.dataset.name) + " <small>(" + li.dataset.count + " モデル)</small></li>").join("");
    const okd = await ask(lis.length === 1 ? "プロジェクトを削除" : lis.length + " 件のプロジェクトを削除",
      "<p>次のフォルダを <b>ごみ箱</b> へ移動します（ごみ箱から元に戻せます）。</p><ul class='dlglist'>" + names + "</ul>",
      "ごみ箱へ移動", true);
    if (!okd) return;
    const d = await post("/api/projects/delete", { ids: lis.map((li) => li.dataset.id) });
    (d.deleted || []).forEach((id) => { const li = list.querySelector('.pitem[data-id="' + CSS.escape(id) + '"]'); if (li) li.remove(); });
    const errs = Object.entries(d.errors || {});
    if (errs.length) say(errs.map(([id, m]) => id + ": " + m).join(" / "), true);
    else say((d.deleted || []).length + " 件をごみ箱へ移動しました");
    if (d.error) say(d.error, true);
    updateSel();
    const c = document.querySelector(".bar .count");
    if (c) c.textContent = items().length + " projects";
  }
  if (delsel) delsel.addEventListener("click", () => deleteIds(selected()));

  // ---- per-card actions
  async function run(li, act) {
    const id = li.dataset.id;
    if (act === "delete") return deleteIds([li]);
    if (act === "folder") {
      const d = await post(api(id, "open_folder"));
      return d.ok ? say("フォルダを開きました") : say(d.error, true);
    }
    if (act === "memo") {
      const f = await ask("メモ", "<textarea id='f_memo' rows='5' maxlength='2000'>" + esc(li.dataset.memo) + "</textarea>", "保存");
      if (!f) return;
      const d = await post(api(id, "memo"), { memo: f.querySelector("#f_memo").value });
      if (!d.ok) return say(d.error, true);
      li.dataset.memo = d.memo;
      let m = li.querySelector(".pmemo");
      if (!m && d.memo) { m = document.createElement("div"); m.className = "pmemo"; li.querySelector(".pid").after(m); }
      if (m) { if (d.memo) m.textContent = d.memo; else m.remove(); }
      return say("メモを保存しました");
    }
    if (act === "rename") {
      const running = li.dataset.status === "running";
      const p = ask("名前を変更",
        "<label class='fl'>新しい名前<input id='f_name' required maxlength='80' value='" + esc(li.dataset.name) + "'></label>" +
        "<label class='fl chk'><input id='f_folder' type='checkbox'" + (running ? " disabled" : "") + "> フォルダ名も変更する</label>" +
        "<p class='fhint' id='f_hint'></p>",
        "変更");
      const nameIn = dlg.querySelector("#f_name"), folderIn = dlg.querySelector("#f_folder");
      const hint = dlg.querySelector("#f_hint"), okBtn = document.getElementById("dlgok");
      const target = () => folderName(nameIn.value, id);
      const update = () => {
        const name = nameIn.value.trim();
        hint.textContent = running ? "生成中はフォルダ名を変更できません（表示名だけ変わります）"
          : folderIn.checked ? "フォルダ: " + target() + "\nブックマークしたこのプロジェクトの URL は使えなくなります"
          : "表示名だけ変わります。フォルダ名と URL はそのままです";
        okBtn.disabled = !name || (name === li.dataset.name && !(folderIn.checked && target() !== id));
      };
      nameIn.addEventListener("input", update);
      folderIn.addEventListener("change", update);
      update();
      const f = await p;
      okBtn.disabled = false;
      if (!f) return;
      const d = await post(api(id, "rename"), { name: nameIn.value.trim(), rename_folder: folderIn.checked });
      if (!d.ok) return say(d.error, true);
      if (d.id !== id) { say("名前を変更しました"); return setTimeout(() => location.reload(), 600); }
      li.dataset.name = d.name;
      li.querySelector(".pname").textContent = d.name;
      apply();
      return say("名前を変更しました");
    }
  }

  list.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-act]");
    if (b) run(b.closest(".pitem"), b.dataset.act);
  });

  // shortcut: mirrors projects.safe_name / rename_project for the preview only; the server decides the real name
  function folderName(name, id) {
    let s = name.trim().replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").replace(/^[ .]+|[ .]+$/g, "").slice(0, 80) || "project";
    const m = id.match(/_(\d{8}_\d{6}(?:_\d+)?)$/);
    return m ? s + "_" + m[1] : s + "_…";
  }

  // per-card "…" menus: one open at a time; close after a choice, on Escape and on a click elsewhere
  const menus = [...document.querySelectorAll(".pcard details.more")];
  for (const m of menus) {
    m.querySelector(".menu").addEventListener("click", (e) => { if (e.target.closest("button")) m.open = false; });
    m.addEventListener("toggle", () => {
      if (m.open) menus.forEach((o) => { if (o !== m) o.open = false; });
      else { const menu = m.querySelector(".menu"); menu.classList.remove("atpoint"); menu.style.left = menu.style.top = ""; }
    });
  }

  // right-click on a card: the same menu, at the pointer (like a file manager)
  list.addEventListener("contextmenu", (e) => {
    const li = e.target.closest(".pitem");
    const m = li && li.querySelector("details.more");
    if (!m || e.target.closest("input, textarea")) return;
    e.preventDefault();
    m.open = true;
    if (!e.clientX && !e.clientY) return m.querySelector(".menu .btn").focus(); // keyboard menu key: below the "…" button
    const menu = m.querySelector(".menu");
    menu.classList.add("atpoint");
    const r = menu.getBoundingClientRect();
    menu.style.left = Math.max(4, Math.min(e.clientX, innerWidth - r.width - 4)) + "px";
    menu.style.top = Math.max(4, Math.min(e.clientY, innerHeight - r.height - 4)) + "px";
  });
  addEventListener("scroll", () => menus.forEach((m) => { if (m.querySelector(".menu.atpoint")) m.open = false; }), true);
  document.addEventListener("click", (e) => menus.forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
  document.addEventListener("keydown", (e) => {
    const open = menus.find((m) => m.open);
    if (e.key === "Escape" && open) { open.open = false; open.querySelector("summary").focus(); }
  });

  // ---- grid / list view (like a file manager); the choice is kept per browser
  const viewBtns = [...document.querySelectorAll(".viewseg [data-view]")];
  function setView(v) {
    list.classList.toggle("rows", v === "rows");
    viewBtns.forEach((b) => { const on = b.dataset.view === v; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
    try { localStorage.setItem("ghde.view", v); } catch (e) { /* storage unavailable */ }
  }
  viewBtns.forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  if (viewBtns.length) {
    let v = "grid";
    try { v = localStorage.getItem("ghde.view") || "grid"; } catch (e) { /* ignore */ }
    setView(v);
  }
  // list view: the column headings sort (the same as the sort menu; 作成日時 toggles new / old)
  list.addEventListener("click", (e) => {
    const h = e.target.closest(".phead [data-sort]");
    if (!h) return;
    const k = h.dataset.sort;
    sort.value = k === "new" && sort.value === "new" ? "old" : k;
    apply();
  });

  // ---- a click selects a project and shows its summary on the right; a double click opens it
  const pane = document.getElementById("pdetail");
  let cur = null;
  const MODES = { random: "ランダム", sequential: "連番", lhs: "範囲をむらなく（LHS）", grid: "値の一覧（grid）" };
  const STATUS = { done: "完了", running: "生成中", stopped: "停止", error: "エラー" };
  const when = (t) => esc(String(t || "").slice(0, 16).replace("T", " "));
  const took = (a, b) => {
    const s = (new Date(b) - new Date(a)) / 1000;
    if (!(s >= 0)) return "";
    const h = Math.floor(s / 3600), m = Math.round(s / 60) % 60;
    return h ? h + "時間" + m + "分" : Math.max(1, Math.round(s / 60)) + "分";
  };
  const num = (v) => (typeof v === "number" ? +v.toFixed(3) : v);
  // the panel's 値の一覧 as typed ("10,25,50" / "1-20"): spaced so it wraps, ranges as 1〜20, how many values
  const values = (v) => {
    const items = String(v).split(",").map((s) => s.trim()).filter(Boolean)
      .map((s) => s.replace(/^(-?[\d.]+)\s*-\s*(-?[\d.]+)$/, "$1〜$2"));
    return items.join(", ") + (items.length > 1 ? "（" + items.length + " 個）" : "");
  };
  const row = (k, v) => (v === "" || v == null ? "" : "<dt>" + k + "</dt><dd>" + v + "</dd>");
  function picksHere(id) {
    try { return JSON.parse(localStorage.getItem("ghde.pick." + id) || "[]").length; } catch (e) { return 0; }
  }

  // the published list: the summaries are embedded (no server to ask), and nothing can be edited
  const SUMS = window.GHDE_SUMMARIES || null;
  function render(li, d) {
    d = Object.assign({ params: [], metrics: [], views: [] }, d);
    const thumb = li.querySelector("img.thumb");
    const params = d.params.map((p) => "<li><b>" + esc(p.name) + "</b> " +
      esc(p.values ? values(p.values) : p.min != null ? num(p.min) + (p.max != null ? " – " + num(p.max) : "") : "") + "</li>").join("");
    const state = (STATUS[d.status] || d.status || "") + (d.failed ? "（失敗 " + d.failed + " 案）" : "");
    const done = d.finished ? when(d.finished) + (d.created ? "（所要 " + took(d.created, d.finished) + "）" : "") : "";
    const review = d.comments || d.ratings
      ? "コメント " + d.comments + " 件" + (d.open_comments ? "（未解決 " + d.open_comments + "）" : "") +
        " · 評価 " + d.ratings + " 件 · " + d.reviewers + " 人" : "まだありません";
    const picks = picksHere(d.pick || d.id);
    pane.innerHTML =
      '<div class="pdhead"><h2>' + esc(d.name) + '</h2><button type="button" class="btn sm pdclose" aria-label="概要を閉じる" title="閉じる（Esc）">×</button></div>' +
      (thumb ? '<img class="pdthumb" alt="" src="' + thumb.src + '">' : "") +
      '<div class="pdacts"><a class="btn primary" href="' + d.links.sheet + '">開く</a><a class="btn" href="' + d.links.map + '">マップ</a>' +
      '<a class="btn" href="' + d.links.comments + '">コメント</a></div>' +
      "<dl>" + row("案の数", d.count + " 案" + (d.status === "running" && d.planned ? "（予定 " + d.planned + "）" : "")) +
      row("状態", esc(state)) + row("作成", when(d.created)) + row("完了", done) +
      row("メモ", d.memo ? '<span class="pdmemo">' + esc(d.memo) + "</span>" : SUMS ? "なし" : '<button type="button" class="linkbtn" data-act="memo">メモを書く</button>') +
      "</dl><h3>生成の設定</h3><dl>" +
      row("GH ファイル", d.gh_document ? '<span title="' + esc(d.gh_document) + '">' + esc(d.gh_document.split(/[\\/]/).pop()) + "</span>" : "") +
      row("生成方法", esc(MODES[d.mode] || d.mode || "") + (d.added ? "（あとから " + d.added + " 回追加）" : "")) +
      row("パラメータ", params ? '<ul class="pdlist">' + params + "</ul>" : "") +
      row("評価指標", d.metrics.length ? esc(d.metrics.join("、")) : "なし") +
      row("視点", esc(d.views.join("、"))) + row("3D モデル", d.mesh ? "あり" : "なし") +
      "</dl><h3>共有・レビュー</h3><dl>" +
      (SUMS ? row("公開ページの更新", when(d.updated))
        : row("Web 公開", d.published ? (d.public_url ? '<a href="' + esc(d.public_url) + '" target="_blank" rel="noopener">公開中 ↗</a>' : "公開中") : "公開していません")) +
      row("評価・コメント", review) +
      row("候補", picks ? picks + " 案（このブラウザ）" : "なし（このブラウザ）") +
      "</dl>" + (SUMS ? "" : "<h3>場所</h3><p class=\"pdpath\">" + esc(d.folder) + "</p>" +
      '<div class="pdacts"><button type="button" class="btn sm" data-act="folder">フォルダを開く</button>' +
      '<button type="button" class="btn sm" data-act="rename">名前を変更…</button>' +
      '<button type="button" class="btn sm" data-act="memo">メモを編集…</button>' +
      '<button type="button" class="btn sm danger" data-act="delete">削除…</button></div>');
  }
  async function showDetail(li) {
    if (!pane || li.dataset.legacy) return;
    items().forEach((x) => x.classList.toggle("cur", x === li));
    cur = li;
    pane.hidden = false;
    document.body.classList.add("pd-open");
    let d;
    if (SUMS) d = SUMS[li.dataset.id] ? Object.assign({ ok: true }, SUMS[li.dataset.id]) : { ok: false, error: "概要がありません" };
    else try { d = await (await fetch(api(li.dataset.id, "summary"))).json(); } catch (e) { d = { ok: false, error: "サーバに接続できません" }; }
    if (cur !== li) return; // another card was clicked meanwhile
    if (!d.ok) { pane.innerHTML = '<p class="err">' + esc(d.error) + "</p>"; return; }
    render(li, d);
  }
  function closeDetail() {
    if (!pane) return;
    pane.hidden = true;
    document.body.classList.remove("pd-open");
    if (cur) cur.classList.remove("cur");
    cur = null;
  }
  if (pane) {
    list.addEventListener("click", (e) => {
      const li = e.target.closest(".pitem");
      if (!li || e.target.closest("button, input, summary, .menu, .pactions a")) return;
      const link = e.target.closest("a");
      // ctrl / shift / middle click and Enter on a focused link still open it (new tab, keyboard)
      if (link && (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0 || e.detail === 0)) return;
      e.preventDefault();
      if (e.detail === 1) showDetail(li);
    });
    list.addEventListener("dblclick", (e) => {
      const li = e.target.closest(".pitem");
      if (!li || e.target.closest("button, input, summary, .menu, .pactions")) return;
      location.href = li.querySelector("a.pname").href;
    });
    list.addEventListener("mousedown", (e) => { if (e.detail > 1) e.preventDefault(); }); // no text selection on a double click
    pane.addEventListener("click", async (e) => {
      if (e.target.closest(".pdclose")) return closeDetail();
      const b = e.target.closest("button[data-act]");
      if (!b || !cur) return;
      const li = cur;
      await run(li, b.dataset.act);
      if (li.isConnected) showDetail(li); else closeDetail();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && cur && !(dlg && dlg.open) && !menus.some((m) => m.open)) closeDetail();
    });
    // a click anywhere else closes the summary (the header and toolbar too), except on a control there
    document.addEventListener("click", (e) => {
      if (cur && e.isTrusted && !e.target.closest(".pitem, .phead, #pdetail, dialog, .splitter, input, select, button, a, label, summary")) closeDetail();
    });

    // arrow keys move the selection (grid: by row and column), Enter opens it
    addEventListener("keydown", (e) => {
      const dir = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: "up", ArrowDown: "down", Enter: 0 }[e.key];
      if (dir === undefined || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || (dlg && dlg.open) || menus.some((m) => m.open)) return;
      if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
      if (dir === 0 && e.target.closest && e.target.closest("a, button, summary")) return; // Enter on a link / button: its own action
      const shown = items().filter((li) => !li.hidden && !li.dataset.legacy);
      if (!shown.length) return;
      e.preventDefault();
      let i = shown.indexOf(cur);
      if (dir === 0) { if (cur) location.href = cur.querySelector("a.pname").href; return; }
      if (i < 0) i = -1; // nothing selected yet: any arrow starts at the first project
      const cols = list.classList.contains("rows") ? 1 : shown.filter((li) => li.offsetTop === shown[0].offsetTop).length;
      const step = dir === "up" ? -cols : dir === "down" ? cols : dir;
      const next = shown[i < 0 ? 0 : Math.max(0, Math.min(shown.length - 1, i + step))];
      if (next !== cur) {
        showDetail(next);
        next.querySelector("a.pname").focus({ preventScroll: true }); // Enter then opens this one
        next.scrollIntoView({ block: "nearest" });
      }
    });
  }

  // initial filter / sort (after everything above is defined)
  if (q) {
    try { sort.value = localStorage.getItem("ghde.sort") || "new"; } catch (e) { /* ignore */ }
    q.addEventListener("input", apply);
    sort.addEventListener("change", apply);
    apply();
  }
})();
