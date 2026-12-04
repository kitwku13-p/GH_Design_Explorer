// Contact sheet: a list of models (one row each, the views side by side) and a detail pane
// showing the selected model large. Click = select, double-click = apply to Rhino (app.js),
// ↑/↓ = previous / next model. The view shown large is remembered per browser.
(function () {
  const main = document.querySelector("main.sheet");
  const pane = document.getElementById("dpane");
  if (main && pane) {
    const store = {
      get: (k, d) => { try { return localStorage.getItem("ghde.sheet." + k) || d; } catch (e) { return d; } },
      set: (k, v) => { try { localStorage.setItem("ghde.sheet." + k, v); } catch (e) { /* storage unavailable */ } },
    };
    const tabs = [...pane.querySelectorAll("#dtabs [data-key]")];
    const keys = tabs.map((b) => b.dataset.key);
    const firstImage = keys.find((k) => k.startsWith("v:"));
    let view = store.get("hero", keys[0]);
    if (!keys.includes(view)) view = keys[0];
    const cards = () => [...main.querySelectorAll(".mcard")];
    let card = null;
    const home = pane.parentNode, narrow = matchMedia("(max-width: 900px)");
    const $ = (sel) => pane.querySelector(sel);

    // the header height, so the sticky pane starts below the sticky toolbar
    const bar = document.querySelector("header.bar");
    if (bar) new ResizeObserver(() => document.documentElement.style.setProperty("--hdr", bar.offsetHeight + "px")).observe(bar);

    // narrow screens: the pane opens right under the selected row; wide: in its own column
    function place() {
      if (narrow.matches && card) { if (card.nextElementSibling !== pane) card.after(pane); }
      else if (pane.parentNode !== home || pane.previousElementSibling !== main) main.after(pane);
    }
    narrow.addEventListener("change", place);
    new MutationObserver(place).observe(main, { childList: true }); // rows re-sorted

    // ---- sort / filter: in the browser, so the local sheet and the published one behave the same
    const all = cards();
    all.forEach((c, i) => (c.dataset.order = i));
    const sortSel = document.getElementById("sortSel");
    const fltKey = document.getElementById("fltKey"), fltMin = document.getElementById("fltMin"),
      fltMax = document.getElementById("fltMax"), fltRange = document.getElementById("fltRange");
    const shownCount = document.getElementById("shownCount");
    const pickOnly = document.getElementById("pickOnly");
    const scorers = []; // review.js: ratings / comments
    const valuesOf = (c) => c._values || (c._values = (() => {
      try { return JSON.parse((c.dataset.values || "{}").replace(/\bNaN\b|-?\bInfinity\b/g, "null")); } catch (e) { return {}; }
    })());
    // key "m:<metric>" / "p:<parameter>" -> number or null
    const valueOf = (c, key) => {
      const v = (valuesOf(c)[key[0]] || {})[key.slice(2)];
      return typeof v === "number" && isFinite(v) ? v : null;
    };
    // the value as the facts show it (e.g. 31.71億)
    const shown = (c, key) => {
      const dl = c.querySelectorAll(".facts dl")[key[0] === "p" ? 0 : 1];
      const dt = dl && [...dl.querySelectorAll("dt")].find((d) => d.textContent === key.slice(2));
      return dt ? dt.nextElementSibling.textContent : "–";
    };
    // 候補: the user's own shortlist, per browser and project (unlike ratings, never shared). The map reads it too.
    const pickKey = "ghde.pick." + main.dataset.project;
    let picks;
    try { picks = new Set(JSON.parse(localStorage.getItem(pickKey) || "[]")); } catch (e) { picks = new Set(); }
    // bookmark icon (not ★: stars are the 5-level ratings); outlined = not a 候補, filled = 候補
    const PICK_ICON = '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2h8v12l-4-3-4 3z"/></svg>';
    function markPick(c) {
      const on = picks.has(c.id);
      let mark = c.querySelector(".mhead .pickmark");
      if (on && !mark) {
        mark = document.createElement("span");
        mark.className = "pickmark";
        mark.innerHTML = PICK_ICON + "候補";
        c.querySelector(".mid").after(mark);
      } else if (!on && mark) mark.remove();
      let b = c.querySelector(".pick-btn");
      if (!b) {
        b = document.createElement("button");
        b.type = "button";
        b.className = "btn sm pick-btn";
        c.querySelector(".mactions").prepend(b);
      }
      b.setAttribute("aria-pressed", on);
      b.innerHTML = PICK_ICON + "候補";
      b.title = (on ? "候補から外す" : "候補に追加") + "（C キー）。自分用の印です（このブラウザに保存。ほかの人には見えません）";
    }
    const cmpBtn = document.getElementById("cmpBtn");
    const pickedCards = () => all.filter((c) => picks.has(c.id));
    function togglePick(c) {
      if (picks.has(c.id)) picks.delete(c.id); else picks.add(c.id);
      try { localStorage.setItem(pickKey, JSON.stringify([...picks])); } catch (e) { /* storage unavailable */ }
      markPick(c);
      refresh();
    }
    all.forEach(markPick);

    // ---- 候補を比較: the candidates side by side (one view's images, then parameters / metrics), printable.
    // Built from the cards on this page, so the exported and published sheets have it too.
    const esc = (s) => String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
    const viewTabs = tabs.filter((b) => b.dataset.key.startsWith("v:"));
    let cmpDlg = null, cmpView = store.get("cmpview", "all");
    function compare() {
      const list = pickedCards();
      if (!list.length) return;
      if (!cmpDlg) {
        cmpDlg = document.createElement("dialog");
        cmpDlg.className = "cmpdlg";
        cmpDlg.setAttribute("aria-label", "候補の比較");
        document.body.appendChild(cmpDlg);
        cmpDlg.addEventListener("click", (e) => {
          const b = e.target.closest("[data-cmpview]");
          if (b) { cmpView = b.dataset.cmpview; store.set("cmpview", cmpView); compare(); }
          if (e.target.closest(".cmpclose")) cmpDlg.close();
          if (e.target.closest(".cmpprint")) print();
        });
      }
      const shownViews = viewTabs.filter((b) => cmpView === "all" || b.dataset.key === cmpView);
      const keys = (kind) => [...new Set(list.flatMap((c) => Object.keys(valuesOf(c)[kind] || {})))];
      const row = (kind, name) => {
        const vals = list.map((c) => valueOf(c, kind + ":" + name));
        const differ = new Set(vals.map(String)).size > 1;
        return '<tr' + (differ ? ' class="diff"' : "") + '><th scope="row">' + esc(name) + "</th>" +
          list.map((c) => "<td>" + esc(shown(c, kind + ":" + name)) + "</td>").join("") + "</tr>";
      };
      const img = (c, key) => {
        const i = c.querySelector('.cell[data-key="' + CSS.escape(key) + '"] img');
        return i ? '<img src="' + esc(i.currentSrc || i.src) + '" alt="' + esc(i.alt) + '">' : '<span class="muted">–</span>';
      };
      const title = (document.querySelector("header.bar h1")?.firstChild?.textContent || "").trim();
      const pk = keys("p"), mk = keys("m");
      cmpDlg.innerHTML =
        '<div class="cmpbar noprint"><h2>候補の比較（' + list.length + " 案）</h2>" +
        '<div class="seg" role="group" aria-label="並べる画像">' +
        [["all", "すべての視点"]].concat(viewTabs.map((b) => [b.dataset.key, b.textContent])).map(([k, l]) =>
          '<button type="button" data-cmpview="' + esc(k) + '"' + (k === cmpView ? ' class="on" aria-pressed="true"' : ' aria-pressed="false"') + ">" + esc(l) + "</button>").join("") +
        '</div><span class="cmpbtns"><button type="button" class="btn sm cmpprint">印刷 / PDF</button>' +
        '<button type="button" class="btn sm cmpclose">閉じる</button></span></div>' +
        '<h2 class="printonly">' + esc(title) + " 候補の比較（" + list.length + " 案）</h2>" +
        '<div class="cmpwrap"><table class="cmptable"><thead><tr><th></th>' +
        list.map((c) => '<th scope="col">' + esc(c.id) + "</th>").join("") + "</tr></thead><tbody>" +
        shownViews.map((b) => '<tr class="imgs"><th scope="row">' + esc(b.textContent) + "</th>" +
          list.map((c) => "<td>" + img(c, b.dataset.key) + "</td>").join("") + "</tr>").join("") +
        (pk.length ? '<tr class="sec"><th colspan="' + (list.length + 1) + '">パラメータ</th></tr>' + pk.map((n) => row("p", n)).join("") : "") +
        (mk.length ? '<tr class="sec"><th colspan="' + (list.length + 1) + '">評価指標</th></tr>' + mk.map((n) => row("m", n)).join("") : "") +
        '</tbody></table></div><p class="hint noprint">色の付いた行は、案によって値が違う項目です。</p>';
      if (!cmpDlg.open) cmpDlg.showModal();
    }
    if (cmpBtn) cmpBtn.addEventListener("click", compare);

    function score(c, v) {
      if (!v) return -c.dataset.order;
      if (v === "old") return +c.dataset.order;
      if (v === "pick") return (picks.has(c.id) ? 1e9 : 0) - c.dataset.order; // picks first, each group newest first
      const m = v.match(/^(asc|desc):(.+)$/);
      if (m) {
        const x = valueOf(c, m[2]);
        return x === null ? -Infinity : m[1] === "asc" ? -x : x; // models without the value go last
      }
      for (const f of scorers) { const r = f(c, v); if (r !== undefined) return r; }
      return -c.dataset.order;
    }
    function refresh() {
      const v = sortSel ? sortSel.value : "";
      const sorted = [...all].sort((a, b) => (score(b, v) - score(a, v)) || a.dataset.order - b.dataset.order);
      const fk = fltKey ? fltKey.value : "";
      const lo = fltMin ? parseFloat(fltMin.value) : NaN, hi = fltMax ? parseFloat(fltMax.value) : NaN;
      const key = (v.match(/^(?:asc|desc):(.+)$/) || [])[1] || fk; // value shown on every row
      let n = 0;
      for (const c of sorted) {
        const x = fk ? valueOf(c, fk) : null;
        c.hidden = !!fk && (!isNaN(lo) || !isNaN(hi)) && !(x !== null && (isNaN(lo) || x >= lo) && (isNaN(hi) || x <= hi)) ||
          !!(pickOnly && pickOnly.checked && !picks.has(c.id));
        if (!c.hidden) n++;
        let chip = c.querySelector(".mhead .mval");
        if (key) {
          if (!chip) { chip = document.createElement("span"); chip.className = "mval"; c.querySelector(".mhead").appendChild(chip); }
          chip.textContent = key.slice(2) + " " + shown(c, key);
        } else if (chip) chip.remove();
      }
      sorted.forEach((c) => main.appendChild(c));
      if (fltRange) fltRange.hidden = !fk;
      if (cmpBtn) {
        const k = all.filter((c) => picks.has(c.id)).length;
        cmpBtn.disabled = !k;
        cmpBtn.textContent = "候補を比較" + (k ? "（" + k + "）" : "");
      }
      if (shownCount) shownCount.textContent = n === all.length ? all.length + " 件" : all.length + " 件中 " + n + " 件を表示";
      pane.hidden = !n;
      if (card && card.hidden) card = sorted.find((c) => !c.hidden) || card;
      render();
    }
    if (sortSel) {
      const want = store.get("sort", "");
      if ([...sortSel.options].some((o) => o.value === want)) sortSel.value = want;
      sortSel.addEventListener("change", () => { store.set("sort", sortSel.value); refresh(); });
    }
    if (pickOnly) {
      pickOnly.checked = store.get("pickonly", "") === "1";
      pickOnly.addEventListener("change", () => { store.set("pickonly", pickOnly.checked ? "1" : ""); refresh(); });
    }
    if (fltKey) {
      fltKey.addEventListener("change", () => { fltMin.value = fltMax.value = ""; refresh(); });
      for (const el of [fltMin, fltMax]) el.addEventListener("input", refresh);
      document.getElementById("fltClear").addEventListener("click", () => { fltKey.value = ""; fltMin.value = fltMax.value = ""; refresh(); });
    }
    window.ghdeSheet = {
      sortSelect: sortSel,
      addScore: (f) => scorers.push(f),
      refresh,
      wanted: () => store.get("sort", ""),
    };

    function show3d(on) {
      // sheet3d.js (a module, may load later) picks this up from window or the event
      window.ghdeDetail3d = on ? { mesh: card.dataset.mesh, view: JSON.parse(card.dataset.view3d || "null"), model: card.id } : null;
      document.dispatchEvent(new CustomEvent("ghde:3d", { detail: window.ghdeDetail3d }));
    }

    function render() {
      if (!card) return;
      for (const c of cards()) c.classList.toggle("sel", c === card);
      card.querySelectorAll(".cell").forEach((c) => c.classList.toggle("cur", c.dataset.key === view));
      tabs.forEach((b) => b.setAttribute("aria-pressed", b.dataset.key === view));
      pane.classList.toggle("applied", card.classList.contains("applied"));
      pane.setAttribute("aria-label", card.id + " の詳細");

      const head = $(".dhead");
      head.replaceChildren(card.querySelector(".mhead").cloneNode(true));
      const warn = card.querySelector(".warn");
      if (warn) head.appendChild(warn.cloneNode(true));
      $(".dfacts").replaceChildren(card.querySelector(".facts").cloneNode(true));
      // "Rhino に適用" uses the view shown large, else the first captured view
      const apply = head.querySelector(".apply-btn");
      const applyKey = view.startsWith("v:") ? view : firstImage;
      if (apply && applyKey) {
        apply.dataset.view = applyKey.slice(2);
        const tab = tabs.find((b) => b.dataset.key === "v:" + apply.dataset.view);
        apply.dataset.label = tab ? tab.textContent : apply.dataset.view;
        apply.title = card.id + " / " + apply.dataset.label + " を Rhino / Grasshopper に適用";
      }

      const img = $(".dimg"), missing = $(".dmissing");
      img.hidden = true;
      missing.hidden = true;
      if (view === "3d") {
        if (card.dataset.mesh) show3d(true);
        else { show3d(false); missing.textContent = "3D なし"; missing.hidden = false; }
        return place();
      }
      show3d(false);
      const cell = card.querySelector('.cell[data-key="' + CSS.escape(view) + '"]');
      const src = cell && cell.querySelector("img");
      if (src) {
        img.src = src.currentSrc || src.src;
        img.alt = src.alt;
        img.hidden = false;
      } else {
        missing.textContent = cell ? cell.firstChild.textContent.trim() || "–" : "–";
        missing.hidden = false;
      }
      place();
    }

    // the selected model stays in this page's URL and goes along with the page links (?m=, like the map).
    // Not as #M000123: review.js opens that model's comment drawer for such a hash.
    function carry(id, keepHash) {
      const withM = (href) => {
        const u = new URL(href, location.href);
        u.searchParams.set("m", id);
        if (!keepHash) u.hash = "";
        return u.href;
      };
      try { history.replaceState(null, "", withM(location.href)); } catch (e) { /* file:// pages may refuse */ }
      document.querySelectorAll(".sharenav a").forEach((a) => { a.href = withM(a.dataset.base || (a.dataset.base = a.getAttribute("href"))); });
    }

    function select(c, scroll) {
      if (!c) return;
      card = c;
      render();
      carry(c.id);
      if (scroll) c.scrollIntoView({ block: "nearest" });
      document.dispatchEvent(new CustomEvent("ghde:select", { detail: c.id })); // an open comment drawer follows
    }

    main.addEventListener("click", (e) => {
      const c = e.target.closest(".mcard");
      if (!c || e.target.closest(".rvstar, a")) return; // stars keep their own clicks; コメント also selects the row
      const cell = e.target.closest(".cell[data-key]");
      if (cell) { view = cell.dataset.key; store.set("hero", view); }
      if (c !== card || cell) select(c);
    });
    pane.addEventListener("click", (e) => { if (card && e.target.closest(".pick-btn")) togglePick(card); });
    pane.querySelector("#dtabs").addEventListener("click", (e) => {
      const b = e.target.closest("[data-key]");
      if (!b) return;
      view = b.dataset.key;
      store.set("hero", view);
      render();
    });
    addEventListener("keydown", (e) => {
      const isPick = e.key === "c" || e.key === "C";
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && !isPick) return;
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || document.querySelector("dialog[open]")) return;
      if (e.target.closest && e.target.closest("input, textarea, select, [contenteditable]")) return;
      if (isPick) { if (card) { e.preventDefault(); togglePick(card); } return; }
      const list = cards().filter((c) => !c.hidden), i = list.indexOf(card);
      const next = list[e.key === "ArrowDown" ? Math.min(i + 1, list.length - 1) : Math.max(i - 1, 0)];
      if (!next || next === card) return;
      e.preventDefault();
      select(next, true);
    });
    document.addEventListener("ghde:applied", render); // app.js: the applied mark moved

    // start with the model in the URL (#M000123[:view:comment] from the comment list, ?m=M000123 from
    // the map or a shared link), else the first
    const byId = (id) => { const el = id && document.getElementById(id); return el && el.classList.contains("mcard") ? el : null; };
    const fromHash = () => byId(decodeURIComponent((location.hash.match(/^#([^:]+)/) || [])[1] || ""));
    card = fromHash() || byId(new URLSearchParams(location.search).get("m")) || cards()[0] || null;
    refresh();
    if (card) {
      carry(card.id, true); // the hash is review.js's to read once
      if (!fromHash()) card.scrollIntoView({ block: "nearest" });
    }
    addEventListener("hashchange", () => select(fromHash(), true));
  }

  // "共有" / "その他" menus: one open at a time; close after a choice, on Escape and on a click elsewhere
  const menus = [...document.querySelectorAll("details.more")];
  for (const more of menus) {
    more.querySelector(".menu").addEventListener("click", (e) => { if (e.target.closest("button, a, label")) more.open = false; });
    more.addEventListener("toggle", () => { if (more.open) menus.forEach((m) => { if (m !== more) m.open = false; }); });
  }
  document.addEventListener("click", (e) => menus.forEach((m) => { if (!m.contains(e.target)) m.open = false; }));
  document.addEventListener("keydown", (e) => {
    const open = menus.find((m) => m.open);
    if (e.key === "Escape" && open) { open.open = false; open.querySelector("summary").focus(); }
  });
})();
