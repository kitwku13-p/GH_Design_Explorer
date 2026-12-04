"""Rhino Bridge - local HTTP API running inside Rhino (127.0.0.1 only).

HTTP handlers run on background threads; every Rhino/Grasshopper call is
marshalled to the UI thread with RhinoApp.InvokeOnUiThread, one job at a
time, so the UI thread is never blocked by waiting on the network and solves
never overlap captures.

Endpoints (JSON):
  GET  /status
  GET  /params
  POST /apply     {"values": {guid: number}, "metrics"?: [metric spec]}
  POST /compute_metrics {"project": folder, "metrics"?: bool, "meshes"?: bool}   (backfill an existing project)
  POST /export_mesh     {"path", "max_faces"?, "origin"?, "sources"?}   current GH geometry -> .glb
  POST /export_context  {"path", "origin", "margin"?}        Rhino objects around the model -> .glb
  POST /scope     {"keep": [GH guids] | null, "preview"?: bool}   solve only what keep needs (null: all again)
  /capture also accepts "mesh": {"max_faces", "origin"} to write model.glb next to the images.
  POST /capture   {"out_dir": str, "views": [names], "view_defs"?: {name: def},
                   "width"?, "height"?, "format"?, "display_mode"?, "margin"?}
  POST /set_view  {"view": name, "view_def"?: def}
  POST /restore   {"values": {...}, "view": name, "view_def"?: def}

Optional keys override config.json; config.json is re-read when it changes.
  POST /shutdown
"""
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import System
import Rhino

from common.config import CONFIG_PATH, get_logger, load_config
from gh_engine import gh_params
from rhino_bridge import _state, capture, meshing

VERSION = "1.0.0"


UI_GAP = 0.03  # seconds after each UI-thread job (a few per model: ~0.1 s per model)


class Busy(Exception):
    pass


class UiDispatcher:
    """Run callables on the Rhino UI thread, serialised by a lock.

    The lock is released by the UI-thread wrapper itself, so a job that
    outlives the HTTP timeout still blocks the next job until it finishes.
    """

    def __init__(self, timeout):
        self.timeout = timeout
        self.lock = threading.Lock()
        self.current = None

    def run(self, label, fn, wait_lock=30):
        if not self.lock.acquire(timeout=wait_lock):
            raise Busy("Rhino は処理中です (%s)" % self.current)
        self.current = label
        done = threading.Event()
        box = {}

        def wrapper():
            try:
                box["result"] = fn()
            except Exception as e:
                box["error"] = e
                box["trace"] = traceback.format_exc()
            finally:
                self.current = None
                self.lock.release()
                done.set()

        try:
            Rhino.RhinoApp.InvokeOnUiThread(System.Action(wrapper))
        except Exception:
            self.current = None
            self.lock.release()
            raise
        if not done.wait(self.timeout):
            raise TimeoutError("UI スレッド処理がタイムアウトしました (%s, %ss)" % (label, self.timeout))
        time.sleep(UI_GAP)  # leave the UI thread idle so clicks and tab switches get through before the next job
        if "error" in box:
            raise RuntimeError("%s\n%s" % (box["error"], box.get("trace", "")))
        return box["result"]


class Bridge:
    def __init__(self, cfg, log):
        self._cfg = cfg
        self._cfg_mtime = _mtime(CONFIG_PATH)
        self.log = log
        self.ui = UiDispatcher(cfg["bridge"].get("ui_timeout_sec", 180))
        self.last_bbox = None
        self._scope_restore = None  # unlocks what /scope locked

    @property
    def cfg(self):
        """config.json, re-read whenever the file changes (settings panel / manual edits)."""
        m = _mtime(CONFIG_PATH)
        if m != self._cfg_mtime:
            try:
                self._cfg = load_config()
                self._cfg_mtime = m
                self.log.info("config.json を再読込しました")
            except (OSError, ValueError) as e:
                self.log.error("config.json の再読込に失敗 (前の設定を使用): %s", e)
        return self._cfg

    # ---- helpers (UI thread) -------------------------------------------
    def _doc(self):
        return gh_params.find_document(self.cfg.get("gh_document"))

    def _rhino_doc(self):
        d = Rhino.RhinoDoc.ActiveDoc
        if d is None:
            raise RuntimeError("Rhino ドキュメントが開かれていません")
        return d

    def _bbox(self, gd):
        bb = gh_params.preview_bbox(gd)
        if bb.IsValid:
            self.last_bbox = bb
            return bb
        if self.last_bbox is not None:
            return self.last_bbox
        raise capture.CaptureError("GH プレビューの範囲が取得できません")

    def _apply(self, values, metrics=None):
        gd = self._doc()
        t0 = time.time()
        rep = gh_params.set_values(gd, values, solve=True)
        rep["solve_sec"] = round(time.time() - t0, 2)
        if metrics:  # read right after the solve, in the same UI-thread job
            rep["metrics"], rep["metric_errors"] = gh_params.read_metrics(gd, metrics)
        rep["sliders"] = gh_params.list_sliders(gd)
        rep["gh_errors"] = gh_params.runtime_errors(gd)
        rep["gh_document"] = gd.FilePath
        bb = gh_params.preview_bbox(gd)
        if bb.IsValid:
            self.last_bbox = bb
        rep["bbox"] = capture.bbox_to_list(bb)
        return rep

    def _set_view(self, view, vdef=None):
        vdef = vdef or self.cfg["views"].get(view)
        if vdef is None:
            raise ValueError("未定義の視点: %s" % view)
        cap = self.cfg["capture"]
        gd = self._doc()
        name = capture.set_view(self._rhino_doc(), self._bbox(gd), vdef,
                                cap.get("view"), cap.get("margin", 0.9), cap.get("display_mode"))
        return {"viewport": name, "view": view}

    # ---- endpoint implementations (called from HTTP threads) -----------
    def status(self, _body):
        def job():
            info = {"version": VERSION, "rhino": str(Rhino.RhinoApp.Version)}
            try:
                info["gh_document"] = gh_params.doc_info(self._doc())
            except Exception as e:
                info["gh_document"] = None
                info["gh_error"] = str(e)
            return info
        # project folder of a generation started from the panel (read without the UI thread)
        t = getattr(_state, "gen_thread", None)
        generating = getattr(_state, "last_project", None) if t is not None and t.is_alive() else None
        try:
            res = self.ui.run("status", job, wait_lock=1)
            res["busy"] = None
        except Busy:  # alive, just occupied by a solve/capture
            res = {"version": VERSION, "busy": self.ui.current or "job"}
        res["generating"] = generating
        res["run"] = getattr(_state, "run", None)  # progress, speed and ETA of the latest run (runner._tracker)
        return res

    def params(self, _body):
        def job():
            gd = self._doc()
            return {"sliders": gh_params.list_sliders(gd), "seed_params": self.cfg["seed_params"],
                    "selected": gh_params.selected_slider_guids(gd),
                    "gh_document": gh_params.doc_info(gd)}
        return self.ui.run("params", job)

    def apply(self, body):
        values = body.get("values") or {}
        metrics = body.get("metrics")
        res = self.ui.run("apply", lambda: self._apply(values, metrics))
        self.log.info("apply %s -> solve %.2fs, errors=%d missing=%s", values, res["solve_sec"],
                      len(res["gh_errors"]), res["missing"])
        return res

    def capture(self, body):
        out_dir = body["out_dir"]
        cfg = self.cfg
        names = body.get("views") or cfg["view_order"]
        vdefs = dict(cfg["views"])
        vdefs.update(body.get("view_defs") or {})
        cap = dict(cfg["capture"])
        for k in ("width", "height", "format", "display_mode", "margin", "view"):
            if body.get(k) is not None:
                cap[k] = body[k]

        def job():
            gd = self._doc()
            files, errors = capture.capture_views(
                self._rhino_doc(), self._bbox(gd), vdefs, names, out_dir,
                int(cap.get("width", 800)), int(cap.get("height", 600)), cap.get("view"),
                cap.get("display_mode"), float(cap.get("margin", 0.9)), cap.get("format", "png"), gd)
            res = {"files": files, "errors": errors}
            mesh = body.get("mesh")
            if mesh:  # same solved state as the images
                try:
                    path = os.path.join(out_dir, "model.glb")
                    res["mesh_stats"] = meshing.export_model(gd, path, int(mesh.get("max_faces") or 80000),
                                                             mesh.get("origin"), mesh.get("sources"))
                    files["mesh"] = path
                except Exception as e:
                    errors["mesh"] = str(e)
            return res
        res = self.ui.run("capture", job)
        if res["errors"]:
            self.log.error("capture errors in %s: %s", out_dir, res["errors"])
        if not [k for k in res["files"] if k != "mesh"]:
            raise RuntimeError("全視点の撮影に失敗しました: %s" % res["errors"])
        return res

    def compute_metrics(self, body):
        from rhino_bridge import runner  # runner imports this module
        folder = runner.start_metrics(body.get("project") or "", metrics=body.get("metrics", True),
                                      meshes=body.get("meshes", False))
        return {"project": folder}

    def scope(self, body):
        """Partial solve for a backfill: lock what body["keep"] does not need; keep null unlocks again."""
        def job():
            if self._scope_restore is not None:
                restore, self._scope_restore = self._scope_restore, None
                restore()
            if body.get("keep") is None:
                return {"restored": True}
            self._scope_restore, st = gh_params.solve_scope(self._doc(), body["keep"], bool(body.get("preview")))
            self.log.info("部分計算: %s", st)
            return st
        return self.ui.run("scope", job)

    def export_mesh(self, body):
        def job():
            return meshing.export_model(self._doc(), body["path"], int(body.get("max_faces") or 80000),
                                        body.get("origin"), body.get("sources"))
        return self.ui.run("export_mesh", job)

    def export_context(self, body):
        def job():
            gd = self._doc()
            return meshing.export_context(self._rhino_doc(), body["path"], self._bbox(gd), body["origin"],
                                          float(body.get("margin") or 0.6))
        return self.ui.run("export_context", job)

    def set_view(self, body):
        return self.ui.run("set_view", lambda: self._set_view(body["view"], body.get("view_def")))

    def restore(self, body):
        values = body.get("values") or {}
        view = body.get("view")
        vdef = body.get("view_def")

        def job():
            rep = self._apply(values)
            if view:
                rep["view"] = self._set_view(view, vdef)
            return rep
        res = self.ui.run("restore", job)
        self.log.info("restore view=%s -> solve %.2fs missing=%s", view, res["solve_sec"], res["missing"])
        return res


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


class LocalClient:
    """Same interface as common.bridge_client.BridgeClient, but calls the
    in-process Bridge directly (used by the settings panel's generator thread)."""

    def __init__(self, bridge):
        self.b = bridge

    def _ok(self, res):
        res["ok"] = True
        return res

    def status(self, timeout=5):
        return self._ok(self.b.status({}))

    def params(self):
        return self._ok(self.b.params({}))

    def apply(self, values, metrics=None):
        return self._ok(self.b.apply({"values": values, "metrics": metrics}))

    def capture(self, out_dir, views=None, **opts):
        body = {"out_dir": out_dir, "views": views}
        body.update(opts)
        return self._ok(self.b.capture(body))

    def restore(self, values, view, view_def=None):
        return self._ok(self.b.restore({"values": values, "view": view, "view_def": view_def}))

    def export_mesh(self, path, max_faces=None, origin=None, sources=None):
        return self._ok(self.b.export_mesh({"path": path, "max_faces": max_faces, "origin": origin,
                                            "sources": sources}))

    def export_context(self, path, origin, margin=None):
        return self._ok(self.b.export_context({"path": path, "origin": origin, "margin": margin}))

    def scope(self, keep, preview=False):
        return self._ok(self.b.scope({"keep": keep, "preview": preview}))


def make_handler(bridge):
    routes = {
        ("GET", "/status"): bridge.status,
        ("GET", "/params"): bridge.params,
        ("POST", "/apply"): bridge.apply,
        ("POST", "/capture"): bridge.capture,
        ("POST", "/set_view"): bridge.set_view,
        ("POST", "/restore"): bridge.restore,
        ("POST", "/compute_metrics"): bridge.compute_metrics,
        ("POST", "/export_mesh"): bridge.export_mesh,
        ("POST", "/export_context"): bridge.export_context,
        ("POST", "/scope"): bridge.scope,
    }
    hosts = {"127.0.0.1", "localhost", str(bridge.cfg["bridge"]["host"]).lower()}

    class Handler(BaseHTTPRequestHandler):
        def _trusted(self, method):
            """Local non-browser clients only (BridgeClient): blocks cross-site requests and DNS rebinding."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            if host not in hosts or self.headers.get("Origin") is not None:
                return False
            # a browser cannot send application/json cross-site without a CORS preflight, which is never granted
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            return method != "POST" or ctype == "application/json"

        def _send(self, code, obj):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (ConnectionError, OSError):
                # the client gave up (e.g. a short status timeout while GH was solving) - nothing to answer
                self.close_connection = True

        def _drain(self):
            # answering with the body unread makes Windows reset the connection, so the client may lose the
            # answer (WinError 10053); a refused request is read (up to 1 MiB) and the connection closed
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 1 << 20)
                if n > 0:
                    self.rfile.read(n)
            except (ValueError, OSError):
                pass
            self.close_connection = True

        def _dispatch(self, method):
            path = self.path.split("?")[0]
            if not self._trusted(method):
                self._drain()
                self._send(403, {"ok": False, "error": "forbidden: %s %s" % (method, path)})
                return
            if method == "POST" and path == "/shutdown":
                self._send(200, {"ok": True})
                threading.Thread(target=stop, daemon=True).start()
                return
            fn = routes.get((method, path))
            if fn is None:
                self._drain()
                self._send(404, {"ok": False, "error": "not found: %s %s" % (method, path)})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                res = fn(body)
                res["ok"] = True
                self._send(200, res)
            except Busy as e:
                self._send(409, {"ok": False, "error": str(e)})
            except Exception as e:
                bridge.log.error("%s %s failed: %s", method, path, e)
                self._send(500, {"ok": False, "error": str(e).splitlines()[0] if str(e) else repr(e)})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def log_message(self, fmt, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    # on Windows SO_REUSEADDR lets a second listener share a port already in use (another Rhino, another app),
    # so requests went to either at random: without it the bind fails and the clash is reported
    allow_reuse_address = False


def start():
    cfg = load_config()
    log = get_logger("ghde.bridge", cfg, "bridge.log")
    stop()
    bridge = Bridge(cfg, log)
    host, port = cfg["bridge"]["host"], cfg["bridge"]["port"]
    srv = Server((host, port), make_handler(bridge))
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, name="ghde-bridge", daemon=True)
    t.start()
    _state.server, _state.thread, _state.bridge = srv, t, bridge
    log.info("GH Design Explorer bridge v%s listening on http://%s:%d", VERSION, host, port)
    return "http://%s:%d" % (host, port)


def stop():
    srv = _state.server
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        _state.server = _state.thread = _state.bridge = None
        return True
    return False


def is_running():
    return _state.server is not None
