"""How the roof heights relate to the ★ ratings: ridge regression on every grid point's z, and on the
height field's spectrum (wavelength x direction, wherever on the roof the waves are).

  py -X utf8 analysis/height_ratings.py <project folder> [<more project folders>] [--values 高さ] [--grid 64x64（z だけの列のとき）] [--criteria custom1,custom2]

Input: per model, the CSV a まとめ方「値の列」 metric saved (images/<id>/<name>.csv) and the ratings in reviews.json.
The CSV holds either points (x,y,z: placed on the regular XY grid their x and y lie on, any order, cells without a
point left empty) or one z per line (the grid in row order with x running first, NaN where there is no roof; --grid).
Output (<project>/analysis/<name>/): report.html (weights, patterns, the best shapes) and best_<criterion>_<pixel|spectrum>.csv,
for GH to rebuild the surface from (x,y,z points, or a z column in the input's order).
Several projects: their models are analysed together (x,y,z points only, put on one grid; ★ criteria matched by
label); the output goes into the first one.

Models, each a ridge regression on standardised inputs with lambda chosen by 5-fold cross-validation:
  pixel    each model's z minus its own mean (the shape of the undulation) and its square (wave size regardless
           of crest or trough), point by point
  spectrum log power of that undulation per wavelength band and crest direction
"""
import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import reviews  # noqa: E402

FOLDS = 5
LAMBDAS = 10.0 ** np.arange(-6, 1.01, 0.5)   # times the largest squared singular value
PERMUTATIONS = 200


# ---------------------------------------------------------------- loading
def load_project(project_dir, name=None):
    """(ids, Z (models x grid cells), seeds {id: {param: value}}, value name, layout or None for z columns).
    Models without the CSV are left out."""
    images = os.path.join(project_dir, "images")
    ids, rows, seeds, names = [], [], {}, set()
    for mid in sorted(os.listdir(images)):
        try:
            with open(os.path.join(images, mid, "params.json"), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        files = rec.get("value_files") or {}
        names.update(files)
        key = name or (next(iter(files)) if len(files) == 1 else None)
        if key not in files:
            continue
        rows.append(np.loadtxt(os.path.join(images, mid, files[key]), delimiter=",", skiprows=1, ndmin=1))
        ids.append(mid)
        seeds[mid] = rec.get("seeds") or {}
        name = key
    if not rows:
        raise SystemExit("値の列（CSV）のある案がありません: %s。--values で名前を指定してください（候補: %s）"
                         % (os.path.basename(os.path.normpath(project_dir)), "、".join(sorted(names)) or "なし"))
    if rows[0].ndim == 2:
        layout = grid_layout(np.vstack(rows))
        return ids, np.array([on_grid(r, layout) for r in rows]), seeds, name, layout
    if len({len(r) for r in rows}) != 1:
        raise SystemExit("案によって値の個数が違います（GH の格子を全案で同じにしてください）")
    return ids, np.array(rows), seeds, name, None


def load_projects(dirs, name=None):
    """(rows [(folder, model id)], Z, seeds per row, value name, layout) of one or several projects, every model
    on one XY grid built from all their points."""
    projects = []
    for d in dirs:
        projects.append(load_project(d, name))
        name = projects[0][3]
    rows = [(d, m) for d, p in zip(dirs, projects) for m in p[0]]
    seeds = [p[2][m] for p in projects for m in p[0]]
    if len(projects) == 1:
        return rows, projects[0][1], seeds, name, projects[0][4]
    if any(p[4] is None for p in projects):
        raise SystemExit("複数のプロジェクトをまとめるには点（x,y,z）の CSV が必要です（z だけの列には対応していません）")
    points = [_points(z, p[4]) for p in projects for z in p[1]]
    layout = grid_layout(np.vstack(points))
    return rows, np.array([on_grid(pts, layout) for pts in points]), seeds, name, layout


def _points(z, g):
    k = np.flatnonzero(np.isfinite(z))
    return np.column_stack([g["x0"] + (k % g["nx"]) * g["dx"], g["y0"] + (k // g["nx"]) * g["dy"], z[k]])


def grid_layout(P):
    """The regular XY grid points lie on: {x0, dx, nx, y0, dy, ny}, the step being the smallest gap between
    distinct coordinates (rounded to 0.1, so a whole missing row or column still keeps its place)."""
    out = {}
    for k, c in (("x", 0), ("y", 1)):
        u = np.unique(np.round(P[:, c], 1))
        d = np.diff(u)
        step = float(d[d > 0].min()) if len(u) > 1 else 1.0
        out.update({k + "0": float(u[0]), "d" + k: step, "n" + k: int(round((u[-1] - u[0]) / step)) + 1})
    if out["nx"] * out["ny"] > 200000:
        raise SystemExit("点が規則的な XY 格子に並んでいません（GH で同じ格子の点を出してください）")
    return out


def on_grid(points, g):
    """z of one model's points as a grid row (x running first), NaN where it has no point."""
    z = np.full(g["nx"] * g["ny"], np.nan)
    i = np.round((points[:, 0] - g["x0"]) / g["dx"]).astype(int)
    j = np.round((points[:, 1] - g["y0"]) / g["dy"]).astype(int)
    z[j * g["nx"] + i] = points[:, 2]
    return z


def rating_targets(project_dir, ids, criteria=None, rated=None):
    """{criterion: (indices into the rated models, mean score, label)}: each rater's own mean is taken out first, then
    added back as the overall mean, so a lenient and a strict rater count alike and the scale stays in stars.
    rated: [(folder, id)] when several projects are pooled (default: ids in project_dir). Their criteria are matched
    by label (custom ids are numbered per project); "star:<label>" names one by its label."""
    rated = rated or [(project_dir, m) for m in ids]
    docs = {d: reviews.load(d) for d in dict.fromkeys(d for d, _ in rated)}
    pos = {r: i for i, r in enumerate(rated)}
    labels = {}
    for doc in docs.values():  # the first project that has an id names it
        for c in doc["criteria"]:
            labels.setdefault(c["id"], c.get("label", c["id"]))
    first = next(iter(docs.values()))
    out = {}
    for crit in criteria or [c["id"] for c in first["criteria"] if c.get("enabled", True)]:
        label = crit[5:] if crit.startswith("star:") else labels.get(crit, crit)
        rs = []
        for d, doc in docs.items():
            cids = {c["id"] for c in doc["criteria"] if c.get("label", c["id"]) == label}
            rs += [(pos[d, r["model"]], r) for r in doc["ratings"]
                   if r.get("criterion") in cids and (d, r.get("model")) in pos and r.get("score")]
        if len(rs) < 10:
            continue
        overall = np.mean([r["score"] for _, r in rs])
        by_author = {}
        for _, r in rs:
            by_author.setdefault(r.get("author"), []).append(r["score"])
        sums = {}
        for i, r in rs:
            sums.setdefault(i, []).append(r["score"] - np.mean(by_author[r.get("author")]) + overall)
        idx = np.array(sorted(sums))
        out[crit] = (idx, np.array([np.mean(sums[i]) for i in idx]), label)
    return out


def metric_targets(rows, names):
    """{"metric:<name>": (indices into rows, values, name)} from each model's params.json "metrics" (the numbers
    GH computed). rows: [(project folder, model id)]. Names with fewer than 10 values are left out."""
    vals = {n: [] for n in names}
    for i, (pdir, mid) in enumerate(rows):
        try:
            with open(os.path.join(pdir, "images", mid, "params.json"), encoding="utf-8") as f:
                m = json.load(f).get("metrics") or {}
        except (OSError, ValueError):
            continue
        for n in names:
            v = m.get(n)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v):
                vals[n].append((i, float(v)))
    return {"metric:" + n: (np.array([i for i, _ in p]), np.array([v for _, v in p]), n)
            for n, p in vals.items() if len(p) >= 10}


def parse_objective(text):
    """"custom1=1, metric:面積=-0.5" -> [("custom1", 1.0), ("metric:面積", -0.5)]; the weight defaults to 1.
    Parts weighted 0 are dropped."""
    out = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        spec, _, w = part.rpartition("=") if "=" in part else (part, "", "1")
        try:
            w = float(w)
        except ValueError:
            raise SystemExit("重みが数ではありません: %s" % part)
        if w:
            out.append((spec.strip(), w))
    if not out:
        raise SystemExit("目標にする評価項目・評価指標がありません（重みがすべて 0）")
    return out


def objective_target(project_dir, ids, text, rows=None, rated=None):
    """{"objective": (indices, values, label)}: one target from ★ criteria and evaluation metrics ("metric:<name>").
    One part: its own values times the weight (stars stay stars; a negative weight: smaller is better).
    Several: each standardised over the models that have all of them, weighted and summed.
    ids: the rated project's models (the ★ come from its reviews.json); rows: [(folder, id)] of every model
    whose metrics may be used (default: the rated ones), the rated ones first; rated: see rating_targets."""
    parts = parse_objective(text)
    stars = [s for s, _ in parts if not s.startswith("metric:")]
    rated = rated or [(project_dir, m) for m in ids]
    t = rating_targets(project_dir, ids, stars, rated) if stars else {}
    t.update(metric_targets(rows or rated, [s[7:] for s, _ in parts if s.startswith("metric:")]))
    missing = [s for s, _ in parts if s not in t]
    if missing:
        raise SystemExit("値が 10 件以上ない項目です: %s" % "、".join(missing))
    idx = np.array(sorted(set.intersection(*(set(t[s][0].tolist()) for s, _ in parts))))
    if len(idx) < 10:
        raise SystemExit("すべての項目の値がそろう案が 10 件未満です")
    total = np.zeros(len(idx))
    names = []
    for s, w in parts:
        i, y, label = t[s]
        v = dict(zip(i.tolist(), y))
        y = np.array([v[k] for k in idx])
        if len(parts) > 1:
            sd = y.std()
            if sd == 0:
                raise SystemExit("値がすべて同じ項目です: %s" % label)
            y = (y - y.mean()) / sd
        total += w * y
        names.append("%s ×%g" % (label, w))
    if len(parts) == 1:
        label = names[0][:-3] if parts[0][1] == 1 else names[0] + "（小さいほどよい）" * (parts[0][1] < 0)
    else:
        label = "総合: " + " ＋ ".join(names) + "（各項目を標準化して合計）"
    return {"objective": (idx, total, label)}


# ---------------------------------------------------------------- model
def features(Zc):
    return np.hstack([Zc, Zc ** 2])


def center_rows(Z):
    return Z - Z.mean(axis=1, keepdims=True)


class Ridge:
    """Ridge regression on standardised columns, solved through the SVD (fast for many lambdas)."""

    def fit(self, X, y, lam):
        self.mu, self.sd = X.mean(0), X.std(0)
        self.sd[self.sd == 0] = 1.0
        Xs = (X - self.mu) / self.sd
        U, s, Vt = np.linalg.svd(Xs, full_matrices=False)
        self.b = y.mean()
        self.w = Vt.T @ ((s / (s ** 2 + lam * s[0] ** 2)) * (U.T @ (y - self.b)))
        return self

    def predict(self, X):
        return (X - self.mu) / self.sd @ self.w + self.b


def _folds(n, seed=0):
    return np.array_split(np.random.default_rng(seed).permutation(n), FOLDS)


def cv_predict(y, svds):
    """Out-of-fold predictions for every lambda (lambdas x n) from each fold's precomputed SVD."""
    pred = np.zeros((len(LAMBDAS), len(y)))
    for train, test, U, s, XV in svds:
        yt = y[train]
        Uy = U.T @ (yt - yt.mean())
        for j, lam in enumerate(LAMBDAS):
            pred[j, test] = XV @ ((s / (s ** 2 + lam * s[0] ** 2)) * Uy) + yt.mean()
    return pred


def fold_svds(X, folds):
    """Per fold: (train, test, U, s, test rows projected on V), the scores-independent part of the fit."""
    out = []
    for test in folds:
        train = np.setdiff1d(np.arange(len(X)), test)
        mu, sd = X[train].mean(0), X[train].std(0)
        sd[sd == 0] = 1.0
        U, s, Vt = np.linalg.svd((X[train] - mu) / sd, full_matrices=False)
        out.append((train, test, U, s, ((X[test] - mu) / sd) @ Vt.T))
    return out


def r2(y, p):
    return 1 - np.sum((y - p) ** 2) / np.sum((y - y.mean()) ** 2)


def spearman(a, b):
    ra, rb = _ranks(a), _ranks(b)
    return float(np.corrcoef(ra, rb)[0, 1])


def _ranks(v):
    order = np.argsort(v, kind="mergesort")
    r = np.empty(len(v))
    r[order] = np.arange(len(v))
    for u in np.unique(v):  # ties share their mean rank
        m = v == u
        r[m] = r[m].mean()
    return r


def cross_validate(X, y, permutations=PERMUTATIONS, seed=0):
    """{lam, r2, spearman, p}: lambda by out-of-fold error; p from refitting on shuffled scores."""
    folds = _folds(len(y), seed)
    svds = fold_svds(X, folds)

    def best(yy):
        pred = cv_predict(yy, svds)
        j = int(np.argmin(((pred - yy) ** 2).sum(1)))
        return j, pred[j]

    j, p = best(y)
    score = r2(y, p)
    rng = np.random.default_rng(seed + 1)
    null = [r2(yp, best(yp)[1]) for yp in (rng.permutation(y) for _ in range(permutations))]
    return {"lam": float(LAMBDAS[j]), "r2": float(score), "spearman": spearman(y, p),
            "p": float((1 + sum(n >= score for n in null)) / (1 + permutations))}


# ---------------------------------------------------------------- spectrum (position-free input)
class Spectrum:
    """Log power of the height field per (wavelength, direction) band: where on the roof a wave lies does not
    matter, only how long it is and which way its crests run. Outside the roof counts as 0 (the same footprint
    for every model, so its edge adds the same to all).
    shortcut: no window against the footprint's edge, fine while every model shares one footprint."""

    def __init__(self, mask, nx, ny, dx=1.0, dy=1.0, n_wave=6, n_dir=6):
        self.mask, self.nx, self.ny = mask, nx, ny
        FX, FY = np.meshgrid(np.fft.fftfreq(nx, dx), np.fft.fftfreq(ny, dy))
        f = np.hypot(FX, FY)
        edges = np.geomspace(f[f > 0].min(), f.max() * 1.0001, n_wave + 1)
        wb = np.searchsorted(edges, f, side="right") - 1
        step = 180 / n_dir  # direction bands centred on 0, step, ...: an axis-aligned wave falls in one band
        db = ((np.degrees(np.arctan2(FY, FX)) + step / 2) % 180 // step).astype(int) % n_dir
        band = np.where((f > 0) & (wb >= 0) & (wb < n_wave), wb * n_dir + db, -1).ravel()
        used = np.unique(band[band >= 0])
        self.cells = np.flatnonzero(band >= 0)
        self.M = (band[self.cells, None] == used[None, :]).astype(float)
        self.M /= self.M.sum(0)                                  # mean power per band
        self.n_wave, self.n_dir, self.used = n_wave, n_dir, used
        self.wave = 1 / edges                                    # long to short
        self.eps = None

    def __call__(self, Zc):
        G = np.zeros((len(Zc), self.ny * self.nx))
        G[:, self.mask] = Zc
        P = np.abs(np.fft.fft2(G.reshape(-1, self.ny, self.nx))) ** 2
        power = P.reshape(len(Zc), -1)[:, self.cells] @ self.M
        if self.eps is None:  # fixed by the first (training) call, so shapes scored later compare
            self.eps = 1e-6 * power.mean()
        return np.log(power + self.eps)

    def table(self, values):
        """values per used band -> wavelength rows (long first) x direction columns, None where no band."""
        t = np.full(self.n_wave * self.n_dir, np.nan)
        t[self.used] = values
        return t

    def labels(self):
        step = 180 / self.n_dir
        waves = ["%.3g–%.3g" % (self.wave[i + 1], self.wave[i]) for i in range(self.n_wave)]
        # a wave travelling at angle a has its crests (ridges) at a + 90
        ridges = ["%d°" % ((d * step + 90) % 180) for d in range(self.n_dir)]
        return waves, ridges


# ---------------------------------------------------------------- best shape
def pca(Zc, share=0.95, cap=60):
    mean = Zc.mean(0)
    U, s, Vt = np.linalg.svd(Zc - mean, full_matrices=False)
    var = s ** 2 / (len(Zc) - 1)
    k = int(min(cap, np.searchsorted(np.cumsum(var) / var.sum(), share) + 1))
    return mean, Vt[:k], np.sqrt(var[:k])


def best_shape(score, Zc_all, steps=300, h=0.05):
    """The undulation (mean + principal components) score() rates highest, kept within the spread of the
    models (Mahalanobis radius at most the 95th percentile of theirs). score: shapes (n x points) -> n scores.
    Climbs from the 5 best models along a numerical gradient. Returns (zc, predicted score)."""
    mean, P, sd = pca(Zc_all)
    coef = (Zc_all - mean) @ P.T / sd                   # each model in standardised component units
    limit = np.percentile(np.linalg.norm(coef, axis=1), 95)
    k = len(sd)

    def shapes(C):
        return center_rows(mean + (C * sd) @ P)

    def one(c):
        return float(score(shapes(c[None]))[0])

    best_c, best_v = None, -np.inf
    for i in np.argsort(score(shapes(coef)))[-5:]:
        c, step = coef[i].copy(), limit / 20
        v = one(c)
        for _ in range(steps):
            E = np.eye(k) * h
            s = score(shapes(np.vstack([c + E, c - E])))
            g = (s[:k] - s[k:]) / (2 * h)
            gn = np.linalg.norm(g)
            if gn == 0:
                break
            c2 = c + step * g / gn
            r = np.linalg.norm(c2)
            if r > limit:
                c2 *= limit / r
            v2 = one(c2)
            if v2 > v:
                c, v = c2, v2
            else:
                step /= 2
                if step < limit * 1e-4:
                    break
        if v > best_v:
            best_c, best_v = c, v
    return shapes(best_c[None])[0], best_v


# ---------------------------------------------------------------- run
def fit(X, y, transform, Zc, permutations):
    """Cross-validate, fit, Haufe pattern (Cov(X, prediction), 2014) and the best shape for one input."""
    cv = cross_validate(X, y, permutations)
    model = Ridge().fit(X, y, cv["lam"])
    yhat = model.predict(X)
    pattern = ((X - X.mean(0)).T @ (yhat - yhat.mean())) / (len(y) - 1)
    zc, v = best_shape(lambda Zb: model.predict(transform(Zb)), Zc)
    return {"cv": cv, "weight": model.w, "pattern": pattern, "best": zc, "best_score": v,
            "best_train": float(yhat.max())}


def analyze(Z, targets, seeds=None, ids=None, permutations=PERMUTATIONS, grid=None, spacing=(1.0, 1.0)):
    """Z: models x grid cells (NaN outside the roof), grid [nx, ny] (square if None), spacing (dx, dy).
    targets: {crit: (indices, scores, label)}. Two inputs per criterion: "pixel" (every point's z and z²)
    and "spectrum" (log power per wavelength and direction)."""
    nx, ny = grid or [int(round(Z.shape[1] ** 0.5))] * 2
    mask = np.all(np.isfinite(Z), axis=0)
    Zm = Z[:, mask]
    level = float(Zm.mean())
    Zc = center_rows(Zm)
    spec = Spectrum(mask, nx, ny, *spacing)
    inputs = {"pixel": (features(Zc), features), "spectrum": (spec(Zc), spec)}
    out = {"mask": mask, "level": level, "mean": Zc.mean(0) + level, "spectrum": spec, "criteria": {}}
    for crit, (idx, y, label) in targets.items():
        res = {"label": label, "n": len(idx), "train_max": float(y.max()), "models": {}}
        for key, (X, transform) in inputs.items():
            m = fit(X[idx], y, transform, Zc, permutations)
            m["best"] = m["best"] + level
            res["models"][key] = m
        if seeds and ids:
            keys = sorted({k for i in idx for k, val in seeds[ids[i]].items() if isinstance(val, (int, float))})
            if keys:
                S = np.array([[float(seeds[ids[i]].get(k, np.nan)) for k in keys] for i in idx])
                if np.all(np.isfinite(S)):
                    res["params_cv"] = dict(cross_validate(S, y, permutations), names=keys)
        out["criteria"][crit] = res
    return out


def full_grid(values, mask):
    g = np.full(len(mask), np.nan)
    g[mask] = values
    return g


MODEL_TITLES = {"pixel": "各点の z と z² から", "spectrum": "波長×稜線の向きのスペクトルから"}


def write_outputs(out_dir, result, grid, name, layout=None):
    os.makedirs(out_dir, exist_ok=True)
    mask, spec = result["mask"], result["spectrum"]
    mean = full_grid(result["mean"], mask)
    waves, ridges = spec.labels()
    data = {"name": name, "grid": grid, "mean": _list(mean), "criteria": [],
            "spectrum": {"waves": waves, "ridges": ridges}}
    for crit, r in result["criteria"].items():
        d = {"id": crit, "label": r["label"], "n": r["n"], "train_max": r["train_max"],
             "params_cv": r.get("params_cv"), "models": []}
        for key, m in r["models"].items():
            best = full_grid(m["best"], mask)
            _write_points(os.path.join(out_dir, "best_%s_%s.csv" % (crit, key)), best, mask, layout)
            md = {"key": key, "title": MODEL_TITLES[key], "cv": m["cv"], "best_score": m["best_score"],
                  "best_train": m["best_train"]}
            if key == "pixel":
                wz, wz2 = np.split(m["weight"], 2)
                az, az2 = np.split(m["pattern"], 2)
                md["maps"] = [[t, _list(full_grid(v, mask)), True] for t, v in (
                    ("パターン z（評価が高い案ほど高い所：赤）", az), ("パターン z²（評価が高い案ほど起伏が大きい所：赤）", az2),
                    ("重み z", wz), ("重み z²", wz2))]
            else:
                md["bands"] = [[t, _list(spec.table(v))] for t, v in (
                    ("パターン（評価が高い案ほど強い成分：赤）", m["pattern"]), ("重み", m["weight"]))]
            md["maps"] = md.get("maps", []) + [["評価が最大になる形（予測）", _list(best), False],
                                               ["その形 − 平均形状", _list(best - mean), True]]
            d["models"].append(md)
        data["criteria"].append(d)
    with open(os.path.join(out_dir, "report.html"), "w", encoding="utf-8") as f:
        # labels come from reviews.json (may be imported from others): nothing in it may close the <script>
        js = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        f.write(REPORT.replace("/*DATA*/null", js.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")))


def _write_points(path, best, mask, layout):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        if layout:  # the roof's points back, for GH
            k = np.flatnonzero(mask)
            xs = layout["x0"] + (k % layout["nx"]) * layout["dx"]
            ys = layout["y0"] + (k // layout["nx"]) * layout["dy"]
            f.write("x,y,z\n" + "".join("%r,%r,%r\n" % (float(a), float(b), float(c))
                                        for a, b, c in zip(xs, ys, best[k])))
        else:
            f.write("value\n" + "".join("%r\n" % float(v) for v in best))


def _list(a):
    return [None if not np.isfinite(v) else round(float(v), 6) for v in a]


def parse_grid(text, n):
    if text:
        nx, ny = (int(v) for v in text.lower().split("x"))
    else:
        nx = ny = int(round(n ** 0.5))
    if nx * ny != n:
        raise SystemExit("格子 %dx%d と値の個数 %d が合いません（--grid NXxNY を指定してください）" % (nx, ny, n))
    return [nx, ny]


def main(argv=None):
    ap = argparse.ArgumentParser(description="屋根の高さ（値の列）と★評価の関係をリッジ回帰で調べる")
    ap.add_argument("project", nargs="+", help="プロジェクトフォルダ（複数はまとめて分析し、結果は最初のフォルダに保存）")
    ap.add_argument("--values", help="値の列の名前（1 つしかなければ省略可）")
    ap.add_argument("--grid", help="z だけの列のときの格子の点数 NXxNY（x が先に回る順）。省略時は正方形。点（x,y,z）なら不要")
    ap.add_argument("--criteria", help="評価項目の ID をカンマ区切り（例: custom1,custom2）。省略時は有効なものすべて")
    ap.add_argument("--objective", help="1 つの目標にまとめる項目と重み（例: custom1=1,metric:面積=-0.5）。"
                    "metric:<名前> は評価指標、負の重みは小さいほどよい。--criteria の代わり")
    ap.add_argument("--permutations", type=int, default=PERMUTATIONS, help="並べ替え検定の回数")
    a = ap.parse_args(argv)
    rated, Z, seeds, name, layout = load_projects(a.project, a.values)
    project, ids = a.project[0], range(len(rated))  # seeds is indexed by row: ids repeat between projects
    grid = [layout["nx"], layout["ny"]] if layout else parse_grid(a.grid, Z.shape[1])
    spacing = (layout["dx"] / 1000.0, layout["dy"] / 1000.0) if layout else (1.0, 1.0)  # mm -> m for the labels
    targets = (objective_target(project, None, a.objective, rated=rated) if a.objective else
               rating_targets(project, None, a.criteria.split(",") if a.criteria else None, rated))
    if not targets:
        raise SystemExit("評価が 10 件以上ある項目がありません")
    result = analyze(Z, targets, seeds, ids, a.permutations, grid, spacing)
    out_dir = os.path.join(project, "analysis", name)
    write_outputs(out_dir, result, grid, name, layout)
    for crit, r in result["criteria"].items():
        for key, m in r["models"].items():
            cv = m["cv"]
            print("%s（%s, %d 案）%s: 交差検証 R² %.3f / 順位相関 %.3f / p=%.3f / 最大化した形の予測 %.2f" % (
                r["label"], crit, r["n"], MODEL_TITLES[key], cv["r2"], cv["spearman"], cv["p"], m["best_score"]))
    print("→ %s" % os.path.join(out_dir, "report.html"))
    return out_dir, result


REPORT = r"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>高さと評価の分析</title>
<style>
:root{--bg:#fafaf9;--fg:#1c1917;--muted:#78716c;--line:#e7e5e4;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#1c1917;--fg:#f5f5f4;--muted:#a8a29e;--line:#44403c;--card:#292524}}
body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);font:14px/1.6 system-ui,sans-serif}
main{max-width:1100px;margin:auto}h1{font-size:20px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 8px}
.muted{color:var(--muted)}.maps{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px}
figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px}
figcaption{font-size:12px;margin-bottom:6px}canvas{width:100%;image-rendering:pixelated;display:block}
.scale{display:flex;justify-content:space-between;font-size:11px;color:var(--muted)}
h3{font-size:15px;margin:20px 0 4px}table{border-collapse:collapse;margin:8px 0}.bands td{width:28px;height:22px;padding:0;border:1px solid var(--line)}.bands th{font-size:11px;padding:2px 6px 2px 0}td,th{border-bottom:1px solid var(--line);padding:4px 12px 4px 0;text-align:left;font-weight:normal}
</style></head><body><main>
<h1>高さと評価の分析</h1>
<p class="muted" id="sub"></p>
<p class="muted">各評価を 2 通りの入力で予測します。「各点の z」は場所ごとの高さ、「スペクトル」は場所によらない波の長さと稜線の向きです。
格子の図は上から見た向き（x が右、y が上）。赤と青の図は 0 が白。交差検証 R² が 0 以下、または p が 0.05 より大きいものは、
このデータでは関係が確かめられていないので、図を読みすぎないこと。</p>
<div id="out"></div>
</main><script>
const D = /*DATA*/null;
const [nx, ny] = D.grid, S = D.spectrum;
document.getElementById("sub").textContent = "値の列: " + D.name + " ／ 格子 " + nx + "×" + ny;
function color(t, div) {  // t in [0,1]
  if (div) { const a = Math.abs(t * 2 - 1), c = Math.round(255 * (1 - a));
    return t > 0.5 ? [255, c, c] : [c, c, 255]; }
  return [Math.round(40 + 200 * t), Math.round(60 + 150 * t), Math.round(120 - 60 * t)];
}
function range(vals, div) {
  const fin = vals.filter((v) => v !== null);
  let lo = Math.min(...fin), hi = Math.max(...fin);
  if (div) { const m = Math.max(Math.abs(lo), Math.abs(hi)) || 1; lo = -m; hi = m; }
  return [lo, hi];
}
function scale(fig, lo, hi) {
  const s = document.createElement("div"); s.className = "scale";
  s.innerHTML = "<span>" + lo.toPrecision(3) + "</span><span>" + hi.toPrecision(3) + "</span>"; fig.appendChild(s);
}
function figure(title) {
  const fig = document.createElement("figure"), cap = document.createElement("figcaption");
  cap.textContent = title; fig.appendChild(cap); return fig;
}
function draw(title, vals, div) {
  const fig = figure(title);
  const cv = document.createElement("canvas"); cv.width = nx; cv.height = ny; fig.appendChild(cv);
  const [lo, hi] = range(vals, div);
  const img = cv.getContext("2d").createImageData(nx, ny);
  vals.forEach((v, k) => { const i = k % nx, j = Math.floor(k / nx), p = ((ny - 1 - j) * nx + i) * 4;
    const [r, g, b] = v === null ? [128, 128, 128] : color((v - lo) / (hi - lo || 1), div);
    img.data.set([r, g, b, v === null ? 40 : 255], p); });
  cv.getContext("2d").putImageData(img, 0, 0);
  scale(fig, lo, hi);
  return fig;
}
function bands(title, vals) {  // rows: wavelength (long first), columns: ridge direction
  const fig = figure(title), [lo, hi] = range(vals, true), nd = S.ridges.length;
  let h = '<table class="bands"><tr><th>波長＼稜線の向き</th>' + S.ridges.map((r) => "<th>" + r + "</th>").join("") + "</tr>";
  S.waves.forEach((w, i) => {
    h += "<tr><th>" + w + "</th>";
    for (let d = 0; d < nd; d++) { const v = vals[i * nd + d];
      const [r, g, b] = v === null ? [128, 128, 128] : color((v - lo) / (hi - lo || 1), true);
      h += '<td style="background:rgb(' + r + "," + g + "," + b + ')" title="' + (v === null ? "" : v.toPrecision(3)) + '"></td>'; }
    h += "</tr>"; });
  const box = document.createElement("div"); box.innerHTML = h + "</table>"; fig.appendChild(box);
  scale(fig, lo, hi);
  return fig;
}
const out = document.getElementById("out");
const row = (a, b) => "<tr><th>" + a + "</th><td>" + b + "</td></tr>";
const cvs = (c) => c.r2.toFixed(3) + "　順位相関 " + c.spearman.toFixed(3) + "　p=" + c.p.toFixed(3);
for (const c of D.criteria) {
  const h = document.createElement("h2"); h.textContent = c.label + "（" + c.id + "）"; out.appendChild(h);
  const t = document.createElement("table"), pc = c.params_cv;
  t.innerHTML = row("評価のある案", c.n) +
    c.models.map((m) => row("交差検証 R²（" + m.title + "）", cvs(m.cv))).join("") +
    (pc ? row("交差検証 R²（生成パラメータ " + pc.names.length + " 個から）", cvs(pc)) : "");
  out.appendChild(t);
  for (const m of c.models) {
    const h3 = document.createElement("h3"); h3.textContent = m.title; out.appendChild(h3);
    const p = document.createElement("p"); p.className = "muted";
    p.textContent = "最大化した形の予測点数 " + m.best_score.toFixed(2) + "（学習した案の予測の最高 " + m.best_train.toFixed(2) +
      "、実際の最高 " + c.train_max.toFixed(2) + "）";
    out.appendChild(p);
    const g = document.createElement("div"); g.className = "maps";
    if (m.key === "pixel") g.appendChild(draw("平均形状", D.mean, false));
    for (const [title, vals] of m.bands || []) g.appendChild(bands(title, vals));
    for (const [title, vals, div] of m.maps) g.appendChild(draw(title, vals, div));
    out.appendChild(g);
  }
}
</script></body></html>
"""

if __name__ == "__main__":
    main()
