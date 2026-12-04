"""Grasshopper Generation Engine - batch driver.

Varies the user-selected sliders (config "seed_params") through the Rhino
Bridge, captures the user-selected views and stores images + parameters (no 3D
geometry). Every run creates its own project folder (see common/projects.py):
<data_dir>/<project_name>_<YYYYMMDD_HHMMSS>/{images,logs,...}.

Runs either as a CLI in normal CPython (talks HTTP to the bridge) or inside
Rhino from the settings panel (in-process client, background thread).

Examples (defaults come from config.json "generation"):
  py gh_engine/generate.py --count 30
  py gh_engine/generate.py --count 20 --mode sequential --start 1
  py gh_engine/generate.py --values "10,50,100" "23,50,100"   # explicit, seed_params order
  py gh_engine/generate.py --mode grid                        # seed_params "values"/"group": crossed lists
  py gh_engine/generate.py --mode grid --into <project folder> # add the models to an existing project
  py gh_engine/generate.py --count 10 --vary Seed_Random --views iso,top --out D:/ghde_out --project roofA
"""
import argparse
import datetime
import itertools
import json
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import eta, projects  # noqa: E402
from common.bridge_client import BridgeClient, BridgeError  # noqa: E402
from common.config import get_file_logger, load_config  # noqa: E402

MAX_CONSECUTIVE_FAILURES = 5


class Stopped(Exception):
    pass


# ---------------------------------------------------------------- planning
def param_range(p, slider):
    """Effective range: the user's min/max if given, clipped to the slider's range."""
    lo, hi = slider["min"], slider["max"]
    if p.get("min") is not None:
        lo = max(lo, float(p["min"]))
    if p.get("max") is not None:
        hi = min(hi, float(p["max"]))
    if lo > hi:
        raise ValueError("%s: 範囲が不正です (min %s > max %s)" % (p["name"], lo, hi))
    return lo, hi


def is_integer_slider(slider):
    return slider.get("type") in ("Integer", "Even", "Odd") or slider.get("decimals", 0) == 0


def _round(slider, v):
    return int(round(v)) if is_integer_slider(slider) else round(v, int(slider.get("decimals", 3)))


def parse_values(text):
    """A value list as typed in the panel: "25,50,75" and integer ranges "1-10" (mixable). [] if blank."""
    out = []
    for part in str(text or "").replace("、", ",").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(-?\d+)\s*-\s*(-?\d+)$", part)
        try:
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                out.extend(range(a, b + 1) if a <= b else range(a, b - 1, -1))
            else:
                out.append(float(part))
        except ValueError:
            raise ValueError("値の一覧を読めません: '%s'（例: 25,50,100 や 1-10）" % part)
    return out


def grid_groups(seed_params, vary=None):
    """grid mode: [[(param, values), ...], ...]. Params with the same "group" are paired value by value,
    the groups are crossed. Params with an empty value list are not varied."""
    groups = {}
    for p in seed_params:
        vals = parse_values(p.get("values"))
        if not vals or (vary and p["name"] not in vary):
            continue
        key = (p.get("group") or "").strip() or "\0" + p["name"]  # no group: a group of its own
        groups.setdefault(key, []).append((p, vals))
    if not groups:
        raise ValueError("grid モードでは、［パラメータ］タブの「値の一覧」を 1 つ以上入れてください")
    for g in groups.values():
        if len({len(v) for _, v in g}) > 1:
            raise ValueError("組「%s」の値の数がそろっていません（%s）" % (
                g[0][0].get("group"), ", ".join("%s: %d 個" % (p["name"], len(v)) for p, v in g)))
    return list(groups.values())


def grid_count(seed_params, vary=None):
    n = 1
    for g in grid_groups(seed_params, vary):
        n *= len(g[0][1])
    return n


def check_in_slider_range(plans, seed_params, sliders):
    """The bridge clamps a value outside the slider's range: refuse such plans before the run starts."""
    bad = {}
    for plan in plans:
        for p in seed_params:
            s, v = sliders[p["guid"]], plan[p["name"]]
            if v < s["min"] - 1e-9 or v > s["max"] + 1e-9:
                bad.setdefault(p["name"], (s, set()))[1].add(v)
    if bad:
        raise ValueError("スライダーの範囲外の値があります。GH でスライダーの最小・最大を広げてください: " + "; ".join(
            "%s の %s（範囲 %g – %g）" % (n, ", ".join("%g" % v for v in sorted(vs)), s["min"], s["max"])
            for n, (s, vs) in bad.items()))


def plan_seeds(seed_params, sliders, mode, count, vary=None, start=1,
               rng_seed=None, explicit=None, base=None):
    """Return a list of {param_name: value} dicts.

    seed_params: config["seed_params"] (ordered; optional per-param min/max)
    sliders    : {guid: slider info from the bridge (min, max, type, decimals)}
    base       : {param_name: current value} for params that are not varied
    """
    names = [p["name"] for p in seed_params]
    base = base or {}
    if explicit:
        plans = []
        for row in explicit:
            vals = [float(x) for x in row.split(",")]
            if len(vals) != len(names):
                raise ValueError("--values '%s' は %d 個の値が必要です (%s)" % (row, len(names), ",".join(names)))
            plans.append({p["name"]: _round(sliders[p["guid"]], v) for p, v in zip(seed_params, vals)})
        check_in_slider_range(plans, seed_params, sliders)
        return plans
    if mode == "grid":
        # crossed so that the first group changes fastest: a run stopped early still covers its whole list
        groups = list(reversed(grid_groups(seed_params, vary)))
        fixed = {p["name"]: _round(sliders[p["guid"]], base.get(p["name"], param_range(p, sliders[p["guid"]])[0]))
                 for p in seed_params}
        plans = []
        for idx in itertools.product(*[range(len(g[0][1])) for g in groups]):
            plan = dict(fixed)
            for g, k in zip(groups, idx):
                for p, vals in g:
                    plan[p["name"]] = _round(sliders[p["guid"]], vals[k])
            plans.append(plan)
        check_in_slider_range(plans, seed_params, sliders)
        return plans

    vary = vary or names
    unknown = [v for v in vary if v not in names]
    if unknown:
        raise ValueError("未知のパラメータ名: %s" % unknown)
    rng = random.Random(rng_seed)
    # lhs (Latin hypercube): each varied param's range is cut into `count` equal strata and every stratum
    # is used exactly once, in a shuffled order per param -> the range is covered evenly with few models
    strata = {}
    if mode == "lhs":
        for p in seed_params:
            if p["name"] in vary:
                order = list(range(count))
                rng.shuffle(order)
                strata[p["name"]] = [(k + rng.random()) / count for k in order]
    plans = []
    for i in range(count):
        plan = {}
        for p in seed_params:
            s = sliders[p["guid"]]
            lo, hi = param_range(p, s)
            if p["name"] not in vary:
                plan[p["name"]] = _round(s, base.get(p["name"], lo))
            elif is_integer_slider(s):
                lo, hi = int(round(lo)), int(round(hi))
                if mode == "lhs":
                    plan[p["name"]] = lo + min(int(strata[p["name"]][i] * (hi - lo + 1)), hi - lo)
                elif mode == "random":
                    plan[p["name"]] = rng.randint(lo, hi)
                else:  # sequential, wraps inside the range
                    plan[p["name"]] = lo + (start - lo + i) % (hi - lo + 1)
            elif mode == "lhs":
                plan[p["name"]] = _round(s, lo + (hi - lo) * strata[p["name"]][i])
            elif mode == "random":
                plan[p["name"]] = _round(s, rng.uniform(lo, hi))
            else:  # sequential float: evenly spaced over the range
                t = i / float(count - 1) if count > 1 else 0.0
                plan[p["name"]] = _round(s, lo + (hi - lo) * t)
        plans.append(plan)
    return plans


# ---------------------------------------------------------------- 3D meshes
def project_origin(bbox, step=1000.0):
    """Shared mesh origin of a project from a [[min], [max]] box: rounded XY centre, min Z."""
    (x0, y0, z0), (x1, y1, z1) = bbox
    r = lambda v: round(v / step) * step
    return [r((x0 + x1) / 2), r((y0 + y1) / 2), r(z0)]


def mesh_enabled(cfg):
    return bool(cfg["capture"].get("mesh", True))


def ensure_mesh_origin(cfg, project_dir, info, bbox, client, log):
    """Fix the project's mesh origin on the first model and write context.glb once."""
    if info.get("origin") or not bbox:
        return info.get("origin")
    info["origin"] = project_origin(bbox)
    projects.write_project_json(project_dir, info)
    if cfg["capture"].get("context", True):
        try:
            st = client.export_context(os.path.join(project_dir, "context.glb"), info["origin"])
            log.info("敷地コンテキストを保存しました: 線 %s 本 / 面 %s", st.get("segments"), st.get("faces"))
        except Exception as e:  # optional - the model meshes still work without it
            log.error("敷地コンテキストを保存できません: %s", e)
    return info["origin"]


# ---------------------------------------------------------------- storage
def load_index(project_dir):
    path = os.path.join(project_dir, "index.jsonl")
    rows = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    return rows


def failed_values(project_dir, seed_params):
    """The failed models of a project that never succeeded later, as --values rows ("1,2,3") in
    seed_params order: what a retry run regenerates. Raises ValueError if the parameters changed."""
    done = {json.dumps(r.get("seeds"), sort_keys=True) for r in load_index(project_dir)}
    names = [p["name"] for p in seed_params]
    rows, seen = [], set()
    path = os.path.join(project_dir, projects.LOGS, "failed.jsonl")
    if not os.path.isfile(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            try:
                seeds = json.loads(line).get("seeds") or {}
            except ValueError:
                continue
            key = json.dumps(seeds, sort_keys=True)
            if key in done or key in seen:
                continue
            if set(seeds) != set(names):
                raise ValueError("失敗した案と、今の［パラメータ］タブの設定が合いません（%s）" % ", ".join(sorted(seeds)))
            seen.add(key)
            rows.append(",".join(str(seeds[n]) for n in names))
    return rows


def check_append(project_dir, seed_params):
    """Models added to an existing project must vary the same sliders under the same names."""
    old = projects.read_project_json(project_dir)
    if not old.get("created"):
        raise ValueError("追加先がプロジェクトではありません: %s" % project_dir)
    was = {p["guid"]: p["name"] for p in old.get("seed_params") or []}
    now = {p["guid"]: p["name"] for p in seed_params}
    if was != now:
        raise ValueError("追加先のプロジェクトと、変化させるパラメータ（スライダーと名前）が違います。"
                         "追加先: %s / 今の設定: %s" % (", ".join(was.values()), ", ".join(now.values())))


def plan_count(cfg, opts):
    """How many models a run plans (before the sliders are read)."""
    if opts.get("trial"):
        return 1
    if opts.get("values"):
        return len(opts["values"])
    if opts.get("mode") == "grid":
        vary = opts.get("vary")
        return grid_count(cfg["seed_params"], vary.split(",") if isinstance(vary, str) else vary)
    return int(opts.get("count", 10))


def next_model_id(models):
    nums = [int(n[1:]) for n in os.listdir(models) if n.startswith("M") and n[1:].isdigit()] \
        if os.path.isdir(models) else []
    return "M%06d" % (max(nums) + 1 if nums else 1)


def param_key(sliders):
    return json.dumps(sorted((s["guid"], round(s["value"], 6)) for s in sliders))


def write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save_values(out_dir, rec, metrics):
    """Move the list-valued metrics (まとめ方「値の列」) out of `metrics` into <out_dir>/<name>.csv (one value per
    line under the header "value", or "x,y,z" for points), listed in rec["value_files"]; the pages only show
    numeric metrics."""
    for name, vals in list(metrics.items()):
        if isinstance(vals, list):
            fname = projects.safe_name(name) + ".csv"
            pts = bool(vals) and isinstance(vals[0], list)
            with open(os.path.join(out_dir, fname), "w", encoding="utf-8", newline="\n") as f:
                f.write(("x,y,z\n" if pts else "value\n") + "".join(
                    (",".join("%r" % float(c) for c in v) if pts else "%r" % float(v)) + "\n" for v in vals))
            rec.setdefault("value_files", {})[name] = fname
            del metrics[name]


def append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- main loop
def options_from_config(cfg, **overrides):
    """Generation options = config "generation" + view_order, overridden by non-None kwargs."""
    opts = dict(cfg.get("generation", {}))
    opts.setdefault("views", list(cfg["view_order"]))
    opts.setdefault("values", None)
    for k, v in overrides.items():
        if v is not None:
            opts[k] = v
    return opts


def make_plans(cfg, opts, sliders):
    """(plans, base): the parameter values of every model to generate, and the sliders' current values."""
    seed_params = cfg["seed_params"]
    base = {p["name"]: sliders[p["guid"]]["value"] for p in seed_params}
    if opts.get("trial"):  # 試し撮り: one model with the sliders as they are now
        return [dict(base)], base
    vary = opts.get("vary")
    if isinstance(vary, str):
        vary = [v for v in vary.split(",") if v]
    plans = plan_seeds(seed_params, sliders, opts.get("mode", "random"), int(opts.get("count", 10)),
                       vary=vary or None, start=int(opts.get("start", 1)), rng_seed=opts.get("rng_seed"),
                       explicit=opts.get("values"), base=base)
    return plans, base


def estimate_plans(cfg, plans, doc_path, fingerprint):
    """(RunEta, Estimator) from earlier projects made with the same GH file; None without history."""
    hist = eta.load_history(projects.output_root(cfg), os.path.basename(doc_path or ""))
    if not hist:
        return None
    seed_params = cfg["seed_params"]
    est = eta.Estimator(hist, fingerprint, [p["guid"] for p in seed_params])
    preds = [est.predict({p["guid"]: float(plan[p["name"]]) for p in seed_params}) for plan in plans]
    return eta.RunEta(preds), est


def run(cfg, opts, client=None, log=None, progress=None, should_stop=None, project_dir=None, estimate=None):
    """Generate models into a project folder. Returns (ok_count, fail_count).

    project_dir    : existing folder from projects.create_project(); a new one is made if None
    progress(done, total, message) is called after each model;
    estimate({"remaining": seconds, "basis": text}) before the first model and before each progress
    call, when earlier projects of the same GH file give a history (common/eta.py);
    should_stop() is polled between models.
    """
    project_dir = project_dir or projects.create_project(cfg)
    logs_dir = os.path.join(project_dir, projects.LOGS)
    os.makedirs(os.path.join(project_dir, projects.IMAGES), exist_ok=True)
    os.makedirs(logs_dir, exist_ok=True)
    log = log or get_file_logger("ghde.generate", os.path.join(logs_dir, "generate.log"))
    client = client or BridgeClient.from_config(cfg)
    progress = progress or (lambda *a: None)
    should_stop = should_stop or (lambda: False)
    old = projects.read_project_json(project_dir)  # a retry or an "append" run adds to an existing project
    if old.get("created") and opts.get("append"):
        check_append(project_dir, cfg["seed_params"])
    info = {"project_name": cfg.get("project_name"), "folder": project_dir,
            "created": datetime.datetime.now().isoformat(timespec="seconds"), "status": "running",
            "url": projects.write_shortcuts(cfg, project_dir), "generation": opts,
            "seed_params": cfg["seed_params"], "views": cfg["views"], "capture": cfg["capture"],
            "metrics": cfg.get("metrics") or []}
    if old.get("created"):  # keep what the first run fixed: its date, settings and the shared 3D origin
        info.update({k: old[k] for k in ("created", "generation", "origin", "planned", "ok", "failed", "added",
                                         "values_only") if k in old})
        if opts.get("append"):  # keep the first run's settings; list each added run's own
            info["added"] = info.get("added", []) + [
                dict(opts, started=datetime.datetime.now().isoformat(timespec="seconds"))]
            info["append"] = True
        else:
            info["retry"] = True
    if opts.get("values_only"):  # no images: the project's models are data for analysis, not for the web pages
        info["values_only"] = True
    projects.write_project_json(project_dir, info)
    log.info("プロジェクトフォルダ: %s", project_dir)
    try:
        ok, fail, stopped = _run_models(cfg, opts, client, log, progress, should_stop, project_dir, info,
                                        estimate or (lambda e: None))
        info["status"] = "stopped" if stopped else "done"
        return ok, fail
    except Exception as e:
        info["status"] = "error"
        info["error"] = str(e).splitlines()[0] if str(e) else repr(e)
        log.error("生成を開始できません: %s", info["error"])
        raise
    finally:
        info["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
        try:
            projects.write_project_json(project_dir, info)
        except OSError as e:
            log.error("project.json を更新できません: %s", e)


def capture_options(cfg, views):
    """The bridge's capture options for these view keys of cfg["views"]."""
    undefined = [v for v in views if v not in cfg["views"]]
    if undefined:
        raise ValueError("未定義の視点: %s" % undefined)
    if not views:
        raise ValueError("撮影する視点が選択されていません")
    cap = cfg["capture"]
    return {"view_defs": {v: cfg["views"][v] for v in views}, "width": cap["width"], "height": cap["height"],
            "format": cap.get("format", "png"), "display_mode": cap.get("display_mode"),
            "margin": cap.get("margin", 0.9), "view": cap.get("view")}


def _run_models(cfg, opts, client, log, progress, should_stop, project_dir, info, estimate):
    images_dir = os.path.join(project_dir, projects.IMAGES)
    failed_log = os.path.join(project_dir, projects.LOGS, "failed.jsonl")

    values_only = bool(opts.get("values_only"))
    specs = cfg.get("metrics") or []
    if values_only and not specs:
        raise ValueError("値だけ生成には評価指標が必要です（パネルの［評価指標］タブ）")
    views = [] if values_only else list(opts.get("views") or cfg["view_order"])
    cap_opts = {"view_defs": {}, "format": "-"} if values_only else capture_options(cfg, views)
    view_defs, cap = cap_opts["view_defs"], cfg["capture"]

    seed_params = cfg["seed_params"]
    if not seed_params:
        raise ValueError("変化させるパラメータが設定されていません")
    st = client.status()
    info["gh_document"] = (st.get("gh_document") or {}).get("file_path")
    info["gh_fingerprint"] = (st.get("gh_document") or {}).get("fingerprint")
    log.info("bridge OK: %s", info["gh_document"])
    sliders = {s["guid"]: s for s in client.params()["sliders"]}
    missing = [p["name"] for p in seed_params if p["guid"] not in sliders]
    if missing:
        raise ValueError("スライダーが定義内に見つかりません: %s" % missing)
    plans, base = make_plans(cfg, opts, sliders)
    existing = {r.get("param_key") for r in load_index(project_dir)}
    if values_only:
        log.info("%d モデルの評価指標の値だけを記録します（撮影・3D なし, 出力=%s）", len(plans), images_dir)
    else:
        log.info("%d モデルを生成します (出力=%s, 視点=%s, %dx%d %s)", len(plans), images_dir, views,
                 cap["width"], cap["height"], cap_opts["format"])
    try:  # an estimate is a nicety: never let it stop a run
        run_eta = estimate_plans(cfg, plans, info["gh_document"], info["gh_fingerprint"])
    except Exception as e:
        run_eta = None
        log.error("所要時間を見積もれません: %s", e)
    if run_eta:
        log.info("所要時間の見積もり: %.0f 秒（%s）", run_eta[0].remaining(0), run_eta[1].basis())

    def report(done, seconds):
        if run_eta:
            run_eta[0].done(done - 1, seconds)
            estimate({"remaining": run_eta[0].remaining(done), "basis": run_eta[1].basis()})

    if run_eta:
        estimate({"remaining": run_eta[0].remaining(0), "basis": run_eta[1].basis()})

    ok_count, fail_count, consecutive, stopped, scoped = 0, 0, 0, False, False
    run_id = os.path.basename(project_dir)
    try:
        if values_only:  # solve only what the metrics need, as a backfill does
            try:
                keep, _ = scope_keep(cfg, specs, [], False)
                st = client.scope(keep, preview=False)
                scoped = True
                log.info("GH は必要な部分だけ計算します: %d 個中 %d 個を止めます", st.get("objects", 0), st.get("locked", 0))
            except Exception as e:  # an older bridge, or GH refused: solve the whole definition
                log.error("部分計算にできません（定義全体を計算します）: %s", e)
        for i, plan in enumerate(plans):
            if should_stop():
                raise Stopped()
            values = {p["guid"]: plan[p["name"]] for p in seed_params}
            model_id = None
            try:
                t0 = time.time()
                res = client.apply(values, metrics=cfg.get("metrics") or None)
                if res.get("clamped"):  # the slider range changed since the check: a mislabelled model
                    raise ValueError("スライダーの範囲外のため値が丸められました: %s" % ", ".join(
                        "%s=%g" % (next((p["name"] for p in seed_params if p["guid"] == c["guid"]), c["guid"]),
                                   c["requested"]) for c in res["clamped"]))
                snap = res["sliders"]
                key = param_key(snap)
                if key in existing and not opts.get("allow_duplicates"):
                    log.info("[%d/%d] skip duplicate %s", i + 1, len(plans), plan)
                    report(i + 1, None)
                    progress(i + 1, len(plans), "重複のためスキップ")
                    continue
                model_id = next_model_id(images_dir)
                out_dir = os.path.join(images_dir, model_id)
                os.makedirs(out_dir, exist_ok=True)
                mesh_opts = None
                if mesh_enabled(cfg) and not values_only:
                    origin = ensure_mesh_origin(cfg, project_dir, info, res.get("bbox"), client, log)
                    mesh_opts = {"max_faces": int(cfg["capture"].get("mesh_max_faces", 80000)), "origin": origin,
                                 "sources": cfg["capture"].get("mesh_sources") or None}
                shot = {"files": {}} if values_only else client.capture(out_dir, views, mesh=mesh_opts, **cap_opts)
                files = dict(shot["files"])
                mesh_file = files.pop("mesh", None)
                images = {v: os.path.basename(p) for v, p in files.items()}
                record = {
                    "id": model_id,
                    "created": datetime.datetime.now().isoformat(timespec="seconds"),
                    "run_id": run_id,
                    "seeds": plan,
                    "seed_params": seed_params,
                    "sliders": snap,
                    "param_key": key,
                    "images": images,
                    "views": view_defs,
                    "view_order": views,
                    "capture": None if values_only else {
                        k: cap_opts[k] for k in ("width", "height", "format", "display_mode", "margin")},
                    "capture_errors": shot.get("errors", {}),
                    "gh_document": res.get("gh_document"),
                    "gh_fingerprint": info["gh_fingerprint"],
                    "gh_errors": res.get("gh_errors", []),
                    "metrics": res.get("metrics") or {},
                    "metric_errors": res.get("metric_errors") or {},
                    "mesh": os.path.basename(mesh_file) if mesh_file else None,
                    "mesh_stats": shot.get("mesh_stats"),
                    "bbox": res.get("bbox"),
                    "solve_sec": res.get("solve_sec"),
                    "total_sec": round(time.time() - t0, 2),
                }
                save_values(out_dir, record, record["metrics"])
                write_json_atomic(os.path.join(out_dir, "params.json"), record)
                append_jsonl(os.path.join(project_dir, "index.jsonl"),
                             {k: record[k] for k in ("id", "created", "run_id", "seeds", "param_key", "images")})
                existing.add(key)
                ok_count += 1
                consecutive = 0
                msg = "%s %s" % (model_id, plan)
                log.info("[%d/%d] %s solve=%.1fs total=%.1fs%s", i + 1, len(plans), msg,
                         res.get("solve_sec") or 0, record["total_sec"],
                         " GH-ERRORS=%d" % len(record["gh_errors"]) if record["gh_errors"] else "")
                report(i + 1, record["total_sec"])
                progress(i + 1, len(plans), msg)
            except Exception as e:  # one bad model must not stop the run
                fail_count += 1
                consecutive += 1
                log.error("[%d/%d] 失敗 params=%s model=%s: %s", i + 1, len(plans), plan, model_id,
                          str(e).splitlines()[0] if str(e) else repr(e))
                append_jsonl(failed_log,
                             {"time": datetime.datetime.now().isoformat(timespec="seconds"),
                              "seeds": plan, "model_id": model_id, "error": str(e)})
                report(i + 1, None)
                progress(i + 1, len(plans), "失敗: %s" % (str(e).splitlines()[0] if str(e) else repr(e)))
                if consecutive >= MAX_CONSECUTIVE_FAILURES:
                    log.error("連続 %d 回失敗したため中断します", consecutive)
                    break
    except Stopped:
        stopped = True
        log.info("ユーザーにより停止されました")
    finally:
        if scoped:
            try:
                client.scope(None)  # unlock before the sliders go back, which brings the whole definition back
            except Exception as e:
                log.error("止めた GH コンポーネントを戻せません（GH で灰色になったコンポーネントを選び、Ctrl+E で有効に戻してください）: %s", e)
        if opts.get("restore_after", True):
            try:
                client.apply({p["guid"]: base[p["name"]] for p in seed_params})
                log.info("パラメータを生成前の値に戻しました: %s", base)
            except Exception as e:
                log.error("パラメータの復帰に失敗: %s", e)
    if info.pop("append", False):
        info.update({"ok": info.get("ok", 0) + ok_count, "failed": info.get("failed", 0) + fail_count,
                     "planned": info.get("planned", 0) + len(plans)})
    elif info.pop("retry", False):  # totals of the whole project; failed = those still failing
        info.update({"ok": info.get("ok", 0) + ok_count, "failed": fail_count, "planned": info.get("planned", len(plans))})
    else:
        info.update({"ok": ok_count, "failed": fail_count, "planned": len(plans)})
    log.info("完了: 成功 %d / 失敗 %d", ok_count, fail_count)
    return ok_count, fail_count, stopped


def _records(project_dir):
    """[(model id, params.json record)] of a project, in id order."""
    images = os.path.join(project_dir, projects.IMAGES)
    out = []
    for mid in sorted(os.listdir(images)) if os.path.isdir(images) else []:
        try:
            with open(os.path.join(images, mid, "params.json"), encoding="utf-8") as f:
                out.append((mid, json.load(f)))
        except (OSError, ValueError):
            continue
    return out


def _has_metric(rec, name):
    return (rec.get("metrics") or {}).get(name) is not None or name in (rec.get("value_files") or {})


def missing_metrics(project_dir, names):
    """The names (in order) that some model of the project has no value for: what a backfill adds."""
    lacking = set()
    for _, rec in _records(project_dir):
        lacking.update(n for n in names if not _has_metric(rec, n))
    return [n for n in names if n in lacking]


def project_status(project_dir, metric_names, view_keys):
    """What an existing project lacks, for the panel's 既存のプロジェクトに追加:
    {"models": n, "metrics": {name: models without it}, "views": {key: models without its image},
     "meshes": models without model.glb, "failed": failed models to retry (None if they cannot be read)}."""
    images = os.path.join(project_dir, projects.IMAGES)
    recs = _records(project_dir)
    st = {"models": len(recs),
          "metrics": {n: sum(not _has_metric(r, n) for _, r in recs) for n in metric_names},
          "views": {v: sum(v not in (r.get("images") or {}) for _, r in recs) for v in view_keys},
          "meshes": sum(not os.path.isfile(os.path.join(images, mid, "model.glb")) for mid, _ in recs)}
    solves = sorted(r["solve_sec"] for _, r in recs if r.get("solve_sec"))
    st["solve_sec"] = solves[len(solves) // 2] if solves else None  # median GH solve of a model when generated
    info = projects.read_project_json(project_dir)
    try:
        st["failed"] = len(failed_values(project_dir, info.get("seed_params") or []))
    except ValueError:
        st["failed"] = None
    return st


def scope_keep(cfg, specs, views, meshes):
    """(keep, preview) for client.scope: the GH objects a backfill of these metric specs, view keys and
    3D models needs. preview: the previewed objects too (what a view without its own list, and a 3D model
    without sources, show)."""
    sources = cfg["capture"].get("mesh_sources") or []
    keep = [m["guid"] for m in specs] + [g for v in views for g in cfg["views"][v].get("show") or []] + \
        ([s["guid"] for s in sources] if meshes else [])
    return keep, any(not cfg["views"][v].get("show") for v in views) or bool(meshes and not sources)


def compute_metrics(cfg, project_dir, client, log=None, progress=None, should_stop=None,
                    metrics=True, meshes=False, views=None, context=False):
    """Backfill an existing project (re-solves each model with its stored slider values):
    metrics: True (every configured metric), False, or a list of names (only those of cfg["metrics"])
    meshes : False, True / "all" (model.glb of every model), "missing" (only models without one)
    views  : keys of cfg["views"] to capture into every model (added, or replaced when already there)
    context: write context.glb (the site around the 3D models) again

    Only the part of the GH definition that these need is solved (client.scope: the rest is locked meanwhile),
    which is what makes a backfill faster than generating anew. Values are merged into each params.json; specs / views / origin go to project.json;
    all sliders are put back afterwards. Returns (ok_count, fail_count, stopped).
    """
    specs = (cfg.get("metrics") or []) if metrics else []
    if isinstance(metrics, (list, tuple)):
        unknown = [n for n in metrics if n not in {m["name"] for m in specs}]
        if unknown:
            raise ValueError("パネルで設定されていない評価指標です: %s" % ", ".join(unknown))
        specs = [m for m in specs if m["name"] in metrics]
    if metrics and not specs and not (meshes or views or context):
        raise ValueError("評価指標が設定されていません（パネルの［評価指標］タブ）")
    if not (specs or meshes or views or context):
        raise ValueError("計算する内容がありません")
    views = list(views or [])
    cap_opts = capture_options(cfg, views) if views else None
    log = log or get_file_logger("ghde.generate", os.path.join(project_dir, projects.LOGS, "generate.log"))
    progress = progress or (lambda *a: None)
    should_stop = should_stop or (lambda: False)
    images = os.path.join(project_dir, projects.IMAGES)
    ids = [mid for mid, _ in _records(project_dir)]
    base = {s["guid"]: s["value"] for s in client.params()["sliders"]}
    info = projects.read_project_json(project_dir)
    log.info("既存の案に追加します: %s (%d モデル, 指標=%s, 視点=%s, メッシュ=%s, 敷地=%s)", project_dir, len(ids),
             [m["name"] for m in specs], views, meshes, context)
    ok = fail = 0
    stopped = False
    max_faces = int(cfg["capture"].get("mesh_max_faces", 80000))
    if context:
        try:  # the origin is fixed by the first model's box: the stored one will do, no solve needed
            if not info.get("origin"):
                box = next((rec.get("bbox") for _, rec in _records(project_dir) if rec.get("bbox")), None)
                if not box:
                    raise ValueError("案の範囲が記録されていません")
                info["origin"] = project_origin(box)
            client.export_context(os.path.join(project_dir, "context.glb"), info["origin"])
            log.info("敷地コンテキストを作り直しました")
        except Exception as e:  # the per-model work still goes on
            log.error("敷地コンテキストを保存できません: %s", e)
    keep, preview = scope_keep(cfg, specs, views, meshes)
    scoped = False
    try:
        if specs or views or meshes:
            try:
                st = client.scope(keep, preview=preview)
                scoped = True
                log.info("GH は必要な部分だけ計算します: %d 個中 %d 個を止めます（前回の計算時間 %.1f 秒のうち %.1f 秒分が残る）",
                         st.get("objects", 0), st.get("locked", 0), st.get("total_ms", 0) / 1000.0,
                         st.get("kept_ms", 0) / 1000.0)
            except Exception as e:  # an older bridge, or GH refused: solve the whole definition as before
                log.error("部分計算にできません（定義全体を計算します）: %s", e)
        for i, mid in enumerate(ids):
            if should_stop():
                stopped = True
                break
            path = os.path.join(images, mid, "params.json")
            mesh = meshes in (True, "all") or (meshes == "missing" and not os.path.isfile(
                os.path.join(images, mid, "model.glb")))
            if not (specs or views or mesh):  # nothing for this model (e.g. it has its 3D already)
                ok += 1
                progress(i + 1, len(ids), "%s そのまま" % mid)
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    rec = json.load(f)
                res = client.apply({s["guid"]: s["value"] for s in rec["sliders"]}, metrics=specs or None)
                done = []
                if specs:
                    vals = dict(res.get("metrics") or {})
                    save_values(os.path.join(images, mid), rec, vals)
                    rec.setdefault("metrics", {}).update(vals)
                    errs = {k: v for k, v in (rec.get("metric_errors") or {}).items() if k not in res.get("metrics", {})}
                    rec["metric_errors"] = dict(errs, **(res.get("metric_errors") or {}))
                    done.append("指標")
                if views:
                    shot = client.capture(os.path.join(images, mid), views, **cap_opts)
                    files = {v: p for v, p in shot["files"].items() if v != "mesh"}
                    rec.setdefault("images", {}).update({v: os.path.basename(p) for v, p in files.items()})
                    rec.setdefault("views", {}).update({v: cap_opts["view_defs"][v] for v in files})
                    rec["view_order"] = (rec.get("view_order") or []) + [
                        v for v in views if v in files and v not in (rec.get("view_order") or [])]
                    rec["capture_errors"] = dict(rec.get("capture_errors") or {}, **(shot.get("errors") or {}))
                    done.append("撮影")
                if mesh:
                    origin = ensure_mesh_origin(cfg, project_dir, info, res.get("bbox") or rec.get("bbox"),
                                                client, log)
                    rec["mesh_stats"] = client.export_mesh(os.path.join(images, mid, "model.glb"), max_faces, origin,
                                                           cfg["capture"].get("mesh_sources") or None)
                    rec["mesh"] = "model.glb"
                    done.append("3D")
                write_json_atomic(path, rec)
                ok += 1
                progress(i + 1, len(ids), "%s %s（GH 計算 %.1f 秒 / 生成時 %.1f 秒）" % (
                    mid, "・".join(done), res.get("solve_sec") or 0, rec.get("solve_sec") or 0))
            except Exception as e:  # one model must not stop the rest
                fail += 1
                log.error("[%s] 既存の案への追加に失敗: %s", mid, e)
                progress(i + 1, len(ids), "%s 失敗" % mid)
    finally:
        if scoped:
            try:
                client.scope(None)  # unlock before the solve below, which then brings the whole definition back
            except Exception as e:
                log.error("止めた GH コンポーネントを戻せません（GH で灰色になったコンポーネントを選び、Ctrl+E で有効に戻してください）: %s", e)
        try:
            client.apply(base)  # put every slider back as it was before
        except Exception as e:
            log.error("スライダーの復帰に失敗: %s", e)
        info = dict(projects.read_project_json(project_dir), origin=info.get("origin"))
        if specs:
            known = {m["name"]: m for m in info.get("metrics") or []}
            known.update({m["name"]: m for m in specs})
            info["metrics"] = list(known.values())
        if views:
            info["views"] = dict(info.get("views") or {}, **cap_opts["view_defs"])
        projects.write_project_json(project_dir, info)
    log.info("既存の案への追加: 成功 %d / 失敗 %d%s", ok, fail, "（停止）" if stopped else "")
    return ok, fail, stopped


def build_parser():
    ap = argparse.ArgumentParser(description="GH Design Explorer - batch model generation "
                                             "(未指定の項目は config.json の値を使用)")
    ap.add_argument("--count", type=int)
    ap.add_argument("--mode", choices=["random", "sequential", "lhs", "grid"])
    ap.add_argument("--start", type=int, help="sequential mode の開始値 (整数パラメータ)")
    ap.add_argument("--vary", help="変化させるパラメータ名 (カンマ区切り, 既定: 全て)")
    ap.add_argument("--rng-seed", type=int, help="random mode の再現用乱数シード")
    ap.add_argument("--values", nargs="+", help='明示指定 "a,b,c" ... (config の seed_params 順)')
    ap.add_argument("--into", help="この既存プロジェクトフォルダに案を追加する (既定: 新しいプロジェクト)")
    ap.add_argument("--views", help="撮影視点名 (カンマ区切り)")
    ap.add_argument("--out", help="出力先フォルダ (この中にプロジェクトフォルダを作成)")
    ap.add_argument("--project", help="プロジェクト名 (フォルダ名: <名前>_<日時>)")
    ap.add_argument("--width", type=int)
    ap.add_argument("--height", type=int)
    ap.add_argument("--format", choices=["png", "jpg"])
    ap.add_argument("--allow-duplicates", action="store_true", default=None)
    ap.add_argument("--no-restore", action="store_true", help="終了後にパラメータを元に戻さない")
    ap.add_argument("--config", help="config.json のパス")
    return ap


def apply_cli(cfg, args):
    """Return (cfg, opts) with CLI overrides applied (cfg is modified in memory only)."""
    if args.out:
        cfg["data_dir"] = args.out
    if args.project:
        cfg["project_name"] = args.project
    for k in ("width", "height", "format"):
        if getattr(args, k) is not None:
            cfg["capture"][k] = getattr(args, k)
    opts = options_from_config(
        cfg, count=args.count, mode=args.mode, start=args.start, vary=args.vary,
        rng_seed=args.rng_seed, values=args.values,
        views=args.views.split(",") if args.views else None,
        allow_duplicates=args.allow_duplicates, append=True if args.into else None,
        restore_after=False if args.no_restore else None)
    return cfg, opts


def main(argv=None):
    args = build_parser().parse_args(argv)
    cfg, opts = apply_cli(load_config(args.config), args)
    try:
        if args.into:
            check_append(args.into, cfg["seed_params"])
        project_dir = args.into or projects.create_project(cfg)
    except ValueError as e:
        print("ERROR:", e, file=sys.stderr)
        return 2
    try:
        ok, fail = run(cfg, opts, project_dir=project_dir)
    except (BridgeError, ValueError) as e:
        print("ERROR:", e, file=sys.stderr)
        return 2
    finally:
        print("プロジェクトフォルダ:", project_dir)
        print("コンタクトシート:", projects.project_url(cfg, project_dir))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
