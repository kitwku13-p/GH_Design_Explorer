// Drag the left edge of a right-hand pane to change its width (double-click: back to the default).
// The width is a CSS variable the layout reads; it is kept per browser. Used by the live and the shared pages.
(function () {
  const SITES = [
    // pane, element giving the handle's height, layout where the pane sits beside the content, variable, min width
    { pane: "#dpane", mq: "(min-width: 901px)", v: "--w-dpane", min: 300 },
    { pane: "main.viewer > .detail", mq: "(min-width: 801px)", v: "--w-vside", min: 220 },
    { pane: ".rvdrawer", mq: "(min-width: 701px)", v: "--w-drawer", min: 320 },
    { pane: "#pdetail", mq: "(min-width: 901px)", v: "--w-pdetail", min: 260 }
  ];
  const ROOM = 320; // the content left of the pane keeps at least this
  const root = document.documentElement.style;
  const store = (k, v) => { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) { /* unavailable */ } };
  const set = (s, w) => root.setProperty(s.v, "min(" + w + "px, 100vw - " + ROOM + "px)"); // still fits a smaller window
  const handles = [];

  for (const s of SITES) {
    let saved = null;
    try { saved = localStorage.getItem("ghde.w" + s.v); } catch (e) { /* unavailable */ }
    if (saved) set(s, +saved);
    const h = document.createElement("div");
    h.className = "splitter";
    h.hidden = true;
    h.tabIndex = 0;
    h.setAttribute("role", "separator");
    h.setAttribute("aria-orientation", "vertical");
    h.setAttribute("aria-label", "欄の幅");
    h.title = "ドラッグで幅を変更（ダブルクリックで元に戻す）";
    document.body.appendChild(h);
    s.mql = matchMedia(s.mq);
    s.h = h;
    handles.push(s);

    const pane = () => document.querySelector(s.pane);
    const resize = (w) => {
      w = Math.round(Math.max(s.min, Math.min(w, innerWidth - ROOM)));
      set(s, w);
      store("ghde.w" + s.v, w);
      h.setAttribute("aria-valuenow", w);
      place();
    };
    h.addEventListener("pointerdown", (e) => {
      const p = pane();
      if (!p || e.button !== 0) return;
      e.preventDefault();
      const right = p.getBoundingClientRect().right;
      h.setPointerCapture(e.pointerId);
      document.body.classList.add("resizing");
      const move = (ev) => resize(right - ev.clientX);
      const up = () => {
        h.removeEventListener("pointermove", move);
        document.body.classList.remove("resizing");
        dispatchEvent(new Event("resize")); // pages that draw to the width (the map) redraw once
      };
      h.addEventListener("pointermove", move);
      h.addEventListener("pointerup", up, { once: true });
      h.addEventListener("pointercancel", up, { once: true });
    });
    h.addEventListener("keydown", (e) => {
      const p = pane();
      const step = e.key === "ArrowLeft" ? 24 : e.key === "ArrowRight" ? -24 : 0;
      if (!p || !step) return;
      e.preventDefault();
      resize(p.getBoundingClientRect().width + step);
      dispatchEvent(new Event("resize"));
    });
    h.addEventListener("dblclick", () => {
      root.removeProperty(s.v);
      store("ghde.w" + s.v, null);
      place();
      dispatchEvent(new Event("resize"));
    });
  }

  // the handle floats over the pane's left edge: panes scroll, stick, slide in (the review drawer) or hide
  function place() {
    for (const s of handles) {
      const p = document.querySelector(s.pane);
      const r = p && s.mql.matches && p.getClientRects().length ? p.getBoundingClientRect() : null;
      if (!r || !r.width) { s.h.hidden = true; continue; }
      const b = s.box ? document.querySelector(s.box).getBoundingClientRect() : r;
      const top = Math.max(b.top, 0), bottom = Math.min(b.bottom, innerHeight);
      s.h.hidden = bottom <= top;
      s.h.style.left = r.left - 5 + "px";
      s.h.style.top = top + "px";
      s.h.style.height = bottom - top + "px";
    }
  }
  addEventListener("scroll", place, true);
  addEventListener("resize", place);
  // shortcut: polls for panes that appear or move without a scroll / resize (drawer, sheet re-layout); an observer if it ever costs
  setInterval(place, 300);
  place();
})();
