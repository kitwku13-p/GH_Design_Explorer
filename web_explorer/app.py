"""Web Design Explorer - contact sheets of generated projects (Flask).

  /                  projects in the output folder (newest first)
  /p/<project>/      contact sheet: rows = models, columns = captured views
Clicking an image sends the model's stored slider values and the clicked view
(its stored definition) to the Rhino Bridge, which restores them in
Grasshopper and turns the viewport.

  py web_explorer/app.py [--data-dir DIR] [--open URL]
Output folder etc. are re-read from config.json on every request (unless
--data-dir is given); host/port changes need a restart.
"""
import argparse
import ipaddress
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import common  # noqa: E402,F401  (puts the bundled lib\ on sys.path before Flask is imported)

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_from_directory, url_for  # noqa: E402

from common import projects, publishing, reviews, reviews_cloud  # noqa: E402
from common.bridge_client import BridgeClient, BridgeError  # noqa: E402
from common.config import CONFIG_PATH, VERSION, get_logger, load_config  # noqa: E402

IMAGE_EXT = (".png", ".jpg", ".jpeg")
GLB_MIME = "model/gltf-binary"


def load_models(models_dir):
    """Read every <models_dir>/<id>/params.json."""
    out = []
    if not models_dir or not os.path.isdir(models_dir):
        return out
    for mid in sorted(os.listdir(models_dir)):
        p = os.path.join(models_dir, mid, "params.json")
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                out.append(json.load(f))
        except (OSError, ValueError):
            continue
    return out


def restore_values(record, scope, seed_params):
    """all_sliders: every slider snapshot (exact reproduction); seeds_only: just the varied params."""
    if scope == "seeds_only":
        seeds = record.get("seeds", {})
        params = record.get("seed_params") or seed_params
        return {p["guid"]: seeds[p["name"]] for p in params if p["name"] in seeds}
    return {s["guid"]: s["value"] for s in record["sliders"]}


def remap_sliders(values, snapshot, current):
    """Sliders the definition no longer has (rebuilt -> new GUIDs) are matched by name instead.
    values: {guid: value}; snapshot: the model's saved slider list; current: the definition's sliders now.
    A missing slider is matched only when exactly one current slider has its nickname (ties: same targets too)
    and that slider is not already being set. Returns (values, [{"from", "to", "name"}])."""
    have = {s["guid"] for s in current}
    old = {s["guid"]: s for s in snapshot}
    used = {g for g in values if g in have}
    out, moved = {}, []
    for guid, v in values.items():
        s = old.get(guid)
        name = (s or {}).get("nickname") or ""
        if guid in have or not s or name in ("", "Number Slider"):
            out[guid] = v
            continue
        cand = [c for c in current if c.get("nickname") == name and c["guid"] not in used]
        if len(cand) > 1:
            cand = [c for c in cand if c.get("targets") == s.get("targets")]
        if len(cand) == 1:
            out[cand[0]["guid"]] = v
            used.add(cand[0]["guid"])
            moved.append({"from": guid, "to": cand[0]["guid"], "name": name})
        else:
            out[guid] = v  # reported back as missing
    return out, moved


def columns_for(models, cfg):
    """Views to show as columns: config order first, then any other captured views."""
    cols = [v for v in cfg["view_order"] if any(v in m.get("images", {}) for m in models)]
    for m in models:
        for v in m.get("view_order") or m.get("images", {}):
            if v in m.get("images", {}) and v not in cols:
                cols.append(v)
    labels = {}
    for v in cols:
        label = None
        for m in models:
            label = label or (m.get("views") or {}).get(v, {}).get("label")
        labels[v] = label or cfg["views"].get(v, {}).get("label") or v.upper()
    return [(v, labels[v]) for v in cols]


def param_columns(models, cfg):
    """Names of the varied parameters (records first, then config)."""
    names = []
    for m in models:
        for n in m.get("seeds", {}):
            if n not in names:
                names.append(n)
    return names or [p["name"] for p in cfg["seed_params"]]


def metric_columns(models):
    """Names of the numeric evaluation metrics, in first-seen order."""
    names = []
    for m in models:
        for n, v in (m.get("metrics") or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and n not in names:
                names.append(n)
    return names


def fmt_num(v):
    """Metric value for people: 2.79e+09 -> 27.9億 (4 significant digits, like map.js / viewer.js)."""
    a = abs(v)
    for unit, scale in (("兆", 1e12), ("億", 1e8), ("万", 1e4)):
        if a >= scale and a >= 1e6:
            return "%s%s" % ("%.4g" % (v / scale), unit)
    return "%.6g" % v


def create_app(cfg=None, client=None, data_dir=None, recycle=None, opener=None, publisher=None, cloud_api=None,
               restarter=None):
    """recycle(path) / opener(path) / publisher(cfg, rebuild, enable, disable) can be replaced in tests
    (default: Recycle Bin / Explorer / background web_explorer/publish.py)."""
    static_cfg = cfg
    opener = opener or getattr(os, "startfile", None)
    publisher = publisher or (lambda c, rebuild=(), enable=(), disable=():
                              publishing.spawn(c, rebuild, enable, disable, python=sys.executable))
    state = {"cfg": cfg or load_config(), "mtime": None}

    def get_cfg():
        if static_cfg is not None:
            return static_cfg
        try:
            m = os.path.getmtime(CONFIG_PATH)
            if m != state["mtime"]:
                state["cfg"], state["mtime"] = load_config(), m
        except (OSError, ValueError):
            pass  # keep the last good config
        return state["cfg"]

    def root():
        return data_dir or projects.output_root(get_cfg())

    def models_dir_or_404(project):
        d = projects.models_dir(root(), project)
        if d is None:
            abort(404)
        return d

    def log():
        return get_logger("ghde.web", get_cfg(), "web.log")

    def bridge():
        return client or BridgeClient.from_config(get_cfg())

    app = Flask(__name__)
    app.config["TEMPLATES_AUTO_RELOAD"] = True  # template edits show up without restarting the server
    code_stamp = _code_stamp()
    own_names = {"localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local",
                 socket.getfqdn().lower()}

    # DNS rebinding: an attacker's name re-pointed at this PC sends that name as Host and so passes the
    # Origin check. Only names an outside site cannot re-point (IPs, localhost, this PC's own) are served.
    def host():
        # Werkzeug 3.1 blanks request.host for names it calls invalid, e.g. a Windows PC name with "_".
        # Both checks below only compare it with known names, so the header as sent is safe to use.
        return request.headers.get("Host") or request.host

    @app.before_request
    def trusted_host():
        try:
            name = (urllib.parse.urlsplit("//" + host()).hostname or "").rstrip(".")
        except ValueError:
            abort(403)
        if name in own_names or name.endswith(".localhost") \
                or name == str(get_cfg()["web"].get("host", "")).lower().rstrip("."):
            return None
        try:
            ipaddress.ip_address(name)
        except ValueError:
            abort(403)
        return None

    # Templates reload on their own but Python code does not: after an update, a server started
    # earlier would render new pages with old routes (500). Pages say so and offer a restart instead.
    @app.before_request
    def outdated_server():
        if request.path.startswith(("/static/", "/api/server/")) or request.method != "GET" \
                or request.path.startswith("/api/") or _code_stamp() <= code_stamp:
            return None
        return render_template("restart.html"), 503

    @app.route("/api/server/restart", methods=["POST"])
    def api_server_restart():
        if mutating_request() is None:
            return jsonify({"ok": False, "error": "不正なリクエストです"}), 403
        if restarter is None:
            return jsonify({"ok": False, "error": "このサーバは再起動できません"}), 400
        log().info("restarting the web server (code updated)")
        restarter()
        return jsonify({"ok": True})

    app.jinja_env.filters["num"] = fmt_num

    @app.context_processor
    def asset_helper():
        """asset("app.js") -> /static/app.js?v=<mtime>: browsers never keep a stale script/style."""
        def asset(name):
            try:
                v = int(os.path.getmtime(os.path.join(app.static_folder, name)))
            except OSError:
                v = 0
            return url_for("static", filename=name, v=v)
        return {"asset": asset}

    def listed():  # values-only projects have no images to look at: they are data for analysis
        return [p for p in projects.list_projects(root()) if not p.get("values_only")]

    @app.route("/")
    def project_list():
        return render_template("projects.html", projects=listed(), root=root(), version=VERSION)

    @app.route("/p/<project>")
    def project_noslash(project):
        return redirect(url_for("sheet", project=project))

    @app.route("/p/<project>/")
    def sheet(project):
        c = get_cfg()
        models = load_models(models_dir_or_404(project))
        info = projects.read_project_json(os.path.join(root(), project)) if project != projects.LEGACY_ID else {}
        models.reverse()  # newest first; sheet.js sorts / filters in the browser, across every model
        shown = models
        mdir = models_dir_or_404(project)
        for m in shown:  # 3D cell: mesh URL + the first captured view to frame it like the images
            mesh = m.get("mesh")
            m["_mesh_url"] = url_for("image", project=project, model_id=m["id"], name=mesh)                 if mesh and os.path.isfile(os.path.join(mdir, m["id"], mesh)) else None
            order_ = m.get("view_order") or list(m.get("views") or {})
            m["_view3d"] = (m.get("views") or {}).get(order_[0]) if order_ else None
        has3d = any(m["_mesh_url"] for m in shown)
        has_context = project != projects.LEGACY_ID and os.path.isfile(os.path.join(root(), project, "context.glb"))
        return render_template("index.html", project=project, info=info, models=shown,
                               views=columns_for(shown, c), seed_names=param_columns(shown, c),
                               sheet_metrics=metric_columns(shown),
                               total=len(models), has3d=has3d,
                               context_url=url_for("context_glb", project=project) if has_context else "",
                               folder=os.path.join(root(), project) if project != projects.LEGACY_ID else root())

    @app.route("/p/<project>/images/<model_id>/<name>")
    def image(project, model_id, name):
        folder = os.path.join(models_dir_or_404(project), os.path.basename(model_id))
        if name.lower().endswith(".glb"):
            return send_from_directory(folder, name, mimetype=GLB_MIME, max_age=0)
        if not name.lower().endswith(IMAGE_EXT):
            abort(404)
        return send_from_directory(folder, name, max_age=0)  # a trial or a re-captured view replaces the file under the same URL

    @app.route("/p/<project>/context.glb")
    def context_glb(project):
        models_dir_or_404(project)
        if project == projects.LEGACY_ID:
            abort(404)
        return send_from_directory(os.path.join(root(), project), "context.glb", mimetype=GLB_MIME, max_age=0)

    @app.route("/p/<project>/3d/<model_id>")
    def viewer(project, model_id):
        mdir = models_dir_or_404(project)
        if not os.path.isfile(os.path.join(mdir, os.path.basename(model_id), "params.json")):
            abort(404)
        info = projects.read_project_json(os.path.join(root(), project)) if project != projects.LEGACY_ID else {}
        has_context = project != projects.LEGACY_ID and os.path.isfile(os.path.join(root(), project, "context.glb"))
        return render_template("viewer.html", project=project, info=info, model_id=os.path.basename(model_id),
                               has_context=has_context)

    @app.route("/api/p/<project>/build_meshes", methods=["POST"])
    def api_build_meshes(project):
        def action(pdir, b):
            try:
                bridge().compute_metrics(pdir, metrics=False, meshes=True)
            except BridgeError as e:
                raise projects.ProjectError(str(e))
            log().info("mesh backfill requested: %s", pdir)
            return {}
        return manage(project, action)

    # ------------------------------------------------------------ evaluation-metric map
    def metric_names(models, info):
        names = [m["name"] for m in (info.get("metrics") or []) if m.get("agg") != "values"]  # lists go to CSV files
        for m in models:
            for n, v in (m.get("metrics") or {}).items():
                if n not in names and isinstance(v, (int, float)):
                    names.append(n)
        return names

    def head_vars(project):
        """What the shared header (_projhead.html) shows besides the name: model count and folder."""
        mdir = models_dir_or_404(project)
        return {"total": len([m for m in os.listdir(mdir) if os.path.isfile(os.path.join(mdir, m, "params.json"))]),
                "folder": os.path.join(root(), project) if project != projects.LEGACY_ID else root()}

    @app.route("/p/<project>/map")
    def metric_map(project):
        models_dir_or_404(project)
        info = projects.read_project_json(os.path.join(root(), project)) if project != projects.LEGACY_ID else {}
        has_context = project != projects.LEGACY_ID and os.path.isfile(os.path.join(root(), project, "context.glb"))
        return render_template("map.html", project=project, info=info, **head_vars(project),
                               configured=[m["name"] for m in get_cfg().get("metrics") or [] if m.get("agg") != "values"],
                               context_url=url_for("context_glb", project=project) if has_context else "")

    @app.route("/p/<project>/comments")
    def comment_list(project):
        pdir = review_dir(project)
        models = load_models(models_dir_or_404(project))
        views = columns_for(models, get_cfg())
        model_views = [{"id": m["id"], "views": [{"key": v, "label": label,
                                                  "src": url_for("image", project=project, model_id=m["id"], name=m["images"][v])}
                                                 for v, label in views if v in (m.get("images") or {})]} for m in models]
        has_context = os.path.isfile(os.path.join(pdir, "context.glb"))
        return render_template("comments.html", project=project, info=projects.read_project_json(pdir),
                               model_views=model_views, total=len(models), folder=pdir,
                               context_url=url_for("context_glb", project=project) if has_context else "")

    @app.route("/api/p/<project>/points")
    def api_points(project):
        mdir = models_dir_or_404(project)
        models = load_models(mdir)
        info = projects.read_project_json(os.path.join(root(), project)) if project != projects.LEGACY_ID else {}
        views = columns_for(models, get_cfg())
        points = []
        rated = review_metrics(project, models)
        for m in models:
            vals = {k: v for k, v in (m.get("metrics") or {}).items() if isinstance(v, (int, float))}
            vals.update(rated.get(m["id"], {}))
            mesh = m.get("mesh")
            has_mesh = bool(mesh) and os.path.isfile(os.path.join(mdir, m["id"], mesh))
            points.append({"id": m["id"], "metrics": vals, "seeds": m.get("seeds", {}),
                           "images": {v: url_for("image", project=project, model_id=m["id"], name=f)
                                      for v, f in (m.get("images") or {}).items()},
                           "mesh": url_for("image", project=project, model_id=m["id"], name=mesh) if has_mesh else None,
                           "mesh_stats": m.get("mesh_stats") if has_mesh else None,
                           "viewer": url_for("viewer", project=project, model_id=m["id"]),
                           "views": m.get("views") or {}})
        labels = {s["name"]: s.get("label", "") for s in (info.get("metrics") or [])}
        names = metric_names(models, info)
        for vals in rated.values():
            names += [n for n in vals if n not in names]
        return jsonify({"metrics": [{"name": n, "label": labels.get(n, "") or reviews.metric_label(n)}
                                    for n in names],
                        "views": [{"key": v, "label": l} for v, l in views], "points": points,
                        "configured": [m["name"] for m in get_cfg().get("metrics") or [] if m.get("agg") != "values"]})

    @app.route("/api/p/<project>/compute_metrics", methods=["POST"])
    def api_compute_metrics(project):
        def action(pdir, b):
            try:
                names = b.get("metrics", True)  # a list: only those configured metrics
                if names is not True and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
                    raise projects.ProjectError("計算する評価指標の指定が不正です")
                bridge().compute_metrics(pdir, metrics=names)
            except BridgeError as e:
                raise projects.ProjectError(str(e))
            log().info("metric computation requested: %s %s", pdir, names)
            return {}
        return manage(project, action)

    @app.route("/api/p/<project>/summary")
    def api_summary(project):
        """The project list's detail pane (a single click on a card): what was made, how, and where it went."""
        try:
            pdir = projects.project_dir(root(), project)
        except projects.ProjectError as e:
            return jsonify({"ok": False, "error": str(e)}), 404
        pub = publishing.read_state(pdir)
        return jsonify(dict(projects.summary(pdir), **{
            "ok": True, "id": project, "pick": project,
            "published": bool(pub.get("enabled")), "public_url": pub.get("url") or "",
            "folder": pdir,
            "links": {"sheet": url_for("sheet", project=project), "map": url_for("metric_map", project=project),
                      "comments": url_for("comment_list", project=project)}}))

    @app.route("/p/<project>/thumb")
    def api_first_image(project):
        """First image of the first model (thumbnail on the project list)."""
        mdir = models_dir_or_404(project)
        for rec in load_models(mdir):
            imgs = rec.get("images") or {}
            for v in rec.get("view_order") or list(imgs):
                if v in imgs:
                    return send_from_directory(os.path.join(mdir, rec["id"]), imgs[v], max_age=0)
        abort(404)

    @app.route("/api/projects")
    def api_projects():
        return jsonify(listed())

    # ------------------------------------------------------------ project management
    def mutating_request():
        """JSON body from this page only (blocks cross-site form posts); else None."""
        if not request.is_json:
            return None
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/").lower() != (request.scheme + "://" + host()).lower():
            return None
        return request.get_json(silent=True) or {}

    def generating_dir():
        """Folder Rhino is generating into, or None. False if Rhino cannot be asked."""
        try:
            return bridge().status(timeout=3).get("generating")
        except BridgeError:
            return False

    def is_active(pdir):
        gen = generating_dir()
        if gen is False:  # Rhino unreachable: fall back to file timestamps
            return projects.recently_active(pdir)
        return bool(gen) and os.path.normcase(os.path.abspath(gen)) == os.path.normcase(os.path.abspath(pdir))

    def manage(project, action):
        """Common wrapper: validation, 'generating' guard, error -> JSON."""
        body = mutating_request()
        if body is None:
            return jsonify({"ok": False, "error": "不正なリクエストです"}), 403
        try:
            pdir = projects.project_dir(root(), project)
            return jsonify(dict({"ok": True}, **(action(pdir, body) or {})))
        except projects.ProjectError as e:
            log().error("%s %s: %s", request.path, project, e)
            return jsonify({"ok": False, "error": str(e)}), 400

    def refuse_if_active(pdir):
        if is_active(pdir):
            raise projects.ProjectError("生成中のプロジェクトは変更・削除できません。生成の完了か停止を待ってください")

    def republish(pdir):
        """The published pages are snapshots: rebuild them after a change they show (name, memo, criteria)."""
        c = get_cfg()
        if publishing.read_state(pdir).get("enabled") and publishing.settings(c)["enabled"] and not publishing.problems(c):
            try:
                publisher(c, rebuild=[pdir])
            except Exception as e:
                log().error("could not start the publisher: %s", e)

    @app.route("/api/p/<project>/memo", methods=["POST"])
    def api_memo(project):
        def action(pdir, b):
            memo = projects.set_memo(root(), project, b.get("memo"))
            republish(pdir)
            return {"memo": memo}
        return manage(project, action)

    @app.route("/api/p/<project>/rename", methods=["POST"])
    def api_rename(project):
        def action(pdir, b):
            if b.get("rename_folder", True):
                refuse_if_active(pdir)
            new_id = projects.rename_project(get_cfg(), root(), project, b.get("name"), b.get("rename_folder", True))
            log().info("renamed project %s -> %s (%s)", project, new_id, b.get("name"))
            republish(projects.project_dir(root(), new_id))
            name = projects.read_project_json(projects.project_dir(root(), new_id)).get("project_name")
            return {"id": new_id, "name": name, "url": url_for("sheet", project=new_id)}
        return manage(project, action)

    @app.route("/api/p/<project>/open_folder", methods=["POST"])
    def api_open_folder(project):
        def action(pdir, b):
            if opener is None:
                raise projects.ProjectError("この環境ではフォルダを開けません")
            opener(pdir)
            return {}
        return manage(project, action)

    @app.route("/api/p/<project>/export", methods=["POST"])
    def api_export(project):
        """Read-only copy of the project (double-click index.html; no server)."""
        from web_explorer import export_static

        def action(pdir, b):
            refuse_if_active(pdir)
            try:
                st = export_static.export_project(get_cfg(), pdir)
            except (export_static.ExportError, OSError) as e:
                raise projects.ProjectError(str(e))
            log().info("exported %s -> %s (%d models, %.1f MB)", project, st["folder"], st["models"], st["bytes"] / 1e6)
            if opener is not None and b.get("open", True):
                try:
                    opener(st["folder"])
                except OSError:
                    pass
            return {"folder": st["folder"], "models": st["models"], "meshes": st["meshes"], "bytes": st["bytes"]}
        return manage(project, action)

    @app.route("/api/p/<project>/delete", methods=["POST"])
    def api_delete(project):
        def action(pdir, b):
            refuse_if_active(pdir)
            published = publishing.read_state(pdir).get("enabled")
            projects.delete_project(root(), project, recycle)
            log().info("moved project to the Recycle Bin: %s", pdir)
            if published:
                unpublish_deleted()
            return {}
        return manage(project, action)

    def unpublish_deleted():
        """Take deleted projects off the website too (the publisher drops missing folders)."""
        c = get_cfg()
        if publishing.settings(c)["enabled"] and not publishing.problems(c):
            try:
                publisher(c)
            except Exception as e:
                log().error("could not start the publisher: %s", e)

    def publish_info(pdir):
        c = get_cfg()
        st = publishing.read_state(pdir)
        return {"state": st, "site": publishing.site_url(c), "enabled": publishing.settings(c)["enabled"],
                "problems": publishing.problems(c), "url": st.get("url") or ""}

    @app.route("/api/p/<project>/publish", methods=["GET", "POST"])
    def api_publish(project):
        if request.method == "GET":
            try:
                return jsonify(dict({"ok": True}, **publish_info(projects.project_dir(root(), project))))
            except projects.ProjectError as e:
                return jsonify({"ok": False, "error": str(e)}), 404

        def action(pdir, b):
            c = get_cfg()
            if not publishing.settings(c)["enabled"]:
                raise projects.ProjectError("Web 公開はオフです。Rhino のパネル［設定］タブの「Web 公開」で設定してください")
            probs = publishing.problems(c)
            if probs:
                raise projects.ProjectError("Web 公開の設定が足りません: " + " / ".join(probs))
            on = b.get("enabled")
            if on is True:
                refuse_if_active(pdir)
                publishing.write_state(pdir, status="starting", error="")
                publisher(c, enable=[pdir])
            elif on is False:
                publishing.write_state(pdir, status="starting", error="")
                publisher(c, disable=[pdir])
            else:  # update
                if not publishing.read_state(pdir).get("enabled"):
                    raise projects.ProjectError("このプロジェクトは公開されていません")
                refuse_if_active(pdir)
                publishing.write_state(pdir, status="starting", error="")
                publisher(c, rebuild=[pdir])
            log().info("publish %s: %s", {True: "on", False: "off"}.get(on, "update"), pdir)
            return publish_info(pdir)
        return manage(project, action)

    # ---------------------------------------------------------- reviews
    def review_dir(project):
        try:
            return projects.project_dir(root(), project)
        except projects.ProjectError:
            abort(404)

    def review_metrics(project, models=()):
        if project == projects.LEGACY_ID:
            return {}
        try:
            pdir = projects.project_dir(root(), project)
        except projects.ProjectError:
            return {}
        return reviews.review_metrics(review_doc(pdir), [m["id"] for m in models])

    def cloud(pdir):
        """(D1, slug) when the project's comments are shared live with its published page."""
        try:
            return reviews_cloud.connect(get_cfg(), pdir, api=cloud_api or reviews_cloud.API)
        except Exception as e:  # a broken site.json etc. must not break the local UI
            log().error("cloud review settings: %s", e)
            return None

    def share(pdir, fn, errors):
        """Run fn(d1, slug) for a live project; failures are reported, the local change is kept."""
        live = cloud(pdir)
        if not live:
            return
        try:
            fn(*live)
        except (reviews_cloud.CloudError, OSError, KeyError, ValueError) as e:
            log().error("review sync %s: %s", pdir, e)
            errors.append(str(e))

    def review_doc(pdir, errors=None):
        live = cloud(pdir)
        if live:
            try:
                return reviews_cloud.sync(pdir, *live)
            except (reviews_cloud.CloudError, OSError, KeyError, ValueError) as e:
                log().error("review sync %s: %s", pdir, e)
                if errors is not None:
                    errors.append(str(e))
        return reviews.load(pdir)

    @app.route("/api/p/<project>/reviews")
    def api_reviews(project):
        pdir = review_dir(project)
        errors = []
        doc = review_doc(pdir, errors)
        return jsonify(dict(doc, ok=True, summary=reviews.summary(doc), live=bool(cloud(pdir)),
                            cloud_error=errors[0] if errors else None))

    def review_action(project, fn):
        body = mutating_request()
        if body is None:
            return jsonify({"ok": False, "error": "不正なリクエストです"}), 403
        pdir = review_dir(project)
        errors = []
        try:
            result = fn(pdir, body, errors)
        except reviews.ReviewError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except OSError as e:
            log().error("review write failed %s: %s", pdir, e)
            return jsonify({"ok": False, "error": "保存できません: %s" % e}), 500
        doc = reviews.load(pdir)
        return jsonify({"ok": True, "result": result, "summary": reviews.summary(doc), "criteria": doc["criteria"],
                        "cloud_error": errors[0] if errors else None})

    @app.route("/api/p/<project>/reviews/comment", methods=["POST"])
    def api_review_comment(project):
        def action(pdir, b, errors):
            before = None
            if b.get("id"):
                before = next((c for c in reviews.load(pdir)["comments"] if c.get("id") == b["id"]), None)
            res = reviews.put_comment(pdir, b)
            if res is None and before is not None:   # deleted: the deletion travels as a tombstone
                gone = dict(before, updated=reviews.now())
                share(pdir, lambda d1, slug: reviews_cloud.push_comment(d1, slug, gone, deleted=True), errors)
            elif res is not None:
                share(pdir, lambda d1, slug: reviews_cloud.push_comment(d1, slug, res), errors)
            return res
        return review_action(project, action)

    @app.route("/api/p/<project>/reviews/rating", methods=["POST"])
    def api_review_rating(project):
        def action(pdir, b, errors):
            res = reviews.put_rating(pdir, b)
            rec = res or {"model": b.get("model"), "criterion": b.get("criterion"),
                          "author": (b.get("author") or "").strip() or "匿名", "score": 0, "updated": reviews.now()}
            share(pdir, lambda d1, slug: reviews_cloud.push_rating(d1, slug, rec), errors)
            return res
        return review_action(project, action)

    @app.route("/api/p/<project>/reviews/criteria", methods=["POST"])
    def api_review_criteria(project):
        def action(pdir, b, errors):
            res = reviews.put_criteria(pdir, b.get("criteria"))
            republish(pdir)
            return res
        return review_action(project, action)

    @app.route("/api/p/<project>/reviews/import", methods=["POST"])
    def api_review_import(project):
        def action(pdir, b, errors):
            res = reviews.merge(pdir, b.get("payload"))
            log().info("imported reviews into %s: %s", pdir, res)
            share(pdir, lambda d1, slug: reviews_cloud.sync(pdir, d1, slug), errors)
            return res
        return review_action(project, action)

    @app.route("/api/p/<project>/reviews/export")
    def api_review_export(project):
        doc = reviews.load(review_dir(project))
        body = json.dumps(dict(doc, project=project), ensure_ascii=False, indent=1)
        name = "reviews_%s.json" % project
        return Response(body, mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % urllib.parse.quote(name)})

    @app.route("/api/projects/delete", methods=["POST"])
    def api_delete_many():
        body = mutating_request()
        if body is None:
            return jsonify({"ok": False, "error": "不正なリクエストです"}), 403
        gen = generating_dir()
        results, published = {}, False
        for pid in body.get("ids") or []:
            try:
                pdir = projects.project_dir(root(), pid)
                active = projects.recently_active(pdir) if gen is False else bool(gen) and \
                    os.path.normcase(os.path.abspath(gen)) == os.path.normcase(os.path.abspath(pdir))
                if active:
                    raise projects.ProjectError("生成中のため削除できません")
                was_published = publishing.read_state(pdir).get("enabled")
                projects.delete_project(root(), pid, recycle)
                log().info("moved project to the Recycle Bin: %s", pdir)
                results[pid] = None
                published = published or was_published
            except projects.ProjectError as e:
                results[pid] = str(e)
        if published:
            unpublish_deleted()
        failed = {k: v for k, v in results.items() if v}
        return jsonify({"ok": not failed, "deleted": [k for k, v in results.items() if not v], "errors": failed})

    @app.route("/api/p/<project>/models")
    def api_models(project):
        return jsonify(load_models(models_dir_or_404(project)))

    @app.route("/api/bridge/status")
    def api_status():
        try:
            st = bridge().status()
            return jsonify({"ok": True, "gh_document": st.get("gh_document"), "rhino": st.get("rhino"),
                            "busy": st.get("busy"), "run": st.get("run")})
        except BridgeError as e:
            return jsonify({"ok": False, "error": str(e)})

    @app.route("/api/p/<project>/restore", methods=["POST"])
    def api_restore(project):
        c = get_cfg()
        body = request.get_json(silent=True) or {}
        model_id, view = body.get("model_id") or "", body.get("view")
        p = os.path.join(models_dir_or_404(project), os.path.basename(model_id), "params.json")
        if not os.path.isfile(p):
            return jsonify({"ok": False, "error": "モデルが見つかりません: %s" % model_id}), 404
        with open(p, "r", encoding="utf-8") as f:
            rec = json.load(f)
        vdef = (rec.get("views") or {}).get(view) or c["views"].get(view)
        if vdef is None:
            return jsonify({"ok": False, "error": "未定義の視点: %s" % view}), 400
        values = restore_values(rec, c.get("restore_scope", "all_sliders"), c["seed_params"])
        rematched = []
        try:
            values, rematched = remap_sliders(values, rec.get("sliders") or [], bridge().params()["sliders"])
        except (BridgeError, KeyError, TypeError) as e:  # only a convenience: restore by GUID as before
            log().warning("slider remap skipped: %s", e)
        try:
            res = bridge().restore(values, view, vdef)
        except BridgeError as e:
            log().error("restore %s/%s/%s failed: %s", project, model_id, view, e)
            return jsonify({"ok": False, "error": str(e)}), 502
        log().info("restored %s/%s view=%s solve=%.2fs missing=%s rematched=%s", project, model_id, view,
                   res.get("solve_sec") or 0, res.get("missing"), [m["name"] for m in rematched])
        return jsonify({"ok": True, "model_id": model_id, "view": view, "solve_sec": res.get("solve_sec"),
                        "missing": res.get("missing", []), "clamped": res.get("clamped", []), "rematched": rematched,
                        "gh_errors": res.get("gh_errors", []), "viewport": (res.get("view") or {}).get("viewport")})

    return app


def _code_stamp():
    """Newest modification time of the server's Python code."""
    stamp = 0.0
    for sub in ("web_explorer", "common"):
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), sub)
        for name in os.listdir(folder):
            if name.endswith(".py"):
                try:
                    stamp = max(stamp, os.path.getmtime(os.path.join(folder, name)))
                except OSError:
                    pass
    return stamp


def _restart_self(argv):
    """Start a fresh server (it waits for this one to free the port), then leave."""
    import subprocess
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)) \
        if sys.platform == "win32" else 0
    subprocess.Popen([sys.executable, "-X", "utf8", os.path.abspath(__file__)] + list(argv) + ["--wait-port"],
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
                     env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    threading.Timer(0.5, os._exit, args=(0,)).start()  # after the response went out


def _port_in_use(host, port):
    try:
        with socket.create_connection(("127.0.0.1" if host in ("0.0.0.0", "::") else host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _refresh_published_pages(cfg, spawn=None):
    """After an app update the published pages would keep the old look until each project is published
    again: rebuild them all in the background (publish.py does nothing when they are current)."""
    log = get_logger("ghde.web", cfg, "web.log")
    try:
        from web_explorer import publish
        if publish.outdated(cfg):
            (spawn or publishing.spawn)(cfg, python=sys.executable)
            log.info("published pages are from an older app: rebuilding them")
            return True
    except Exception as e:  # the local server starts regardless
        log.error("could not check the published pages: %s", e)
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="GH Design Explorer - web contact sheet")
    ap.add_argument("--data-dir", help="出力先フォルダ (既定: config.json の data_dir)")
    ap.add_argument("--open", help="起動後 (または既に起動中なら即座に) ブラウザで開く URL")
    ap.add_argument("--port", type=int, help="ポート (既定: config.json の web.port)")
    ap.add_argument("--wait-port", action="store_true", help=argparse.SUPPRESS)  # restart: wait for the old server
    args = ap.parse_args(argv)
    argv = sys.argv[1:] if argv is None else argv
    cfg = load_config()
    host, port = cfg["web"]["host"], int(args.port or cfg["web"]["port"])
    if args.wait_port:
        end = time.time() + 20
        while _port_in_use(host, port) and time.time() < end:
            time.sleep(0.3)
    if args.open and _port_in_use(host, port):
        webbrowser.open(args.open)  # a server is already running: just open the page
        return 0
    if args.open:
        threading.Timer(1.0, webbrowser.open, args=(args.open,)).start()
    # request log / server errors -> web.log (written per line, the log folder is never locked)
    wz = get_logger("werkzeug", cfg, "web.log")
    wz.setLevel(logging.WARNING)
    keep = [a for a in argv if a != "--wait-port"]
    keep = [a for i, a in enumerate(keep) if a != "--open" and (i == 0 or keep[i - 1] != "--open")]
    _refresh_published_pages(cfg)
    create_app(data_dir=os.path.abspath(args.data_dir) if args.data_dir else None,
               restarter=lambda: _restart_self(keep)).run(
        host=host, port=port, debug=False, threaded=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
