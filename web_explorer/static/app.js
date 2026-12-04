(function () {
  const toast = document.getElementById("toast");
  const bridge = document.getElementById("bridge");
  let toastTimer = null;
  let busy = false;

  function say(msg, isErr, sticky) {
    toast.textContent = msg;
    toast.classList.toggle("err", !!isErr);
    toast.classList.add("show");
    clearTimeout(toastTimer);
    if (!sticky) toastTimer = setTimeout(() => toast.classList.remove("show"), isErr ? 7000 : 3500);
  }

  const dur = (s) => {
    s = Math.max(0, Math.round(s || 0));
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return h ? h + "時間" + m + "分" : m ? m + "分" : s + "秒";
  };
  const clock = (t) => new Date(t * 1000).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });

  // a run in Rhino: "生成 12/50 · 残り 6分（14:32）", the chip filling up as it goes
  function showRun(r) {
    const pct = r.total ? Math.floor(100 * r.done / r.total) : 0;
    bridge.textContent = (r.label || "生成") + " " + r.done + "/" + r.total +
      (r.eta ? " · 残り " + dur(r.remaining) + "（" + clock(r.eta) + "）" : " · 速度を計測中");
    bridge.className = "bridge ok run";
    bridge.style.setProperty("--p", pct + "%");
    bridge.title = (r.project_name || "") + "\n" + pct + "%" +
      (r.sec_per_model ? " · " + r.sec_per_model.toFixed(1) + " 秒/モデル（" + Math.round(3600 / r.sec_per_model) + " モデル/時）" : "") +
      " · 経過 " + dur(r.elapsed) + (r.failed ? " · 失敗 " + r.failed : "") + "\n" + (r.message || "") +
      (r.eta_basis ? "\n見積もり: " + r.eta_basis : "");
  }

  async function checkBridge() {
    let running = false;
    try {
      const r = await fetch("/api/bridge/status");
      const d = await r.json();
      running = !!(d.ok && d.run && d.run.status === "running");
      if (running) showRun(d.run);
      else {
        bridge.textContent = d.ok ? (d.busy ? "Rhino: 処理中 (" + d.busy + ")" : "Rhino: 接続中")
                                  : "Rhino: 未接続";
        bridge.className = "bridge " + (d.ok ? "ok" : "bad");
        bridge.title = d.ok ? (d.gh_document && d.gh_document.file_path) || ""
                            : "Rhino で open_explorer.py を実行して Bridge を起動してください\n" + d.error;
      }
    } catch (e) {
      // the page itself could not reach its server
      bridge.textContent = "Web サーバ停止中";
      bridge.className = "bridge bad";
      bridge.title = "Rhino のパネルで［Web を起動 / 開く］を押すか、プロジェクトフォルダの .bat から開き直してください";
    }
    setTimeout(checkBridge, running ? 5000 : 15000);
  }

  // apply a model to Rhino: the "Rhino に適用" button, or a double-click on one of its views
  // (a single click only selects it: sheet.js)
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest && ev.target.closest("button.apply-btn");
    if (btn) applyModel(btn);
  });
  document.addEventListener("dblclick", (ev) => {
    const cell = ev.target.closest && ev.target.closest("main.sheet button.cell");
    if (cell) applyModel(cell);
  });

  async function applyModel(cell) {
    if (busy) { say("復元処理中です。完了までお待ちください。"); return; }
    busy = true;
    const model = cell.dataset.model, view = cell.dataset.view;
    cell.classList.add("busy");
    const label = cell.dataset.label || cell.querySelector(".tag")?.textContent || view.toUpperCase();
    say(model + " / " + label + " を Grasshopper に復元中…", false, true);
    try {
      const project = document.querySelector("header[data-project], main[data-project]").dataset.project; // sheet, map, comments
      const r = await fetch("/api/p/" + encodeURIComponent(project) + "/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_id: model, view: view })
      });
      const d = await r.json();
      if (!d.ok) throw new Error(d.error || ("HTTP " + r.status));
      document.querySelectorAll(".mcard.applied").forEach((c) => c.classList.remove("applied"));
      document.getElementById(model)?.classList.add("applied");
      document.dispatchEvent(new CustomEvent("ghde:applied"));
      let msg = model + " / " + label + " を復元しました (" + d.solve_sec + "s)";
      if (d.rematched && d.rematched.length) msg += " ・名前で対応付けたスライダー " + d.rematched.length + "（" + d.rematched.map((m) => m.name).join("、") + "）";
      if (d.missing && d.missing.length) msg += " ・見つからないスライダー " + d.missing.length;
      if (d.gh_errors && d.gh_errors.length) msg += " ・GH エラー " + d.gh_errors.length;
      say(msg, !!(d.missing && d.missing.length));
    } catch (e) {
      say("復元に失敗: " + e.message, true);
    } finally {
      cell.classList.remove("busy");
      busy = false;
    }
  }

  // project page header (contact sheet / map / comments, _projhead.html): name, folder, sharing, delete
  const proj = document.querySelector("header[data-project]");
  async function postJson(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    try { return await r.json(); } catch (e) { return { ok: false, error: "HTTP " + r.status }; }
  }
  const folderBtn = document.getElementById("sheetFolder");
  if (folderBtn && proj) folderBtn.addEventListener("click", async () => {
    const d = await postJson("/api/p/" + encodeURIComponent(proj.dataset.project) + "/open_folder");
    say(d.ok ? "フォルダを開きました" : d.error, !d.ok);
  });
  const exportBtn = document.getElementById("sheetExport");
  if (exportBtn && proj) exportBtn.addEventListener("click", async () => {
    exportBtn.disabled = true;
    say("閲覧用フォルダを書き出しています…", false, true);
    try {
      const d = await postJson("/api/p/" + encodeURIComponent(proj.dataset.project) + "/export");
      if (!d.ok) throw new Error(d.error);
      say("書き出しました（" + d.models + " モデル / " + (d.bytes / 1e6).toFixed(1) + " MB）: " + d.folder +
          " — このフォルダを共有し、index.html をダブルクリックで開きます");
    } catch (e) {
      say("書き出しに失敗: " + e.message, true);
    } finally {
      exportBtn.disabled = false;
    }
  });
  // Web publishing (Cloudflare Pages): status polled while the background publisher works
  const pubBtn = document.getElementById("sheetPublish");
  const pubLink = document.getElementById("sheetPublicLink");
  if (pubBtn && proj) {
    const api = "/api/p/" + encodeURIComponent(proj.dataset.project) + "/publish";
    const BUSY = { starting: "準備中", queued: "順番待ち", building: "ページ作成中", uploading: "アップロード中" };
    let timer = null, last = null;
    const render = (d) => {
      const st = d.state || {};
      const busy = BUSY[st.status];
      pubBtn.hidden = false;
      pubBtn.disabled = !!busy;
      pubBtn.classList.toggle("on", !!st.enabled);
      pubBtn.textContent = busy ? "Web 公開: " + busy + "…" : st.enabled ? "Web 公開中（更新・停止）" : "Web 公開する";
      const sum = document.getElementById("sheetShareSum"); // the menu button says it too, without opening it
      if (sum) {
        sum.textContent = (busy ? "共有: " + busy + "…" : st.enabled ? "共有: 公開中" : "共有") + " ▾";
        sum.classList.toggle("on", !!st.enabled);
      }
      pubLink.hidden = !(st.enabled && d.url);
      if (d.url) pubLink.href = d.url;
      if (last && BUSY[last] && !busy) {
        if (st.status === "published") say("Web に公開しました: " + d.url);
        else if (st.status === "error") say("Web 公開に失敗: " + st.error, true);
        else if (st.status === "unpublished") say("Web 公開を停止しました");
      }
      last = st.status;
      clearTimeout(timer);
      if (busy) timer = setTimeout(refresh, 3000);
    };
    const refresh = async () => {
      try {
        const d = await (await fetch(api)).json();
        if (d.ok) render(d);
      } catch (e) { /* server restarting: try again on the next click */ }
    };
    pubBtn.addEventListener("click", async () => {
      let d0;
      try { d0 = await (await fetch(api)).json(); } catch (e) { return say("サーバに接続できません", true); }
      if (!d0.ok) return say(d0.error, true);
      if (!d0.enabled) return say("Web 公開はオフです。Rhino のパネル［設定］タブの「Web 公開」で設定してください", true);
      if (d0.problems.length) return say("Web 公開の設定が足りません: " + d0.problems.join(" / "), true);
      let body;
      if (d0.state.enabled) {
        // one dialog with an explicit cancel: two chained confirm()s turned "cancel" into "stop publishing?"
        const dlg = document.getElementById("pubDlg");
        dlg.returnValue = "";
        dlg.showModal();
        const choice = await new Promise((res) => dlg.addEventListener("close", () => res(dlg.returnValue), { once: true }));
        if (choice === "update") body = {};
        else if (choice === "stop") body = { enabled: false };
        else return;
      } else {
        if (!confirm("このプロジェクトを Web に公開しますか？\n公開先: " + d0.site +
                     "\nCloudflare Access を設定していない場合、URL を知っている人は誰でも見られます。")) return;
        body = { enabled: true };
      }
      const r = await fetch(api, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      let d;
      try { d = await r.json(); } catch (e) { d = { ok: false, error: "HTTP " + r.status }; }
      if (!d.ok) return say(d.error, true);
      say("Web 公開の処理を始めました（数十秒〜数分）", false, true);
      last = "starting";
      render(d);
    });
    refresh();
  }
  // title: edit in place (Enter / leaving the field saves, Escape cancels); display name only, the folder keeps its name
  const titleIn = document.getElementById("titleEdit");
  if (titleIn && proj) {
    let saved = titleIn.value;
    titleIn.addEventListener("keydown", (e) => {
      if (e.isComposing) return; // Japanese input: Enter / Escape belong to the IME
      if (e.key === "Enter") titleIn.blur();
      else if (e.key === "Escape") { titleIn.value = saved; titleIn.blur(); }
    });
    titleIn.addEventListener("blur", async () => {
      const name = titleIn.value.trim();
      if (!name || name === saved) { titleIn.value = saved; return; }
      const d = await postJson("/api/p/" + encodeURIComponent(proj.dataset.project) + "/rename", { name: name, rename_folder: false });
      if (!d.ok) { titleIn.value = saved; return say(d.error, true); }
      saved = titleIn.value = d.name;
      document.title = d.name + " – GH Design Explorer";
      if (delBtn) delBtn.dataset.name = d.name;
      say("名前を変更しました");
    });
  }
  const delBtn = document.getElementById("sheetDelete");
  if (delBtn && proj) delBtn.addEventListener("click", async () => {
    if (!confirm("「" + delBtn.dataset.name + "」（" + delBtn.dataset.count + " モデル）をごみ箱へ移動しますか？\nごみ箱から元に戻せます。")) return;
    const d = await postJson("/api/p/" + encodeURIComponent(proj.dataset.project) + "/delete");
    if (!d.ok) return say(d.error, true);
    location.href = "/";
  });

  // "共有" / "その他": one open at a time, closed after a choice, by Escape or a click elsewhere
  // (sheet.js does this on the contact sheet and in the exported copy)
  if (!document.querySelector("main.sheet")) {
    const menus = [...document.querySelectorAll("header details.more")];
    for (const more of menus) {
      more.querySelector(".menu").addEventListener("click", (e) => { if (e.target.closest("button, a, label")) more.open = false; });
      more.addEventListener("toggle", () => { if (more.open) menus.forEach((m) => { if (m !== more) m.open = false; }); });
    }
    document.addEventListener("click", (e) => menus.forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
    document.addEventListener("keydown", (e) => {
      const open = menus.find((m) => m.open);
      if (e.key === "Escape" && open) { open.open = false; open.querySelector("summary").focus(); }
    });
  }

  checkBridge();
})();
