"""Generation runner shared by the settings panel and the Rhino commands.

start() runs gh_engine.generate on a background thread through the in-process
bridge, shows a progress meter in Rhino's status bar, informs listeners (the
panel) and sends completion notifications. One run at a time.
"""
import os
import threading
import time

import System
import Rhino

from common import notifications, projects, publishing, reviews_cloud
from common.config import get_logger, load_config
from gh_engine import generate
from rhino_bridge import _state, notify, server


def _ui(fn):
    Rhino.RhinoApp.InvokeOnUiThread(System.Action(fn))


def _listeners():
    if getattr(_state, "listeners", None) is None:
        _state.listeners = []
    return _state.listeners


def add_listener(fn):
    _listeners().append(fn)


def remove_listener(fn):
    try:
        _listeners().remove(fn)
    except ValueError:
        pass


def _emit(event, data):
    """Call listeners on the UI thread: fn(event, data), event in start / progress / done."""
    def run():
        for fn in list(_listeners()):
            try:
                fn(event, data)
            except Exception:
                remove_listener(fn)  # e.g. a closed panel
    _ui(run)


def is_running():
    t = getattr(_state, "gen_thread", None)
    return t is not None and t.is_alive()


def stopping():
    """A stop was requested and the run has not ended yet."""
    ev = getattr(_state, "stop_flag", None)
    return is_running() and ev is not None and ev.is_set()


def stop():
    ev = getattr(_state, "stop_flag", None)
    if is_running() and ev is not None:
        ev.set()
        return True
    return False


PUSH_EVERY = 20  # seconds between progress uploads to the published site's status page


def _tracker(cfg, base, log):
    """(update, finish): keep _state.run (bridge /status -> web UI) and the published status page current.

    Uploads run on their own thread, so a slow network never slows the generation down."""
    t0 = time.time()
    box = {"at": 0.0, "thread": None, "warned": False}

    def send(st):
        try:
            reviews_cloud.push_status(cfg, st)
        except Exception as e:
            if not box["warned"]:  # once per run, not every 20 s
                box["warned"] = True
                log.warning("公開サイトの進捗ページを更新できません: %s", e)

    def push(st, final=False):
        t = box["thread"]
        if final:
            if t is not None:
                t.join(30)  # an older upload must not land after the final one
            return send(st)
        if (t is not None and t.is_alive()) or time.time() - box["at"] < PUSH_EVERY:
            return
        box["at"] = time.time()
        box["thread"] = threading.Thread(target=send, args=(st,), name="ghde-status", daemon=True)
        box["thread"].start()

    def with_estimate(st):
        e = box.get("est")
        if e:  # history-based (generate.estimate_plans) beats the plain average of this run
            st.update(remaining=e["remaining"], eta=time.time() + e["remaining"], eta_basis=e["basis"])
        return st

    def update(done, total, msg):
        st = notifications.run_status(dict(base, status="running", message=msg), t0, done, total)
        st["failed"] = (getattr(_state, "run", None) or {}).get("failed", 0) + ("失敗" in msg)
        _state.run = with_estimate(st)
        push(st)
        return st

    def estimate(e):
        """generate.run's estimate callback: before the first model it is the only figure there is."""
        box["est"] = e
        if (getattr(_state, "run", None) or {}).get("done") == 0:
            _state.run = with_estimate(dict(_state.run))
            _emit("progress", _state.run)

    def finish(result):
        st = dict(getattr(_state, "run", None) or notifications.run_status(base, t0, 0, result.get("planned", 0)))
        st.update({k: result[k] for k in ("status", "ok", "failed", "error", "elapsed") if k in result},
                  updated=time.time(), remaining=0, message="")
        st.pop("eta", None)
        _state.run = st
        push(st, final=True)

    _state.run = notifications.run_status(dict(base, status="running", message="開始", failed=0), t0, 0,
                                          base.get("total", 0))
    push(_state.run)
    return update, finish, estimate


def ensure_bridge():
    if getattr(_state, "bridge", None) is None:
        server.start()
    return _state.bridge


def start(cfg=None, trial=False):
    """Start a generation run into a new project with cfg (default: saved config.json). Returns the project folder.
    (Adding to an existing project, retries included: start_update.)
    trial    : 試し撮り - one model with the current sliders into projects.TRIAL_ID (replaced each time),
               to look at the web pages before a run: no notification, no publishing, not in the project list.

    Raises RuntimeError with a user-facing message if it cannot start.
    """
    if is_running():
        raise RuntimeError("生成は既に実行中です（GHDEStop で停止できます）")
    cfg = cfg or load_config()
    log = get_logger("ghde.panel", cfg, "panel.log")
    bridge = ensure_bridge()
    if trial:
        # publishing off: the trial never reaches the published site or its progress page
        cfg = dict(cfg, project_name="試し撮り: %s" % cfg.get("project_name"),
                   publish=dict(cfg.get("publish") or {}, enabled=False))
    # a trial is for looking at the web pages: always with its images
    opts = generate.options_from_config(cfg, trial=True if trial else None, values_only=False if trial else None)
    try:
        total = generate.plan_count(cfg, opts)
    except ValueError as e:
        raise RuntimeError(str(e))
    try:
        project_dir = projects.create_trial(cfg) if trial else projects.create_project(cfg)
    except (OSError, projects.ProjectError) as e:
        raise RuntimeError("プロジェクトフォルダを作成できません: %s" % e)
    if not trial:  # the panel's open-folder button follows the last real run
        _state.last_project = project_dir
    stop_flag = threading.Event()
    _state.stop_flag = stop_flag
    url = projects.project_url(cfg, project_dir)
    t0 = time.time()
    track, finish, estimate = _tracker(cfg, {"kind": "generate", "label": "生成", "project": project_dir,
                                             "total": total, "project_name": cfg.get("project_name")}, log)

    def meter_start():
        try:
            Rhino.UI.StatusBar.ShowProgressMeter(0, max(total, 1), "GHDE 生成中", True, True)
        except Exception:
            pass

    def progress(done, n, msg):
        def upd():
            try:
                Rhino.UI.StatusBar.UpdateProgressMeter(min(done, n), True)
            except Exception:
                pass
        _ui(upd)
        _emit("progress", track(done, n, msg))

    def work():
        result = {"project_name": cfg.get("project_name"), "folder": project_dir, "url": url,
                  "ok": 0, "failed": 0, "planned": total, "trial": trial}
        try:
            ok, fail = generate.run(cfg, opts, client=server.LocalClient(bridge), progress=progress,
                                    should_stop=stop_flag.is_set, project_dir=project_dir, estimate=estimate)
            result.update(ok=ok, failed=fail, status="stopped" if stop_flag.is_set() else "done")
        except Exception as e:
            result.update(status="error", error=str(e).splitlines()[0] if str(e) else repr(e))
            log.error("generation failed: %s", e)
        info = projects.read_project_json(project_dir)
        result["planned"] = info.get("planned", total)
        result["elapsed"] = time.time() - t0
        finish(result)

        def meter_end():
            try:
                Rhino.UI.StatusBar.HideProgressMeter()
            except Exception:
                pass
        _ui(meter_end)
        _emit("done", result)
        if not trial:
            notify.notify_finished(cfg, result, log)
        publishing.after_run(cfg, project_dir, "generate", result["status"], log)

    _ui(meter_start)
    t = threading.Thread(target=work, name="ghde-generate", daemon=True)
    _state.gen_thread = t
    t.start()
    log.info("生成を開始しました: %s", project_dir)
    _emit("start", {"project": project_dir, "total": total, "url": url})
    Rhino.RhinoApp.WriteLine("[GHDE] 生成を開始しました: %s（%d 個）" % (project_dir, total))
    return project_dir


def start_metrics(project, cfg=None, metrics=True, meshes=False):
    """Backfill an existing project (background thread): evaluation metrics and/or 3D meshes.

    project: folder name (or path) of a project in the output folder. Returns its folder.
    """
    if is_running():
        raise RuntimeError("生成または計算が実行中です（GHDEStop で停止できます）")
    cfg = cfg or load_config()
    if metrics and not meshes and not cfg.get("metrics"):
        raise RuntimeError("評価指標が設定されていません。パネルの［評価指標］タブで選んで保存してください")
    names = list(metrics) if isinstance(metrics, (list, tuple)) else None  # only these metrics
    if names is not None and not names and not meshes:
        raise RuntimeError("計算する評価指標を選んでください")
    metrics = bool(metrics and cfg.get("metrics"))
    label = "評価指標" if metrics and not meshes else ("3Dメッシュ" if meshes and not metrics else "評価指標・3Dメッシュ")
    try:  # only projects inside the output folder
        project_dir = projects.project_dir(projects.output_root(cfg), os.path.basename(project.rstrip("/\\")))
    except projects.ProjectError as e:
        raise RuntimeError(str(e))
    log = get_logger("ghde.panel", cfg, "panel.log")
    bridge = ensure_bridge()
    stop_flag = threading.Event()
    _state.stop_flag = stop_flag
    n = len([m for m in os.listdir(os.path.join(project_dir, projects.IMAGES))
             if os.path.isfile(os.path.join(project_dir, projects.IMAGES, m, "params.json"))])
    info = projects.read_project_json(project_dir)
    t0 = time.time()
    track, finish, _ = _tracker(cfg, {"kind": "metrics" if not meshes else "meshes", "label": label, "project": project_dir,
                                      "total": n, "project_name": info.get("project_name") or os.path.basename(project_dir),
                                      "public_url": publishing.read_state(project_dir).get("url")}, log)

    def progress(done, total, msg):
        def upd():
            try:
                Rhino.UI.StatusBar.UpdateProgressMeter(min(done, total), True)
            except Exception:
                pass
        _ui(upd)
        _emit("progress", track(done, total, label + ": " + msg))

    def work():
        result = {"kind": "metrics" if not meshes else "meshes", "label": label,
                  "project_name": info.get("project_name") or os.path.basename(project_dir), "folder": project_dir,
                  "url": projects.project_url(cfg, project_dir) + ("map" if not meshes else ""),
                  "ok": 0, "failed": 0, "planned": n}
        try:
            ok, fail, stopped = generate.compute_metrics(cfg, project_dir, server.LocalClient(bridge),
                                                         progress=progress, should_stop=stop_flag.is_set,
                                                         metrics=names or metrics, meshes=meshes)
            result.update(ok=ok, failed=fail, status="stopped" if stopped else "done")
        except Exception as e:
            result.update(status="error", error=str(e).splitlines()[0] if str(e) else repr(e))
            log.error("metric computation failed: %s", e)
        result["elapsed"] = time.time() - t0
        finish(result)
        _ui(lambda: Rhino.UI.StatusBar.HideProgressMeter())
        _emit("done", result)
        notify.notify_finished(cfg, result, log)
        publishing.after_run(cfg, project_dir, "metrics", result["status"], log)

    _ui(lambda: Rhino.UI.StatusBar.ShowProgressMeter(0, max(n, 1), "GHDE " + label, True, True))
    t = threading.Thread(target=work, name="ghde-metrics", daemon=True)
    _state.gen_thread = t
    _state.last_project = project_dir
    t.start()
    _emit("start", {"project": project_dir, "total": n, "url": projects.project_url(cfg, project_dir)})
    Rhino.RhinoApp.WriteLine("[GHDE] %sを作成しています: %s（%d モデル）" % (label, project_dir, n))
    return project_dir


def start_update(project, cfg=None, metrics=None, views=None, meshes=False, context=False, retry=False, add=False):
    """既存のプロジェクトに追加 (background thread), in one run and this order:
    the existing models (metrics: names / views: keys / meshes: "missing" or "all" / context: bool, one GH solve
    per model for all of them), then retry: the failed models again, then add: new models with cfg["generation"].

    Returns the project folder. Raises RuntimeError with a user-facing message if it cannot start.
    """
    if is_running():
        raise RuntimeError("生成または計算が実行中です（GHDEStop で停止できます）")
    cfg = cfg or load_config()
    try:  # only projects inside the output folder
        project_dir = projects.project_dir(projects.output_root(cfg), os.path.basename(project.rstrip("/\\")))
    except projects.ProjectError as e:
        raise RuntimeError(str(e))
    backfill = bool(metrics or views or meshes or context)
    if not (backfill or retry or add):
        raise RuntimeError("追加するものにチェックを入れてください")
    try:
        retry_rows = generate.failed_values(project_dir, cfg["seed_params"]) if retry else []
        if retry and not retry_rows:
            raise ValueError("作り直す失敗した案はありません")
        # models made again or added follow the project: images, or values only
        values_only = bool(projects.read_project_json(project_dir).get("values_only"))
        add_opts = generate.options_from_config(cfg, append=True, values_only=values_only) if add else None
        if add:
            generate.check_append(project_dir, cfg["seed_params"])
        if views:
            generate.capture_options(cfg, views)
        n_add = generate.plan_count(cfg, add_opts) if add else 0
    except ValueError as e:
        raise RuntimeError(str(e))
    n_old = len([m for m in os.listdir(os.path.join(project_dir, projects.IMAGES))
                 if os.path.isfile(os.path.join(project_dir, projects.IMAGES, m, "params.json"))]) if backfill else 0
    total = n_old + len(retry_rows) + n_add
    log = get_logger("ghde.panel", cfg, "panel.log")
    bridge = ensure_bridge()
    stop_flag = threading.Event()
    _state.stop_flag = stop_flag
    info = projects.read_project_json(project_dir)
    name = info.get("project_name") or os.path.basename(project_dir)
    label = "既存の案に追加"
    t0 = time.time()
    track, finish, _ = _tracker(cfg, {"kind": "update", "label": label, "project": project_dir, "total": total,
                                      "project_name": name,
                                      "public_url": publishing.read_state(project_dir).get("url")}, log)

    def phase(offset, what):
        def progress(done, n, msg):
            def upd():
                try:
                    Rhino.UI.StatusBar.UpdateProgressMeter(min(offset + done, total), True)
                except Exception:
                    pass
            _ui(upd)
            _emit("progress", track(offset + done, total, "%s: %s" % (what, msg)))
        return progress

    def work():
        result = {"kind": "update", "label": label, "project_name": name, "folder": project_dir,
                  "url": projects.project_url(cfg, project_dir), "ok": 0, "failed": 0, "planned": total}
        client = server.LocalClient(bridge)
        try:
            done = 0
            if backfill:
                ok, fail, _ = generate.compute_metrics(cfg, project_dir, client, progress=phase(0, "既存の案"),
                                                       should_stop=stop_flag.is_set, metrics=metrics or False,
                                                       meshes=meshes, views=views, context=context)
                result.update(ok=result["ok"] + ok, failed=result["failed"] + fail)
                done = n_old
            for opts, what, n in ((generate.options_from_config(cfg, values=retry_rows, values_only=values_only),
                                   "作り直し", len(retry_rows)),
                                  (add_opts, "案の追加", n_add)):
                if n and not stop_flag.is_set():
                    ok, fail = generate.run(cfg, opts, client=client, progress=phase(done, what),
                                            should_stop=stop_flag.is_set, project_dir=project_dir)
                    result.update(ok=result["ok"] + ok, failed=result["failed"] + fail)
                    done += n
            result["status"] = "stopped" if stop_flag.is_set() else "done"
        except Exception as e:
            result.update(status="error", error=str(e).splitlines()[0] if str(e) else repr(e))
            log.error("update of an existing project failed: %s", e)
        result["elapsed"] = time.time() - t0
        finish(result)
        _ui(lambda: Rhino.UI.StatusBar.HideProgressMeter())
        _emit("done", result)
        notify.notify_finished(cfg, result, log)
        publishing.after_run(cfg, project_dir, "update", result["status"], log)

    _ui(lambda: Rhino.UI.StatusBar.ShowProgressMeter(0, max(total, 1), "GHDE " + label, True, True))
    t = threading.Thread(target=work, name="ghde-update", daemon=True)
    _state.gen_thread = t
    _state.last_project = project_dir
    t.start()
    _emit("start", {"project": project_dir, "total": total, "url": projects.project_url(cfg, project_dir)})
    Rhino.RhinoApp.WriteLine("[GHDE] 既存の案に追加しています: %s（%d 件）" % (project_dir, total))
    return project_dir
