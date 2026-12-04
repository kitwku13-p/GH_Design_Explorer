// Detail pane (contact sheet, map, comment list): the selected model in one live WebGL view (orbit / zoom / pan).
// sheet.js / dpane.js say which model to show (window.ghdeDetail3d + "ghde:3d" events; null = 3D hidden).
// With "3D の向きを保つ" on, switching models keeps the camera: the models share one origin,
// so the same camera shows each at the same spot. Double-click: back to the capture view.
import { Engine, loadGLB } from "ghde/lib3d";

const main = document.querySelector("main[data-project]");
const box = document.querySelector("#dpane .d3d");
if (main && box) {
  const engine = new Engine({ background: "--bg", edges: true });
  box.prepend(engine.canvas);
  const contextUrl = main.dataset.context;
  const context = contextUrl ? loadGLB(contextUrl).catch(() => null) : Promise.resolve(null);
  context.then((g) => engine.setContext(g));
  const toggle = document.getElementById("sync3d");
  const pref = {
    get: () => { try { return localStorage.getItem("ghde.sheet.sync3d") !== "0"; } catch (e) { return true; } },
    set: (on) => { try { localStorage.setItem("ghde.sheet.sync3d", on ? "1" : "0"); } catch (e) { /* storage unavailable */ } },
  };
  let sync = toggle ? pref.get() : false;
  if (toggle) {
    toggle.checked = sync;
    toggle.addEventListener("change", () => { sync = toggle.checked; pref.set(sync); });
  }
  const status = (text) => { box.querySelector(".s3d").textContent = text; };
  const resize = () => engine.setSize(box.clientWidth, box.clientHeight);
  new ResizeObserver(resize).observe(box);

  let shown = null, current = null, token = 0, framed = false;
  async function show(d) {
    const my = ++token;
    current = d;
    if (!d) { engine.stop(); box.hidden = true; return; }
    box.hidden = false;
    resize();
    if (d.mesh === shown) { engine.start(); return; }
    status("3D 読み込み中…");
    try {
      await context;
      const glb = await loadGLB(d.mesh);
      if (my !== token) return; // another model was selected meanwhile
      const keep = sync && framed ? engine.getView() : null;
      engine.setModel(glb);
      if (keep) engine.setView(keep); else engine.look(d.view);
      framed = true;
      shown = d.mesh;
      status("");
      engine.start();
    } catch (e) {
      if (my === token) status("3D を読み込めません");
    }
  }
  box.addEventListener("dblclick", () => { if (current) engine.look(current.view); });
  document.addEventListener("ghde:3d", (e) => show(e.detail));
  show(window.ghdeDetail3d || null); // sheet.js ran before this module loaded
  window.ghdeSheet3d = { engine };
}
