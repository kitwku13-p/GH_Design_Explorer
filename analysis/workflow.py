"""The analysis workflow the panel's 分析 tab runs, in one go: take in the ★ ratings from the published site, learn
how they relate to the roof shape, and point at the best shape's x,y,z points for GH to read.

  py -X utf8 analysis/workflow.py <rated project> [<more rated projects>] --objective "custom1=1,metric:面積=-0.5" [--method spectrum|vae]
                                  [--shapes <values-only>] [--values 屋根点]

1. sync    reviews.json with the published page's database (common.reviews_cloud), when the project is published
           live; not published or failing: noted, and the local ratings are used.
2. analyse height_ratings (spectrum, numpy only) or height_vae (VAE + Gaussian process, needs torch) on one target:
           ★ criteria and evaluation metrics (metric:<name>) with weights (height_ratings.objective_target).
3. result  the last line printed is one JSON object: {"ok", "synced", "best_csv", "report", "summary"} or
           {"ok": false, "error"}. The panel reads only that line.
"""
import argparse
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import reviews_cloud  # noqa: E402
from common.config import load_config  # noqa: E402


def sync(cfg, project_dir, connect=reviews_cloud.connect, do_sync=reviews_cloud.sync):
    """'synced', 'not published' or the error text: a failed sync never stops the analysis."""
    try:
        live = connect(cfg, project_dir)
        if not live:
            return "not published"
        do_sync(project_dir, *live)
        return "synced"
    except Exception as e:  # network, token, database: analyse what is local
        return "error: %s" % e


def _dirs(project):
    return [project] if isinstance(project, str) else list(project)


def analyse(project, objective, method="spectrum", shapes=None, values=None):
    """(best csv, report html, summary) of one target (height_ratings.objective_target). project: one folder or
    several analysed together."""
    argv = _dirs(project) + ["--objective", objective] + (["--values", values] if values else [])
    key = "objective"
    log = io.StringIO()
    if method == "vae":
        try:
            from analysis import height_vae
        except ImportError:
            raise SystemExit("torch がありません：py -m pip install -r analysis/requirements-vae.txt")
        with contextlib.redirect_stdout(log):
            out_dir, result = height_vae.main(argv + (["--shapes", shapes] if shapes else []))
        r = result["criteria"][key]
        summary = {"label": r["label"], "n": r["n"], "r2": r["cv"]["r2"], "spearman": r["cv"]["spearman"],
                   "p": r["cv"]["p"], "predicted": r["best_pred"], "sd": r["best_sd"]}
        return os.path.join(out_dir, "best_%s_vae.csv" % key), os.path.join(out_dir, "vae.html"), summary
    from analysis import height_ratings
    with contextlib.redirect_stdout(log):
        out_dir, result = height_ratings.main(argv)
    r = result["criteria"][key]
    m = r["models"]["spectrum"]
    summary = {"label": r["label"], "n": r["n"], "r2": m["cv"]["r2"], "spearman": m["cv"]["spearman"],
               "p": m["cv"]["p"], "predicted": m["best_score"], "sd": None}
    return os.path.join(out_dir, "best_%s_spectrum.csv" % key), os.path.join(out_dir, "report.html"), summary


def run(project, objective, method="spectrum", shapes=None, values=None, cfg=None, **sync_kw):
    cfg = cfg if cfg is not None else load_config(fallback=True)
    states = [sync(cfg, d, **sync_kw) for d in _dirs(project)]
    # the worst news of the projects: a failure, else that something was taken in
    synced = next((s for s in states if s.startswith("error")), "synced" if "synced" in states else "not published")
    try:
        best, report, summary = analyse(project, objective, method, shapes, values)
    except SystemExit as e:  # the analysis scripts' own messages (no ratings, no points, no torch)
        return {"ok": False, "synced": synced, "error": str(e.code if e.code is not None else e)}
    return {"ok": True, "synced": synced, "best_csv": best, "report": report, "summary": summary}


def read_points(path):
    """[(x, y, z)] from a best_*.csv (x,y,z with a header)."""
    with open(path, encoding="utf-8") as f:
        rows = [line.split(",") for line in f.read().splitlines()[1:] if line.strip()]
    return [(float(a), float(b), float(c)) for a, b, c in rows]


def main(argv=None):
    ap = argparse.ArgumentParser(description="評価の同期 → 学習・分析 → GH に読み込む点の CSV")
    ap.add_argument("project", nargs="+", help="評価のあるプロジェクトフォルダ（複数はまとめて分析し、結果は最初のフォルダに保存）")
    ap.add_argument("--objective", required=True,
                    help="目標にする項目と重み（例: custom1=1,metric:面積=-0.5。metric:<名前> は評価指標、負の重みは小さいほどよい）")
    ap.add_argument("--method", choices=("spectrum", "vae"), default="spectrum")
    ap.add_argument("--shapes", help="VAE で形の学習に足す、値だけのプロジェクトフォルダ")
    ap.add_argument("--values", help="点の CSV の名前（1 つしかなければ省略可）")
    a = ap.parse_args(argv)
    try:
        res = run(a.project, a.objective, a.method, a.shapes, a.values)
    except Exception as e:  # the panel needs the JSON line whatever happened
        res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
