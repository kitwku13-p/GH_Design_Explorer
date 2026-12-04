"""Read-only export of a project: a folder that opens by double-clicking index.html (no server).

  <project>/閲覧用_<name>/
      index.html     contact sheet (feature / grid layout, hover enlarge, 3D)
      map.html       evaluation-metric map (click a point -> details + 3D)
      viewer.html    full-page 3D viewer (?m=<model id>)
      img/<id>/...   the captured images
      data/points.js all model data (window.GHDE_POINTS)
      data/<id>.js   each model.glb as base64 (loaded only when its 3D is shown)
      data/context.js the site context
      assets/        style.css, sheet.js, stats.js, map.js, ghde_runtime.js (three.js + app modules)

build(..., mode="web") is the variant for publishing on https (web_explorer/publish.py):
model.glb files are copied as data/<id>.glb and fetched, and pages link back to the
site's project list (../).

Browsers refuse ES modules and fetch() for pages opened from file://, so the
modules travel as strings in a classic script (assets/ghde_runtime.js) and are
turned into blob: URLs + an import map at load time; binary data comes in
classic <script> files. Rhino actions (apply / delete / ...) are not included.

  py web_explorer/export_static.py <project folder or id>
"""
import base64
import datetime
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import common  # noqa: E402,F401  (puts the bundled lib folder on sys.path before jinja2)

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from common import projects, reviews  # noqa: E402
from common.config import load_config  # noqa: E402
from web_explorer.app import columns_for, fmt_num, load_models, metric_columns, param_columns  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
RUNTIME_MODULES = [  # import-map name -> source file
    ("three", "vendor/three.module.min.js"),
    ("ghde/orbit", "vendor/OrbitControls.js"),
    ("ghde/lib3d", "lib3d.js"),
    ("ghde/sheet3d", "sheet3d.js"),
    ("ghde/viewer", "viewer.js"),
]
# reads model.glb data from data/<key>.js instead of fetch()
STATIC_LOADER = r'''import { setFetcher } from "ghde/lib3d";
window.GHDE_DATA = window.GHDE_DATA || {};
const decode = (b64) => {
  const s = atob(b64), u = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i);
  return u.buffer;
};
setFetcher((key) => new Promise((resolve, reject) => {
  const take = () => {
    const b = window.GHDE_DATA[key];
    if (!b) return false;
    delete window.GHDE_DATA[key]; // parsed geometry is cached by lib3d; free the text
    resolve(decode(b));
    return true;
  };
  if (take()) return;
  const s = document.createElement("script");
  s.src = "data/" + encodeURIComponent(key) + ".js";
  s.onload = () => { s.remove(); if (!take()) reject(new Error("3D データがありません: " + key)); };
  s.onerror = () => { s.remove(); reject(new Error("3D データを読み込めません: " + key)); };
  document.head.appendChild(s);
}));
'''
# web mode (https): plain .glb files next to the pages
WEB_LOADER = r'''import { setFetcher } from "ghde/lib3d";
setFetcher((key) => fetch("data/" + encodeURIComponent(key) + ".glb").then((r) => {
  if (!r.ok) throw new Error("3D データを読み込めません: " + key + " (HTTP " + r.status + ")");
  return r.arrayBuffer();
}));
'''
RUNTIME_TEMPLATE = r'''/* GH Design Explorer read-only export runtime: three.js r160 (MIT) + app modules as strings.
   Turns them into blob: URLs and installs an import map, so ES modules work from file://. */
(function () {
  var src = %s;
  var map = { imports: {} };
  for (var k in src) map.imports[k] = URL.createObjectURL(new Blob([src[k]], { type: "text/javascript" }));
  var s = document.createElement("script");
  s.type = "importmap";
  s.textContent = JSON.stringify(map);
  document.currentScript.after(s);
  window.GHDE_STATIC = true;
})();
'''


class ExportError(Exception):
    pass


def _read(rel):
    with open(os.path.join(STATIC, rel), encoding="utf-8") as f:
        return f.read()


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _data_script(key, raw):
    return '(window.GHDE_DATA = window.GHDE_DATA || {})[%s] = "%s";\n' % (
        json.dumps(key), base64.b64encode(raw).decode("ascii"))


def default_out_dir(project_dir, info):
    return os.path.join(project_dir, "閲覧用_" + projects.safe_name(info.get("project_name")
                                                                   or os.path.basename(project_dir)))


def _copy_glb(src, out_dir, key, web):
    if web:
        dst = os.path.join(out_dir, "data", key + ".glb")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    else:
        with open(src, "rb") as f:
            _write(os.path.join(out_dir, "data", key + ".js"), _data_script(key, f.read()))


def versioned(root):
    """Jinja global asset(): "assets/map.js" -> "assets/map.js?v=<hash of the file>", so a browser or the CDN never
    pairs a fresh page with a script / style / data file it cached from an earlier build (same content, same URL)."""
    import hashlib

    def asset(rel):
        with open(os.path.join(root, rel), "rb") as f:
            return rel + "?v=" + hashlib.sha1(f.read()).hexdigest()[:10]
    return asset


def build(cfg, project_dir, out_dir, mode="file", live_api=None):
    """Write the export into out_dir (must not exist). mode: "file" (double-click) or "web". Returns stats.
    live_api: URL path of the published site's review API (comments shared live instead of per browser)."""
    web = mode == "web"
    mdir = os.path.join(project_dir, projects.IMAGES)
    if not os.path.isdir(mdir):
        raise ExportError("プロジェクトの images フォルダがありません: %s" % project_dir)
    info = projects.read_project_json(project_dir)
    models = load_models(mdir)
    if not models:
        raise ExportError("書き出すモデルがありません")
    models.reverse()  # newest first, like the contact sheet
    views = columns_for(models, cfg)
    seed_names = param_columns(models, cfg)
    stats = {"models": len(models), "meshes": 0, "images": 0}

    # images + per-model data
    points = []
    review_doc = reviews.load(project_dir)
    rated = reviews.review_metrics(review_doc, [m["id"] for m in models])
    for m in models:
        mid = m["id"]
        images = {}
        for v, fname in (m.get("images") or {}).items():
            src = os.path.join(mdir, mid, fname)
            if os.path.isfile(src):
                dst = os.path.join(out_dir, "img", mid, fname)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                images[v] = "img/%s/%s" % (mid, fname)
                stats["images"] += 1
        mesh_key = None
        glb_path = os.path.join(mdir, mid, m.get("mesh") or "model.glb")
        if m.get("mesh") and os.path.isfile(glb_path):
            _copy_glb(glb_path, out_dir, mid, web)
            mesh_key = mid
            stats["meshes"] += 1
        order = m.get("view_order") or list(m.get("views") or {})
        m["_images"] = images
        m["_mesh_url"] = mesh_key
        m["_view3d"] = (m.get("views") or {}).get(order[0]) if order else None
        points.append({"id": mid, "seeds": m.get("seeds", {}), "images": images, "mesh": mesh_key,
                       "mesh_stats": m.get("mesh_stats") if mesh_key else None,
                       "viewer": "viewer.html?m=" + mid, "views": m.get("views") or {},
                       "metrics": dict({k: v for k, v in (m.get("metrics") or {}).items() if isinstance(v, (int, float))},
                                       **rated.get(mid, {}))})

    metric_names = [s["name"] for s in info.get("metrics") or [] if s.get("agg") != "values"]
    for p in points:
        for n in p["metrics"]:
            if n not in metric_names:
                metric_names.append(n)
    labels = {s["name"]: s.get("label", "") for s in info.get("metrics") or []}
    labels.update({n: reviews.metric_label(n) for n in metric_names if reviews.metric_label(n)})
    payload = {"metrics": [{"name": n, "label": labels.get(n, "")} for n in metric_names],
               "views": [{"key": v, "label": l} for v, l in views], "points": points, "configured": []}
    _write(os.path.join(out_dir, "data", "points.js"),
           "window.GHDE_POINTS = %s;\n" % json.dumps(payload, ensure_ascii=False))

    # reviews at export time (visitors add theirs in their browser and export a JSON file)
    _write(os.path.join(out_dir, "data", "reviews.js"), "window.GHDE_REVIEWS = %s;\n%s" % (json.dumps(
        dict(review_doc, project=os.path.basename(project_dir)), ensure_ascii=False),
        "window.GHDE_LIVE = %s;\n" % json.dumps({"api": live_api}) if live_api else ""))

    has_context = os.path.isfile(os.path.join(project_dir, "context.glb"))
    if has_context:
        _copy_glb(os.path.join(project_dir, "context.glb"), out_dir, "context", web)

    # runtime + static assets
    src = {name: _read(rel) for name, rel in RUNTIME_MODULES}
    src["ghde/static"] = WEB_LOADER if web else STATIC_LOADER
    _write(os.path.join(out_dir, "assets", "ghde_runtime.js"), RUNTIME_TEMPLATE % json.dumps(src))
    for f in ("style.css", "sheet.js", "stats.js", "map.js", "review.js", "splitter.js", "dpane.js"):
        shutil.copy2(os.path.join(STATIC, f), os.path.join(out_dir, "assets", f))
    shutil.copy2(os.path.join(STATIC, "vendor", "three.LICENSE.txt"), os.path.join(out_dir, "assets", "three.LICENSE.txt"))

    # pages
    # share/ first (its own _head / _nav win), then templates/ for parts shared with the live sheet (_detail.html)
    env = Environment(loader=FileSystemLoader([os.path.join(HERE, "templates", "share"), os.path.join(HERE, "templates")]),
                      autoescape=select_autoescape(["html"]))
    env.filters["num"] = fmt_num
    env.globals["asset"] = versioned(out_dir)
    ctx = {"project": os.path.basename(project_dir), "info": info, "models": models, "views": views,
           "seed_names": seed_names, "sheet_metrics": metric_columns(models), "has3d": stats["meshes"] > 0, "context_key": "context" if has_context else "",
           "exported": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "total": len(models), "web": web}
    ctx["model_views"] = [{"id": m["id"], "views": [{"key": v, "label": label, "src": m["_images"][v]}
                                                    for v, label in views if v in m["_images"]]} for m in models]
    for page in ("index.html", "map.html", "viewer.html", "comments.html"):
        _write(os.path.join(out_dir, page), env.get_template(page).render(**ctx))
    if not web:
        _write(os.path.join(out_dir, "はじめにお読みください.txt"),
               "%s（GH Design Explorer 閲覧用）\r\n\r\n"
               "index.html をダブルクリックすると、ブラウザでコンタクトシートが開きます（サーバ・インストール不要）。\r\n"
               "Chrome / Edge / Firefox の最新版で表示できます。フォルダごと（中のファイルを全部）保ったまま開いてください。\r\n"
               "閲覧専用のため、Rhino への適用はできません。\r\n" % (info.get("project_name") or ctx["project"]))
    stats["bytes"] = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(out_dir) for f in fs)
    return stats


def export_project(cfg, project_dir, out_dir=None):
    """Export a project; an existing export is replaced (the old one goes to the Recycle Bin)."""
    info = projects.read_project_json(project_dir)
    out_dir = out_dir or default_out_dir(project_dir, info)
    tmp = out_dir + ".building"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)  # leftover of an interrupted export (our own temporary folder)
    try:
        stats = build(cfg, project_dir, tmp)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if os.path.exists(out_dir):
        try:
            projects.move_to_recycle_bin(out_dir)
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise ExportError("前回の書き出しフォルダを置き換えられません（開いているファイルを閉じてください）: %s" % e)
    os.rename(tmp, out_dir)
    stats["folder"] = out_dir
    return stats


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("usage: py web_explorer/export_static.py <project folder or id>", file=sys.stderr)
        return 2
    cfg = load_config()
    target = argv[0]
    project_dir = target if os.path.isdir(target) else os.path.join(projects.output_root(cfg), target)
    try:
        st = export_project(cfg, os.path.abspath(project_dir))
    except (ExportError, OSError) as e:
        print("ERROR:", e, file=sys.stderr)
        return 1
    print("書き出しました: %s（%d モデル / 3D %d / %.1f MB）" % (st["folder"], st["models"], st["meshes"],
                                                                 st["bytes"] / 1e6))
    print("→ %s をダブルクリックで開けます" % os.path.join(st["folder"], "index.html"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
