// Design reviews: 1-5 ratings per criterion, and comments on a model, on one of its images or
// on a pin placed in an image. Two pages use this script:
//   main.sheet   contact sheet (stars on each card + a comment drawer)
//   main.rvpage  comment list of the whole project (comments / rating table tabs; a row shows its model in the
//                shared detail pane on the right, dpane.js)
//
// Where reviews live (store):
//   local web UI         /api/p/<project>/reviews/...  (reviews.json, synced with the published site)
//   published site       window.GHDE_LIVE.api  (Cloudflare Pages function + D1) - shared live
//   exported folder      data/reviews.js snapshot + this browser; leaves as a JSON file
(function () {
  const main = document.querySelector("main.sheet, main.rvpage");
  if (!main) return;
  const LIST = main.classList.contains("rvpage");
  const STATIC = !!window.GHDE_STATIC;
  const LIVE = STATIC && !!(window.GHDE_LIVE && window.GHDE_LIVE.api) && /^https?:$/.test(location.protocol);
  const project = main.dataset.project;
  const $ = (sel, root) => (root || document).querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const now = () => new Date().toISOString().slice(0, 19) + "Z";
  // the per-model comment button (a speech bubble), told apart from the header's コメント一覧 page link
  const BUBBLE = '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3h12v8H7l-3 3v-3H2z"/></svg>';
  const uid = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
  const fmtT = (s) => {
    const d = new Date(s);
    if (!s || isNaN(d)) return (s || "").replace("T", " ").slice(0, 16);
    const p = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  };
  const ls = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } },
  };

  function say(msg, isErr) {
    const t = document.getElementById("toast");
    if (!t) return alert(msg);
    t.textContent = msg;
    t.classList.toggle("err", !!isErr);
    t.classList.add("show");
    clearTimeout(say.t);
    say.t = setTimeout(() => t.classList.remove("show"), isErr ? 7000 : 3500);
  }

  async function postJson(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let d;
    try { d = await r.json(); } catch (e) { d = { ok: false, error: "HTTP " + r.status }; }
    if (!d.ok) throw new Error(d.error || "HTTP " + r.status);
    return d;
  }

  // ------------------------------------------------------------------ storage backends
  const api = (a) => "/api/p/" + encodeURIComponent(project) + "/reviews" + (a ? "/" + a : "");
  const cloudWarn = (d) => {
    if (d.cloud_error) say("ローカルには保存しましたが、公開ページへの共有に失敗しました（次回の読み込みで再送）: " + d.cloud_error, true);
    return d;
  };
  const server = {
    kind: "server",
    async load() {
      const r = await fetch(api(""));
      if (!r.ok) throw new Error("レビューを読み込めません (HTTP " + r.status + ")");
      const d = await r.json();
      if (d.cloud_error) say("公開サイトとの同期に失敗しました: " + d.cloud_error, true);
      return d;
    },
    comment: (data) => postJson(api("comment"), data).then(cloudWarn),
    rating: (data) => postJson(api("rating"), data).then(cloudWarn),
    criteria: (list) => postJson(api("criteria"), { criteria: list }),
    importFile: (payload) => postJson(api("import"), { payload }).then(cloudWarn),
    isMine: () => true,
  };

  const embedded = window.GHDE_REVIEWS || { criteria: [], comments: [], ratings: [] };

  // exported folder: snapshot + this browser's own entries (sent back as a file)
  const KEY = "ghde.review." + project;
  const local = {
    kind: "local",
    mine() { return ls.get(KEY, { comments: [], ratings: [] }); },
    keep(m) { if (!ls.set(KEY, m)) throw new Error("このブラウザでは保存できません（プライベートモードなど）"); },
    async load() {
      const m = this.mine(), b = embedded;
      const baseIds = new Set(b.comments.map((c) => c.id));
      const key = (r) => r.model + "\u0000" + r.criterion + "\u0000" + r.author;
      const mineKeys = new Set(m.ratings.map(key));
      return {
        criteria: b.criteria,
        comments: b.comments.concat(m.comments.filter((c) => !baseIds.has(c.id)).map((c) => ({ ...c, _local: true }))),
        ratings: b.ratings.filter((r) => !mineKeys.has(key(r))).concat(m.ratings.filter((r) => r.score > 0)),
      };
    },
    async comment(data) {
      const m = this.mine();
      if (data.id) {
        const c = m.comments.find((x) => x.id === data.id);
        if (!c) throw new Error("このブラウザで書いたコメントだけ変更できます");
        if (data.delete) m.comments.splice(m.comments.indexOf(c), 1);
        else Object.assign(c, "text" in data ? { text: data.text } : {}, "resolved" in data ? { resolved: !!data.resolved } : {},
                           "criterion" in data ? { criterion: data.criterion || null } : {}, { updated: now() });
      } else {
        if (!(data.text || "").trim()) throw new Error("コメントを入力してください");
        m.comments.push({ id: uid(), model: data.model, target: data.target, criterion: data.criterion || null,
                          text: data.text.trim(), author: data.author, created: now(), updated: now(), resolved: false });
      }
      this.keep(m);
    },
    async rating(data) {
      const m = this.mine();
      m.ratings = m.ratings.filter((r) => !(r.model === data.model && r.criterion === data.criterion && r.author === data.author));
      m.ratings.push({ model: data.model, criterion: data.criterion, author: data.author, score: data.score || 0, updated: now() });
      this.keep(m);
    },
    isMine: (c) => !!c._local,
    pending() { const m = this.mine(); return m.comments.length + m.ratings.filter((r) => r.score > 0).length; },
    exportFile() {
      const m = this.mine();
      const payload = { format: "ghde-review", version: 1, project, exported: now(), reviewer: reviewer(),
                        comments: m.comments, ratings: m.ratings.filter((r) => r.score > 0) };
      const blob = new Blob([JSON.stringify(payload, null, 1)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "review_" + project + "_" + (reviewer() || "anonymous") + ".json";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      return payload.comments.length + payload.ratings.length;
    },
  };

  // published site: shared live through the site's own API (Cloudflare Pages function + D1).
  // A comment can be edited / deleted from the browser that wrote it (it keeps the comment's edit key).
  const live = {
    kind: "live",
    keysKey: "ghde.review.keys." + project,
    keys() { return ls.get(this.keysKey, {}); },
    async load() {
      const r = await fetch(window.GHDE_LIVE.api, { cache: "no-store" });
      if (!r.ok) throw new Error("共有コメントを読み込めません (HTTP " + r.status + ")");
      const d = await r.json();
      if (!d.ok) throw new Error(d.error || "共有コメントを読み込めません");
      return { criteria: embedded.criteria, comments: d.comments, ratings: d.ratings };
    },
    async comment(data) {
      const keys = this.keys();
      if (data.id) {
        if (!keys[data.id]) throw new Error("このブラウザで書いたコメントだけ変更できます");
        await postJson(window.GHDE_LIVE.api + "/comment", { ...data, edit_key: keys[data.id] });
        if (data.delete) { delete keys[data.id]; ls.set(this.keysKey, keys); }
        return;
      }
      const key = uid();
      const d = await postJson(window.GHDE_LIVE.api + "/comment", { ...data, edit_key: key });
      keys[d.result.id] = key;
      ls.set(this.keysKey, keys);
    },
    rating(data) {   // one key per browser: the worker lets only its owner change a rating
      let key = ls.get("ghde.review.raterKey", "");
      if (!key) { key = uid(); ls.set("ghde.review.raterKey", key); }
      return postJson(window.GHDE_LIVE.api + "/rating", { ...data, edit_key: key });
    },
    isMine(c) { return !!this.keys()[c.id]; },
  };

  let store = !STATIC ? server : LIVE ? live : local;

  // ------------------------------------------------------------------ state
  let doc = { criteria: [], comments: [], ratings: [] };
  const reviewer = () => (ls.get("ghde.reviewer", "") || "").trim();
  const enabled = () => doc.criteria.filter((c) => c.enabled);
  const critLabel = (id) => (doc.criteria.find((c) => c.id === id) || {}).label || "";

  function summarize(model) {
    // keyed by r.criterion, which anyone can write on the published site: no prototype, so "__proto__" is just a key
    const out = { open: 0, all: 0, ratings: Object.create(null), mine: Object.create(null) };
    for (const c of doc.comments) if (c.model === model) { out.all++; if (!c.resolved) out.open++; }
    const me = reviewer();
    for (const r of doc.ratings) {
      if (r.model !== model) continue;
      const s = out.ratings[r.criterion] || (out.ratings[r.criterion] = { sum: 0, n: 0, by: [] });
      s.sum += r.score; s.n++;
      s.by.push({ author: r.author, score: r.score });
      if (r.author === me) out.mine[r.criterion] = r.score;
    }
    return out;
  }

  function needName() {
    if (reviewer()) return false;
    askName(true);
    return true;
  }

  function setName(name) {
    ls.set("ghde.reviewer", name);
    const n = $("#rvName");
    if (n) n.value = name;
    renderAll();
  }

  // First visit: ask for the name shown on ratings / comments. Names already used in this project are
  // offered as buttons, so the same person keeps the same spelling (one name = one reviewer).
  function askName(fromAction) {
    if (document.querySelector("dialog.rvwho-dlg")) return;
    const known = [...new Set(doc.ratings.map((r) => r.author).concat(doc.comments.map((c) => c.author)))]
      .filter((a) => a && a !== "匿名").sort((a, b) => a.localeCompare(b, "ja"));
    const dlg = document.createElement("dialog");
    dlg.className = "rvdialog rvwho-dlg";
    dlg.innerHTML = '<form method="dialog">' +
      "<h3>お名前を入力してください</h3>" +
      '<p class="rvnote">評価（★）とコメントに、この名前が表示されます。あとから画面上部の「評価者」で変更できます。</p>' +
      '<p><input name="name" maxlength="60" required autocomplete="nickname" placeholder="例：山田（班名や学籍番号でも可）"></p>' +
      (known.length ? '<p class="rvnote">これまでに参加した人（自分の名前なら選んでください）</p><p class="rvknown">' +
        known.map((a) => '<button type="button" class="btn sm" data-name="' + esc(a) + '">' + esc(a) + "</button>").join("") + "</p>" : "") +
      '<div class="rvdlgfoot">' + (fromAction ? "" : '<button value="view" class="btn" formnovalidate>名前なしで閲覧だけする</button>') +
      '<span class="spacer"></span><button value="ok" class="btn primary">はじめる</button></div></form>';
    document.body.appendChild(dlg);
    const input = dlg.querySelector("input[name=name]");
    dlg.addEventListener("click", (e) => {
      const b = e.target.closest("[data-name]");
      if (b) { input.value = b.dataset.name; input.focus(); }
    });
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); if (fromAction) dlg.remove(); });   // Esc: only after an action
    // the form's submit event, not the dialog's "close" (some embedded browsers never fire it)
    dlg.querySelector("form").addEventListener("submit", (e) => {
      e.preventDefault();
      const choice = e.submitter && e.submitter.value, name = input.value.trim();
      if (choice === "ok") {
        if (!name) return input.focus();
        setName(name);
        say("「" + name + "」として評価・コメントできます");
      } else if (choice === "view") {
        try { sessionStorage.setItem("ghde.viewonly", "1"); } catch (err) { /* storage unavailable */ }
      }
      dlg.remove();
    });
    dlg.showModal();
    input.focus();
  }

  let renderAll = () => {};
  async function refresh(quiet) {
    try {
      doc = await store.load();
    } catch (e) {
      if (store === live) {   // the site's API is not there (not deployed yet): fall back to the browser
        store = local;
        say("共有コメントの API に接続できないため、このブラウザに保存します（" + e.message + "）", true);
        return refresh(quiet);
      }
      if (!quiet) say(e.message, true);
      return;
    }
    renderAll();
  }
  // others' comments show up without reloading (not while typing)
  setInterval(() => {
    if (document.hidden || store === local) return;
    const ta = document.activeElement;
    if (ta && (ta.tagName === "TEXTAREA" || ta.tagName === "INPUT") && ta.value) return;
    if (document.querySelector("dialog[open]")) return;
    refresh(true);
  }, 30000);

  async function rate(model, crit, score) {
    if (needName()) return;
    const mine = summarize(model).mine[crit] || 0;
    try {
      await store.rating({ model, criterion: crit, author: reviewer(), score: mine === score ? 0 : score });
      await refresh();
    } catch (err) { say(err.message, true); }
  }

  // who wrote comments on a model, e.g. "鵜川 2件 · 佐藤 1件"
  function commenters(model) {
    const n = {};
    for (const c of doc.comments) if (c.model === model) n[c.author] = (n[c.author] || 0) + 1;
    return Object.entries(n).sort((a, b) => b[1] - a[1]).map(([a, k]) => a + " " + k + "件").join(" · ");
  }

  // who gave which score, e.g. "鵜川 ★4 · 佐藤 ★3"
  const raters = (avg) => avg ? avg.by.slice().sort((a, b) => b.score - a.score || a.author.localeCompare(b.author))
    .map((r) => r.author + " ★" + r.score).join(" · ") : "";

  // The stars show the average of everyone's ratings (partly filled), the same value as the number next
  // to them; clicking a star sets your own rating, shown separately ("自分 ★4").
  function stars(model, crit, mine, avg, detail) {
    const mean = avg ? avg.sum / avg.n : 0;
    const who = raters(avg);
    let h = '<span class="rvstars" data-model="' + esc(model) + '" data-crit="' + esc(crit.id) + '" role="group" aria-label="' +
            esc(crit.label) + " の評価" + (avg ? "（平均 " + mean.toFixed(1) + "）" : "") + '"' + (who ? ' title="' + esc(who) + '"' : "") + ">";
    for (let i = 1; i <= 5; i++) {
      const fill = Math.max(0, Math.min(1, mean - (i - 1)));
      h += '<button type="button" class="rvstar" style="--f:' + fill.toFixed(2) + '" data-score="' + i + '" title="' +
           (mine === i ? "自分の評価（" + i + "）を取り消す" : "自分の評価を " + i + " にする") + '">★</button>';
    }
    h += '</span><span class="rvavg"' + (who ? ' title="' + esc(who) + '"' : "") + ">" +
         (avg ? mean.toFixed(1) + " <small>(" + avg.n + "人)</small>" : "–") + "</span>" +
         '<span class="rvmine">' + (mine ? "自分 ★" + mine : "") + "</span>";
    if (detail) h += '<span class="rvwho-list">' + (who ? esc(who) : "まだ評価はありません") + "</span>";
    return h;
  }

  // ------------------------------------------------------------------ toolbar (both pages)
  const tools = $(".sheettools") || $(".rvtools");
  const bar = document.createElement("div");
  bar.className = "reviewbar";
  bar.innerHTML =
    '<label class="field" title="評価・コメントに付く名前（このブラウザに記憶）">評価者 <input id="rvName" class="rvname" maxlength="60" placeholder="名前"></label>' +
    (STATIC
      ? '<button class="btn" id="rvSendPending" type="button" hidden>未送信のレビューを共有する</button>' +
        '<button class="btn" id="rvExport" type="button" hidden title="このブラウザで付けた評価・コメントを JSON ファイルに保存します。作成者に送ると取り込んでもらえます">レビューを書き出す</button>' +
        '<span class="rvmode" id="rvMode"></span>'
      : (LIST ? "" : '<button class="btn" id="rvCriteria" type="button" title="評価軸（意匠・構造・環境…）の追加・名前変更・表示切替">評価軸</button>') +
        '<label class="btn" title="共有ページから書き出されたレビュー（JSON）を取り込みます">レビューを取り込む<input id="rvImport" type="file" accept=".json,application/json" multiple hidden></label>' +
        '<a class="btn" href="' + api("export") + '" title="このプロジェクトの全レビューを JSON で保存">レビューを保存</a>');
  tools.appendChild(bar);
  const fileMenu = $("#sheetMoreReviews");  // contact sheet: review files go to the "その他" menu
  if (fileMenu) bar.querySelectorAll("label.btn, a.btn").forEach((el) => fileMenu.before(el));
  const nameIn = $("#rvName");
  nameIn.value = reviewer();
  nameIn.addEventListener("change", () => { ls.set("ghde.reviewer", nameIn.value.trim()); renderAll(); });

  function renderModeBar() {
    if (!STATIC) return;
    const m = $("#rvMode");
    m.textContent = store === live ? "コメントは全員と共有されます" : "コメントはこのブラウザに保存されます";
    m.title = store === live ? "公開サイトの共有コメントに直接書き込みます" : "［レビューを書き出す］でファイルにして作成者に送ってください";
    $("#rvExport").hidden = store !== local;
    const n = local.pending();
    const send = $("#rvSendPending");
    send.hidden = !(store === live && n);
    send.textContent = "このブラウザの未送信レビュー " + n + " 件を共有する";
  }

  if (STATIC) {
    $("#rvExport").addEventListener("click", () => {
      if (needName()) return;
      const n = local.exportFile();
      say(n ? "書き出しました（" + n + " 件）。このファイルを作成者に送ってください" : "このブラウザで付けた評価・コメントはまだありません");
    });
    $("#rvSendPending").addEventListener("click", async () => {
      const m = local.mine();
      let sent = 0;
      try {
        // drop each one once sent: a failure part-way (write limit) must not post the same comment twice on retry
        for (const c of [...m.comments]) {
          await live.comment({ model: c.model, target: c.target, criterion: c.criterion, text: c.text, author: c.author });
          m.comments.shift();
          local.keep(m);
          sent++;
        }
        for (const r of m.ratings.filter((r) => r.score > 0)) { await live.rating(r); sent++; }
        local.keep({ comments: [], ratings: [] });
        say("共有しました（" + sent + " 件）");
      } catch (err) {
        say("共有に失敗しました（" + sent + " 件まで送信）: " + err.message, true);
      }
      refresh();
    });
  } else {
    $("#rvImport").addEventListener("change", async (e) => {
      const total = { comments: 0, ratings: 0, skipped: 0 };
      for (const f of e.target.files) {
        try {
          const d = await store.importFile(JSON.parse(await f.text()));
          for (const k in total) total[k] += d.result[k] || 0;
        } catch (err) {
          say(f.name + ": " + err.message, true);
          e.target.value = "";
          return;
        }
      }
      e.target.value = "";
      say("取り込みました: コメント " + total.comments + " 件追加、評価 " + total.ratings + " 件" +
          (total.skipped ? "（不正な " + total.skipped + " 件は無視）" : ""));
      refresh();
    });
    if (!LIST) $("#rvCriteria").addEventListener("click", openCriteria);
  }

  // ------------------------------------------------------------------ images of a model
  // sheet: the card's image cells; list page: window.GHDE_MODELS = [{id, views: [{key, label, src}]}]
  const modelInfo = LIST ? new Map((window.GHDE_MODELS || []).map((m) => [m.id, m])) : null;
  function viewsOf(model) {
    if (LIST) return (modelInfo.get(model) || { views: [] }).views;
    const card = document.getElementById(model);
    // captured images only: a 3D cell's still changes with the camera, so pins would not stay put
    return card ? [...card.querySelectorAll(".cell[data-view]:not(.cell3d) img")].map((img) => {
      const cell = img.closest(".cell");
      return { key: cell.dataset.view, label: cell.querySelector(".tag")?.textContent || cell.dataset.view, src: img.src };
    }) : [];
  }
  const targetLabel = (t, views) => {
    if (!t || t.kind === "model") return "案全体";
    const v = views.find((x) => x.key === t.view);
    return (v ? v.label : t.view) + (t.kind === "pin" ? " のピン" : "");
  };

  async function commentAction(act, id) {
    const c = doc.comments.find((x) => x.id === id);
    if (!c) return;
    try {
      if (act === "delete") {
        if (!confirm("このコメントを削除しますか？")) return;
        await store.comment({ id, delete: true });
      } else if (act === "resolve") {
        await store.comment({ id, resolved: !c.resolved });
      } else {
        const text = prompt("コメントを編集", c.text);
        if (text === null || !text.trim()) return;
        await store.comment({ id, text: text.trim() });
      }
      await refresh();
    } catch (err) { say(err.message, true); }
  }

  if (LIST) initList(); else initSheet();
  refresh().then(() => {
    let viewOnly = false;
    try { viewOnly = sessionStorage.getItem("ghde.viewonly") === "1"; } catch (e) { /* storage unavailable */ }
    if (!reviewer() && !viewOnly) askName(false);
  });

  // ================================================================== contact sheet
  function initSheet() {
    // ratings / comments become options of the sheet's own sort select (sheet.js sorts and filters the rows)
    const sheet = window.ghdeSheet;
    const group = document.createElement("optgroup");
    group.label = "評価";
    if (sheet) sheet.sortSelect.appendChild(group);
    function renderSortOptions() {
      if (!sheet) return;
      const sel = sheet.sortSelect, cur = sel.value;
      group.innerHTML = enabled().map((c) => '<option value="avg:' + esc(c.id) + '">★' + esc(c.label) + " 高い順</option>").join("") +
        '<option value="comments">コメントが多い順</option>';
      sel.value = [...sel.options].some((o) => o.value === cur) ? cur : sheet.wanted(); // a remembered rating sort, once its axis exists
    }
    if (sheet) sheet.addScore((card, v) => {
      if (!v.startsWith("avg:") && v !== "comments") return undefined;
      const s = summarize(card.id);
      if (v === "comments") return s.all;
      const r = s.ratings[v.slice(4)];
      return r ? r.sum / r.n : -Infinity;
    });
    const sortCards = () => { if (sheet) sheet.refresh(); };
    const cards = [...main.querySelectorAll(".mcard")];

    function renderCards() {
      for (const card of cards) {
        let box = card.querySelector(".rvcard");
        if (!box) {
          box = document.createElement("div");
          box.className = "rvcard";
          const facts = card.querySelector(".facts");
          facts.parentNode.insertBefore(box, facts.nextSibling);
        }
        const s = summarize(card.id);
        box.innerHTML = '<div class="rvrows">' + enabled().map((c) =>
          '<div class="rvrow"><span class="rvlabel" title="' + esc(c.description || "") + '">' + esc(c.label) + "</span>" +
          stars(card.id, c, s.mine[c.id] || 0, s.ratings[c.id]) + "</div>").join("") + "</div>" +
          '<button type="button" class="btn sm rvopen" data-model="' + esc(card.id) + '" title="この案のコメント欄を開く（読む・書く）' +
          (s.all ? "&#10;" + esc(commenters(card.id)) : "") + '">' + BUBBLE + "この案にコメント" +
          (s.all ? ' <b class="rvcount' + (s.open ? "" : " done") + '">' + (s.open || "✓") + "</b>" : "") + "</button>";
      }
    }

    main.addEventListener("click", (e) => {
      const star = e.target.closest(".rvstar");
      if (star) {
        e.stopPropagation();
        return rate(star.parentNode.dataset.model, star.parentNode.dataset.crit, +star.dataset.score);
      }
      const open = e.target.closest(".rvopen");
      if (open) openDrawer(open.dataset.model);
    });

    // ---- comment drawer
    const drawer = { model: null, view: "", pending: null, focus: null, el: document.createElement("aside") };
    drawer.el.className = "rvdrawer";
    drawer.el.hidden = true;
    drawer.el.setAttribute("aria-label", "コメント");
    document.body.appendChild(drawer.el);
    // the wheel over the drawer never scrolls the sheet behind it (CSS overscroll-behavior covers a drawer
    // that scrolls; this one also a short drawer, which the browser would pass straight to the page)
    drawer.el.addEventListener("wheel", (e) => {
      const down = e.deltaY > 0;
      for (let el = e.target; el && el !== drawer.el.parentNode; el = el.parentElement) {
        const canScroll = el.scrollHeight > el.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(el).overflowY);
        if (canScroll && (down ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0)) return; // it scrolls itself
      }
      e.preventDefault();
    }, { passive: false });

    function openDrawer(model, view) {
      drawer.model = model;
      drawer.view = view ?? drawer.view ?? "";
      if (drawer.view && !viewsOf(model).some((v) => v.key === drawer.view)) drawer.view = "";
      drawer.pending = null;
      drawer.focus = null;
      if (drawer.el.hidden) drawer.opener = document.activeElement; // keyboard focus returns here on close
      drawer.el.hidden = false;
      document.body.classList.add("rv-open");
      renderDrawer();
      drawer.el.querySelector(".rvclose").focus();
    }
    function closeDrawer() {
      drawer.el.hidden = true;
      drawer.model = null;
      document.body.classList.remove("rv-open");
      if (drawer.opener && drawer.opener.isConnected) drawer.opener.focus();
      drawer.opener = null;
    }
    addEventListener("keydown", (e) => { if (e.key === "Escape" && drawer.model) closeDrawer(); });
    // another model selected on the sheet (click, arrow keys): an open drawer switches to it, keeping the view
    // tab and any draft, without taking the keyboard focus
    document.addEventListener("ghde:select", (e) => {
      if (!drawer.model || drawer.model === e.detail) return;
      drawer.model = e.detail;
      if (drawer.view && !viewsOf(e.detail).some((v) => v.key === drawer.view)) drawer.view = "";
      drawer.pending = null;
      drawer.focus = null;
      renderDrawer();
      drawer.el.scrollTop = 0;
    });
    // the comment list page links here with #M000001:view:commentId
    const m = location.hash.match(/^#([^:]+)(?::([^:]*))?(?::(.+))?$/);

    const sameTarget = (c, view) => {
      const t = c.target || { kind: "model" };
      return view ? t.view === view.key : t.kind === "model";
    };

    function renderDrawer() {
      const model = drawer.model, views = viewsOf(model), view = views.find((v) => v.key === drawer.view);
      const list = doc.comments.filter((c) => c.model === model)
        .sort((a, b) => new Date(a.created) - new Date(b.created));
      const pins = view ? list.filter((c) => c.target && c.target.kind === "pin" && c.target.view === view.key) : [];
      const pinNo = new Map(pins.map((c, i) => [c.id, i + 1]));
      const critOpts = '<option value="">（評価軸なし）</option>' + enabled().map((c) => '<option value="' + esc(c.id) + '">' + esc(c.label) + "</option>").join("");
      const s = summarize(model);
      const el = drawer.el;
      el.innerHTML =
        '<header class="rvhead"><h3>' + esc(model) + " のレビュー</h3>" +
        '<button type="button" class="btn sm rvclose" title="閉じる (Esc)" aria-label="閉じる">✕</button></header>' +
        '<div class="rvsum">' + (enabled().map((c) => '<div class="rvrow"><span class="rvlabel">' + esc(c.label) + "</span>" +
          stars(model, c, s.mine[c.id] || 0, s.ratings[c.id], true) + "</div>").join("") || '<p class="rvnote">有効な評価軸がありません</p>') + "</div>" +
        '<nav class="seg rvtabs">' + '<button type="button" data-view="" class="' + (view ? "" : "on") + '">案全体</button>' +
          views.map((v) => '<button type="button" data-view="' + esc(v.key) + '" class="' + (view && view.key === v.key ? "on" : "") + '">' + esc(v.label) + "</button>").join("") + "</nav>" +
        (view
          ? '<div class="rvstagewrap"><div class="rvstage"><img src="' + esc(view.src) + '" alt="' + esc(model + " " + view.label) + '" draggable="false">' +
            pins.map((c) => '<span class="rvpin' + (c.resolved ? " resolved" : "") + (drawer.focus === c.id ? " focus" : "") + '" data-id="' + esc(c.id) +
              '" style="left:' + c.target.x * 100 + "%;top:" + c.target.y * 100 + '%" title="' + esc(c.author + ": " + c.text) + '">' + pinNo.get(c.id) +
              '<small class="rvpinwho">' + esc(c.author.length > 8 ? c.author.slice(0, 8) + "…" : c.author) + "</small></span>").join("") +
            (drawer.pending ? '<span class="rvpin pending" style="left:' + drawer.pending.x * 100 + "%;top:" + drawer.pending.y * 100 + '%">+</span>' : "") +
            '</div><p class="rvnote">画像をクリックするとピンを置いてコメントできます' + (drawer.pending ? "（ピンの位置を変えるには別の場所をクリック）" : "") + "</p></div>"
          : '<p class="rvnote">案全体へのコメントです。画像にピンを置くには、上のタブで画像を選んでください。</p>') +
        '<form class="rvform">' +
          '<div class="rvformhead">' + (drawer.pending ? "ピン（" + esc(view.label) + "）へのコメント <button type=\"button\" class=\"btn sm rvunpin\">ピンを外す</button>"
            : view ? esc(view.label) + " へのコメント" : "案全体へのコメント") + "</div>" +
          '<textarea name="text" rows="3" maxlength="4000" placeholder="コメントを入力（Ctrl+Enter で送信）" required></textarea>' +
          '<div class="rvformfoot"><select name="criterion" title="どの評価軸についてのコメントか">' + critOpts + "</select>" +
          '<button type="submit" class="btn primary sm">送信</button></div></form>' +
        '<div class="rvfilter"><label><input type="checkbox" id="rvOnlyHere"' + (drawer.onlyHere ? " checked" : "") + "> この表示のコメントだけ</label>" +
          '<label><input type="checkbox" id="rvHideDone"' + (drawer.hideDone ? " checked" : "") + "> 解決済みを隠す</label></div>" +
        '<ol class="rvlist">' + list.filter((c) => (!drawer.onlyHere || sameTarget(c, view)) && (!drawer.hideDone || !c.resolved)).map((c) =>
          commentItem(c, views, pinNo.get(c.id), drawer.focus === c.id)).join("") + "</ol>" +
        (list.length ? "" : '<p class="rvnote">まだコメントはありません</p>') +
        (store === local ? '<p class="rvnote">このページのコメントはこのブラウザに保存されます。上の［レビューを書き出す］でファイルにして作成者に送ってください。</p>' : "");
      const ta = el.querySelector("textarea");
      if (drawer.draft) ta.value = drawer.draft;
      ta.addEventListener("input", () => (drawer.draft = ta.value));
      ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) el.querySelector(".rvform").requestSubmit(); });
      if (drawer.pending) ta.focus();
      const sel = el.querySelector("select[name=criterion]");
      if (drawer.crit) sel.value = drawer.crit;
      sel.addEventListener("change", () => (drawer.crit = sel.value));
    }

    drawer.el.addEventListener("click", async (e) => {
      const t = e.target;
      if (t.closest(".rvclose")) return closeDrawer();
      const tab = t.closest(".rvtabs button");
      if (tab) { drawer.view = tab.dataset.view; drawer.pending = null; return renderDrawer(); }
      if (t.closest(".rvunpin")) { drawer.pending = null; return renderDrawer(); }
      const pin = t.closest(".rvpin[data-id]");
      if (pin) {
        drawer.focus = pin.dataset.id;
        renderDrawer();
        drawer.el.querySelector('.rvitem[data-id="' + CSS.escape(pin.dataset.id) + '"]')?.scrollIntoView({ block: "nearest" });
        return;
      }
      const stage = t.closest(".rvstage");
      if (stage) {
        const r = stage.querySelector("img").getBoundingClientRect();
        const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
        if (x < 0 || x > 1 || y < 0 || y > 1) return;
        drawer.pending = { x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000 };
        return renderDrawer();
      }
      const tgt = t.closest(".rvtarget");
      if (tgt) {
        drawer.view = tgt.dataset.view;
        drawer.focus = tgt.closest(".rvitem").dataset.id;
        drawer.pending = null;
        return renderDrawer();
      }
      const star = t.closest(".rvstar");
      if (star) return rate(star.parentNode.dataset.model, star.parentNode.dataset.crit, +star.dataset.score);
      const act = t.closest("[data-act]");
      if (act) commentAction(act.dataset.act, act.closest(".rvitem").dataset.id);
    });

    drawer.el.addEventListener("change", (e) => {
      if (e.target.id === "rvOnlyHere") { drawer.onlyHere = e.target.checked; renderDrawer(); }
      if (e.target.id === "rvHideDone") { drawer.hideDone = e.target.checked; renderDrawer(); }
    });

    drawer.el.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (needName()) return;
      const f = e.target, text = f.text.value.trim();
      if (!text) return;
      const target = drawer.pending ? { kind: "pin", view: drawer.view, x: drawer.pending.x, y: drawer.pending.y }
        : drawer.view ? { kind: "image", view: drawer.view } : { kind: "model" };
      const btn = f.querySelector("[type=submit]");
      btn.disabled = true;
      try {
        await store.comment({ model: drawer.model, target, criterion: f.criterion.value || null, text, author: reviewer() });
        drawer.pending = null;
        drawer.draft = "";
        await refresh();
      } catch (err) {
        say(err.message, true);
        btn.disabled = false;
      }
    });

    let first = true;
    renderAll = () => {
      renderCards();
      if (drawer.model) renderDrawer();
      renderSortOptions();
      sortCards();
      renderModeBar();
      if (first && m && document.getElementById(m[1])) {   // opened from the comment list
        first = false;
        openDrawer(m[1], decodeURIComponent(m[2] || ""));
        drawer.focus = m[3] ? decodeURIComponent(m[3]) : null;
        renderDrawer();
        document.getElementById(m[1]).scrollIntoView({ block: "start" });
        if (drawer.focus) drawer.el.querySelector('.rvitem[data-id="' + CSS.escape(drawer.focus) + '"]')?.scrollIntoView({ block: "nearest" });
      }
      first = false;
    };
  }

  function commentItem(c, views, pinNo, focus) {
    const mine = store.isMine(c);
    return '<li class="rvitem' + (c.resolved ? " resolved" : "") + (focus ? " focus" : "") + '" data-id="' + esc(c.id) + '">' +
      '<div class="rvmeta">' + (pinNo ? '<span class="rvpin static">' + pinNo + "</span>" : "") +
      '<button type="button" class="rvtarget" data-view="' + esc((c.target && c.target.view) || "") + '">' + esc(targetLabel(c.target, views)) + "</button>" +
      (c.criterion ? '<span class="chip">' + esc(critLabel(c.criterion) || c.criterion) + "</span>" : "") +
      (c.resolved ? '<span class="chip ok">解決済み</span>' : "") +
      '<span class="rvwho"><b class="rvauthor">' + esc(c.author) + "</b> · " + esc(fmtT(c.created)) + (c._local ? " · <b>未送信</b>" : "") + "</span></div>" +
      '<p class="rvtext">' + esc(c.text) + "</p>" +
      (mine ? '<div class="rvacts"><button type="button" class="btn sm" data-act="resolve">' + (c.resolved ? "未解決に戻す" : "解決") + "</button>" +
              '<button type="button" class="btn sm" data-act="edit">編集</button><button type="button" class="btn sm danger" data-act="delete">削除</button></div>' : "") +
      "</li>";
  }

  // ================================================================== comment list page
  function initList() {
    const f = { model: "", crit: "", author: "", state: "open", kind: "", q: "", sort: "new" };
    const sheetUrl = main.dataset.sheet || "index.html";
    const box = $("#rvListFilters"), ratingBox = $("#rvRatings"), listBox = $("#rvComments");
    const models = (window.GHDE_MODELS || []).map((m) => m.id);
    let ratingSort = { key: "", dir: -1 };

    function options(sel, values, all) {
      const cur = sel.value;
      sel.innerHTML = '<option value="">' + all + "</option>" + values.map(([v, l]) => '<option value="' + esc(v) + '">' + esc(l) + "</option>").join("");
      sel.value = values.some(([v]) => v === cur) ? cur : "";
    }

    box.innerHTML =
      '<label class="field">案 <select data-f="model"></select></label>' +
      '<label class="field">評価軸 <select data-f="crit"></select></label>' +
      '<label class="field">評価者 <select data-f="author"></select></label>' +
      '<label class="field">状態 <select data-f="state"><option value="open">未解決</option><option value="done">解決済み</option><option value="">すべて</option></select></label>' +
      '<label class="field">対象 <select data-f="kind"><option value="">すべて</option><option value="model">案全体</option><option value="image">画像</option><option value="pin">ピン</option></select></label>' +
      '<label class="field">検索 <input data-f="q" type="search" placeholder="本文・名前"></label>' +
      '<label class="field">並び <select data-f="sort"><option value="new">新しい順</option><option value="old">古い順</option><option value="model">案の順</option></select></label>' +
      '<button type="button" class="btn" id="rvCsv">CSV で保存</button>';
    box.addEventListener("input", (e) => { const k = e.target.dataset.f; if (k) { f[k] = e.target.value; renderList(); } });
    box.querySelector("[data-f=state]").value = f.state;

    function filtered() {
      const q = f.q.trim().toLowerCase();
      return doc.comments.filter((c) =>
        (!f.model || c.model === f.model) && (!f.crit || (f.crit === "_none" ? !c.criterion : c.criterion === f.crit)) &&
        (!f.author || c.author === f.author) && (!f.state || (f.state === "done") === !!c.resolved) &&
        (!f.kind || ((c.target && c.target.kind) || "model") === f.kind) &&
        (!q || (c.text + " " + c.author).toLowerCase().includes(q)))
        .sort((a, b) => f.sort === "old" ? new Date(a.created) - new Date(b.created)
          : f.sort === "model" ? a.model.localeCompare(b.model) || new Date(a.created) - new Date(b.created)
          : new Date(b.created) - new Date(a.created));
    }

    function thumb(c) {
      const views = viewsOf(c.model), t = c.target || { kind: "model" };
      const v = t.view ? views.find((x) => x.key === t.view) : views[0];
      if (!v) return '<div class="rvthumb empty">画像なし</div>';
      return '<div class="rvthumb"><img loading="lazy" src="' + esc(v.src) + '" alt="">' +
        (t.kind === "pin" ? '<span class="rvdot" style="left:' + t.x * 100 + "%;top:" + t.y * 100 + '%"></span>' : "") + "</div>";
    }

    function renderList() {
      paneHome();
      const items = filtered();
      const open = doc.comments.filter((c) => !c.resolved).length;
      $("#rvCount").textContent = items.length + " 件を表示";
      $("#rvTabN").textContent = doc.comments.length;
      const people = new Set(doc.comments.map((c) => c.author).concat(doc.ratings.map((r) => r.author)).filter(Boolean)).size;
      $("#rvSummary").innerHTML = '<span class="chip">コメント ' + doc.comments.length + " 件</span>" +
        '<span class="chip' + (open ? " warn" : "") + '">未解決 ' + open + " 件</span>" +
        '<span class="chip">評価 ' + doc.ratings.length + " 件</span>" + '<span class="chip">評価者 ' + people + " 人</span>";
      listBox.innerHTML = items.length ? items.map((c) => {
        const views = viewsOf(c.model);
        const link = sheetUrl + "#" + encodeURIComponent(c.model) + ":" + encodeURIComponent((c.target && c.target.view) || "") + ":" + encodeURIComponent(c.id);
        return '<li class="rvrowitem' + (c.resolved ? " resolved" : "") + (c.model === selected ? " cur" : "") +
          '" data-id="' + esc(c.id) + '" data-model="' + esc(c.model) + '">' + thumb(c) +
          '<div class="rvbody"><div class="rvmeta"><a class="rvmodel" href="' + esc(link) + '" title="コンタクトシートで開く">' + esc(c.model) + "</a>" +
          '<span class="rvtargetlabel">' + esc(targetLabel(c.target, views)) + "</span>" +
          (c.criterion ? '<span class="chip">' + esc(critLabel(c.criterion) || c.criterion) + "</span>" : "") +
          (c.resolved ? '<span class="chip ok">解決済み</span>' : "") +
          '<span class="rvwho"><b class="rvauthor">' + esc(c.author) + "</b> · " + esc(fmtT(c.created)) + "</span></div>" +
          '<p class="rvtext">' + esc(c.text) + "</p>" +
          (store.isMine(c) ? '<div class="rvacts"><button type="button" class="btn sm" data-act="resolve">' + (c.resolved ? "未解決に戻す" : "解決") +
            '</button><button type="button" class="btn sm" data-act="edit">編集</button><button type="button" class="btn sm danger" data-act="delete">削除</button></div>' : "") +
          "</div></li>";
      }).join("") : '<li class="rvnote">条件に合うコメントはありません</li>';
      placePane();
    }

    function renderRatings() {
      paneHome();
      const crits = enabled();
      const rows = models.map((m) => {
        const s = summarize(m);
        return { id: m, s, avg: Object.fromEntries(crits.map((c) => [c.id, s.ratings[c.id] ? s.ratings[c.id].sum / s.ratings[c.id].n : null])) };
      });
      const k = ratingSort.key;
      if (k) rows.sort((a, b) => {
        const va = k === "comments" ? a.s.all : k === "open" ? a.s.open : a.avg[k] ?? -1;
        const vb = k === "comments" ? b.s.all : k === "open" ? b.s.open : b.avg[k] ?? -1;
        return (ratingSort.dir < 0 ? vb - va : va - vb) || a.id.localeCompare(b.id);
      });
      const th = (key, label) => '<th><button type="button" data-sort="' + esc(key) + '">' + esc(label) + (ratingSort.key === key ? (ratingSort.dir < 0 ? " ▼" : " ▲") : "") + "</button></th>";
      ratingBox.innerHTML = '<table class="rvtable"><thead><tr><th></th><th>案</th>' + crits.map((c) => th(c.id, "★" + c.label)).join("") +
        th("comments", "コメント") + th("open", "未解決") + "</tr></thead><tbody>" +
        rows.map((r) => { const v0 = viewsOf(r.id)[0]; return '<tr data-model="' + esc(r.id) + '"' + (r.id === selected ? ' class="cur"' : "") + ">" +
          '<td class="rvtthumb">' + (v0 ? '<img loading="lazy" src="' + esc(v0.src) + '" alt="">' : "") + "</td>" +
          '<td><a href="' + esc(sheetUrl + "#" + encodeURIComponent(r.id)) + '" title="コンタクトシートで開く">' + esc(r.id) + "</a></td>" +
          crits.map((c) => { const v = r.s.ratings[c.id]; return '<td class="num">' + (v ? (v.sum / v.n).toFixed(1) + " <small>(" + v.n + "人)</small>" +
            '<div class="rvby">' + esc(raters(v)) + "</div>" : "–") + "</td>"; }).join("") +
          '<td class="num">' + (r.s.all || "–") + '</td><td class="num">' + (r.s.open || "–") + "</td></tr>"; }).join("") + "</tbody></table>";
      placePane();
    }
    ratingBox.addEventListener("click", (e) => {
      const b = e.target.closest("[data-sort]");
      const tr = !b && !e.target.closest("a") && e.target.closest("tr[data-model]");
      if (tr) return pick(tr.dataset.model);
      if (!b) return;
      ratingSort = { key: b.dataset.sort, dir: ratingSort.key === b.dataset.sort ? -ratingSort.dir : -1 };
      renderRatings();
    });

    listBox.addEventListener("click", (e) => {
      if (e.target.closest("#dpane")) return; // the pane itself, when it sits under a row (narrow screens)
      const act = e.target.closest("[data-act]");
      if (act) return commentAction(act.dataset.act, act.closest(".rvrowitem").dataset.id);
      const row = !e.target.closest("a, button") && e.target.closest(".rvrowitem");
      if (row) pick(row.dataset.model);
    });

    // the selected model: shown in the detail pane (dpane.js), its rows marked here
    let selected = new URLSearchParams(location.search).get("m") || "";
    function pick(id) { if (window.ghdePane) window.ghdePane.show(id); }
    document.addEventListener("ghde:select", (e) => {
      selected = e.detail;
      main.querySelectorAll("[data-model]").forEach((el) => el.classList.toggle("cur", el.dataset.model === selected));
      placePane();
    });

    // narrow screens: the pane opens right under the selected row (as on the contact sheet); wide: its own column
    const pane = document.getElementById("dpane"), home = pane && pane.parentNode, narrow = matchMedia("(max-width: 900px)");
    function paneHome() { if (pane && pane.parentNode !== home) home.appendChild(pane); } // before a list is redrawn
    function placePane() {
      if (!pane) return;
      let spot = null;
      if (narrow.matches && selected) {
        if (!$("#rvTabComments").hidden) spot = listBox.querySelector(".rvrowitem.cur");
        else {
          const tr = ratingBox.querySelector("tr.cur");
          if (tr) {
            spot = tr.nextElementSibling && tr.nextElementSibling.classList.contains("rvpanerow") ? tr.nextElementSibling : null;
            if (!spot) { spot = document.createElement("tr"); spot.className = "rvpanerow"; spot.innerHTML = '<td colspan="99"></td>'; tr.after(spot); }
            spot = spot.firstChild;
          }
        }
      }
      if (spot) { if (pane.parentNode !== spot) spot.appendChild(pane); } else paneHome();
      ratingBox.querySelectorAll(".rvpanerow").forEach((r) => { if (!r.contains(pane)) r.remove(); });
    }
    narrow.addEventListener("change", placePane);

    // コメント / 評価の一覧: tabs, the choice kept per browser
    const tabs = [...main.querySelectorAll(".rvtabs [data-tab]")];
    function setTab(t) {
      tabs.forEach((b) => { const on = b.dataset.tab === t; b.classList.toggle("on", on); b.setAttribute("aria-selected", on); });
      $("#rvTabComments").hidden = t !== "comments";
      $("#rvTabRatings").hidden = t !== "ratings";
      ls.set("ghde.rvtab", t);
      placePane();
    }
    tabs.forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
    setTab(ls.get("ghde.rvtab", "comments") === "ratings" ? "ratings" : "comments");

    $("#rvCsv").addEventListener("click", () => {
      // visitors write these: a leading = + - @ (or tab/CR) would run as a formula in Excel, so prefix '
      const cell = (v) => { const s = String(v ?? ""); return '"' + (/^[=+\-@\t\r]/.test(s) ? "'" + s : s).replace(/"/g, '""') + '"'; };
      const head = ["案", "対象", "画像", "ピンX", "ピンY", "評価軸", "コメント", "評価者", "作成", "更新", "解決済み"];
      const lines = [head.map(cell).join(",")].concat(filtered().map((c) => {
        const t = c.target || { kind: "model" };
        return [c.model, { model: "案全体", image: "画像", pin: "ピン" }[t.kind], t.view || "", t.x ?? "", t.y ?? "", critLabel(c.criterion),
                c.text, c.author, fmtT(c.created), fmtT(c.updated), c.resolved ? "はい" : ""].map(cell).join(",");
      }));
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv" }));
      a.download = "comments_" + project + ".csv";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    });

    renderAll = () => {
      options(box.querySelector("[data-f=model]"), [...new Set(models.concat(doc.comments.map((c) => c.model)))].sort().map((m) => [m, m]), "すべて");
      options(box.querySelector("[data-f=crit]"), doc.criteria.map((c) => [c.id, c.label]).concat([["_none", "（評価軸なし）"]]), "すべて");
      options(box.querySelector("[data-f=author]"), [...new Set(doc.comments.map((c) => c.author))].sort().map((a) => [a, a]), "すべて");
      renderRatings();
      renderList();
      renderModeBar();
      if (!selected || !models.includes(selected)) selected = (filtered()[0] || {}).model || models[0] || "";
      if (selected && window.ghdePane && !window.ghdePane.current()) pick(selected); // the first time only
    };
  }

  // ================================================================== criteria editor (local UI)
  function openCriteria() {
    const dlg = document.createElement("dialog");
    dlg.className = "rvdialog";
    const row = (c) => '<tr><td><input type="checkbox" name="enabled"' + (c.enabled ? " checked" : "") + '></td>' +
      '<td><input name="label" value="' + esc(c.label) + '" maxlength="60" required></td>' +
      '<td><input name="group" value="' + esc(c.group || "") + '" maxlength="60" placeholder="意匠・構造など"></td>' +
      '<td><input name="description" value="' + esc(c.description || "") + '" maxlength="300"></td>' +
      '<td><input name="id" value="' + esc(c.id) + '" maxlength="40" pattern="[A-Za-z][A-Za-z0-9_\\-]*" required title="英字で始まる半角英数字（評価データの識別子。作成後は変えないでください）"></td>' +
      '<td><button type="button" class="btn sm" data-move="-1" title="上へ">↑</button><button type="button" class="btn sm" data-move="1" title="下へ">↓</button></td></tr>';
    dlg.innerHTML = '<form method="dialog"><h3>評価軸</h3>' +
      '<p class="rvnote">チェックした評価軸が各案に 5 段階評価として表示されます。外しても、付けた評価は消えません。</p>' +
      '<table class="rvcrit"><thead><tr><th>表示</th><th>名前</th><th>分類</th><th>説明</th><th>ID</th><th></th></tr></thead><tbody>' +
      doc.criteria.map(row).join("") + "</tbody></table>" +
      '<div class="rvdlgfoot"><button type="button" class="btn" data-add>評価軸を追加</button><span class="spacer"></span>' +
      // キャンセル is not a submit button: Enter in a field must press 保存 (the form's first submit button)
      '<button type="button" class="btn" data-cancel>キャンセル</button><button value="save" class="btn primary">保存</button></div></form>';
    document.body.appendChild(dlg);
    const body = dlg.querySelector("tbody");
    dlg.addEventListener("click", (e) => {
      if (e.target.closest("[data-cancel]")) return dlg.remove();
      if (e.target.closest("[data-add]")) {
        let n = 1;
        while (doc.criteria.some((c) => c.id === "custom" + n) || body.querySelector('input[name=id][value="custom' + n + '"]')) n++;
        body.insertAdjacentHTML("beforeend", row({ id: "custom" + n, label: "", group: "", description: "", enabled: true }));
        body.lastElementChild.querySelector("input[name=label]").focus();
      }
      const mv = e.target.closest("[data-move]");
      if (mv) {
        const tr = mv.closest("tr");
        if (mv.dataset.move === "-1" && tr.previousElementSibling) body.insertBefore(tr, tr.previousElementSibling);
        if (mv.dataset.move === "1" && tr.nextElementSibling) body.insertBefore(tr.nextElementSibling, tr);
      }
    });
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); dlg.remove(); });
    dlg.querySelector("form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (e.submitter && e.submitter.value === "save") {
        const list = [...body.querySelectorAll("tr")].map((tr) => ({
          id: tr.querySelector("[name=id]").value.trim(), label: tr.querySelector("[name=label]").value.trim(),
          group: tr.querySelector("[name=group]").value.trim(), description: tr.querySelector("[name=description]").value.trim(),
          enabled: tr.querySelector("[name=enabled]").checked }));
        try {
          await store.criteria(list);
          say("評価軸を保存しました");
          await refresh();
        } catch (err) {
          say(err.message, true);
        }
      }
      dlg.remove();
    });
    dlg.showModal();
  }
})();
