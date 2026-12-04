"""Roof shapes through a VAE: learn the space of shapes from many models (rated or not), predict the ★ ratings
from where each rated model lies in it (a Gaussian process), then decode the shape rated highest and list the
unrated models worth rating next.

  py -X utf8 analysis/height_vae.py <rated project> [<more rated projects>] --shapes <values-only project> [--values 屋根点] [--criteria custom1,custom2]

Needs PyTorch (analysis/requirements-vae.txt). Input: per model the x,y,z points a まとめ方「値の列」 metric saved
(images/<id>/<name>.csv); both projects' points are put on one XY grid. Ratings come from the rated project only.
Output (<rated project>/analysis/<name>/): vae.html, best_<criterion>_vae.csv (x,y,z for GH) and
next_<criterion>.csv (the --shapes models to rate next, with their GH parameters).

  VAE   each model's z minus its own mean, divided by the overall spread, zero-padded to a square of a multiple of 8
        cells; 3 convolutions down (40 -> 20 -> 10 -> 5), 12 latent dimensions, the same back up. Loss: MSE inside
        the roof + beta * KL. 90 % train, 10 % validation.
  GP    the rated models' latent means -> stars: RBF + noise, length and noise by the log marginal likelihood
        over a grid (the signal variance solved exactly). 5-fold cross-validation like height_ratings.
  best  100 000 random points with |z| <= 2.5 (and every model's own latent mean): the one with the highest
        prediction - 1 sd is decoded. next: the --shapes models with the highest prediction + 1 sd.
"""
import argparse
import csv
import json
import os
import sys

import numpy as np
import torch
from torch import nn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis import height_ratings as hr  # noqa: E402

LATENT = 12
EPOCHS = 200
BETA = 3e-3
RADIUS = 2.5
SAMPLES = 100000
NEXT = 20
LENGTHS = np.geomspace(0.1, 5, 12)    # times the median distance between the rated models
NOISES = np.geomspace(1e-3, 10, 13)   # noise variance / signal variance


# ---------------------------------------------------------------- loading
def load_projects(rated_dirs, shapes_dir=None, name=None):
    """(rows [(folder, id)] (rated models first, then the --shapes ones), Z (NaN off the roof), seeds per row, n rated,
    value name, layout): every model on one XY grid built from all the points, so the projects' cells line up."""
    dirs = [rated_dirs] if isinstance(rated_dirs, str) else list(rated_dirs)
    rows, Z, seeds, name, layout = hr.load_projects(dirs + ([shapes_dir] if shapes_dir else []), name)
    if layout is None:
        raise SystemExit("点（x,y,z）の CSV が必要です（z だけの列には対応していません）")
    return rows, Z, seeds, sum(d in dirs for d, _ in rows), name, layout


# ---------------------------------------------------------------- VAE
class VAE(nn.Module):
    def __init__(self, side, latent=LATENT):
        super().__init__()
        s = side // 8
        self.s = s
        self.enc = nn.Sequential(
            nn.Conv2d(1, 16, 4, 2, 1), nn.ReLU(), nn.Conv2d(16, 32, 4, 2, 1), nn.ReLU(),
            nn.Conv2d(32, 64, 4, 2, 1), nn.ReLU(), nn.Flatten(), nn.Linear(64 * s * s, 2 * latent))
        self.fc = nn.Linear(latent, 64 * s * s)
        self.dec = nn.Sequential(
            nn.ReLU(), nn.ConvTranspose2d(64, 32, 4, 2, 1), nn.ReLU(), nn.ConvTranspose2d(32, 16, 4, 2, 1), nn.ReLU(),
            nn.ConvTranspose2d(16, 1, 4, 2, 1))

    def encode(self, x):
        mu, logvar = self.enc(x).chunk(2, dim=1)
        return mu, logvar

    def decode(self, z):
        return self.dec(self.fc(z).view(-1, 64, self.s, self.s))

    def forward(self, x):
        mu, logvar = self.encode(x)
        return self.decode(mu + torch.randn_like(mu) * torch.exp(0.5 * logvar)), mu, logvar


class Shapes:
    """Grid rows (masked cells only, centred) <-> normalised square images."""

    def __init__(self, Zc, mask, nx, ny):
        self.mask, self.nx, self.ny = mask, nx, ny
        self.scale = float(Zc.std()) or 1.0
        self.side = -(-max(nx, ny) // 8) * 8
        self.cells = np.flatnonzero(mask)
        self.pix = (self.cells // nx) * self.side + self.cells % nx   # where each cell sits in the square image

    def images(self, Zc):
        X = np.zeros((len(Zc), self.side * self.side), np.float32)
        X[:, self.pix] = Zc / self.scale
        return torch.from_numpy(X.reshape(-1, 1, self.side, self.side))

    def rows(self, images):
        return images.reshape(len(images), -1)[:, self.pix].numpy().astype(float) * self.scale

    def image_mask(self):
        m = torch.zeros(self.side * self.side)
        m[self.pix] = 1
        return m.view(1, 1, self.side, self.side)


def train_vae(X, m, latent=LATENT, epochs=EPOCHS, beta=BETA, seed=0, batch=64, log=None):
    """(model, validation indices, validation reconstruction R² (share of the roof's variance kept))."""
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(X))
    n_val = max(1, len(X) // 10)
    val, train = order[:n_val], order[n_val:]
    model = VAE(X.shape[-1], latent)
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    cells = m.sum()

    def loss(x, out, mu, logvar):
        mse = (((out - x) * m) ** 2).sum((1, 2, 3)) / cells
        kl = -0.5 * (1 + logvar - mu ** 2 - logvar.exp()).sum(1)
        return (mse + beta * kl).mean()

    Xt = X[train]
    for ep in range(epochs):
        model.train()
        perm = torch.randperm(len(Xt))
        for i in range(0, len(Xt), batch):
            x = Xt[perm[i:i + batch]]
            out, mu, logvar = model(x)
            opt.zero_grad()
            loss(x, out, mu, logvar).backward()
            opt.step()
        if log and (ep + 1) % 50 == 0:
            log("  エポック %d: 検証の再構成 R² %.3f" % (ep + 1, _recon_r2(model, X[val], m)))
    model.eval()
    return model, val, _recon_r2(model, X[val], m)


def _recon_r2(model, x, m):
    with torch.no_grad():
        out = model.decode(model.encode(x)[0])
    return float(1 - (((out - x) * m) ** 2).sum() / ((x * m) ** 2).sum())


# ---------------------------------------------------------------- Gaussian process
def _sq_dist(A, B):
    return np.maximum((A ** 2).sum(1)[:, None] + (B ** 2).sum(1)[None, :] - 2 * A @ B.T, 0)


class _Eigs:
    """Per length: eigen-decomposition of the training kernel (unit signal variance), so every noise level and
    every set of scores is solved with matrix-vector products only."""

    def __init__(self, X, lengths):
        D = _sq_dist(X, X)
        self.X, self.lengths = X, lengths
        self.parts = [np.linalg.eigh(np.exp(-D / (2 * ell ** 2))) for ell in lengths]

    def select(self, y):
        """(length index, noise, signal variance, y mean) with the highest log marginal likelihood."""
        n, m = len(y), y.mean()
        best = None
        for i, (lam, Q) in enumerate(self.parts):
            b2 = (Q.T @ (y - m)) ** 2
            L = lam[:, None] + NOISES[None, :]
            s2 = (b2[:, None] / L).sum(0) / n                   # signal variance solved exactly
            lml = -0.5 * n * np.log(s2) - 0.5 * np.log(L).sum(0)
            j = int(np.argmax(lml))
            if best is None or lml[j] > best[0]:
                best = (lml[j], i, float(NOISES[j]), float(s2[j]))
        return best[1], best[2], best[3], float(m)

    def predict(self, y, Xs, choice=None, std=False):
        i, g, s2, m = choice or self.select(y)
        lam, Q = self.parts[i]
        ell = self.lengths[i]
        b = Q.T @ (y - m) / (lam + g)
        mean, sd = [], []
        for k in range(0, len(Xs), 10000):
            Rq = np.exp(-_sq_dist(Xs[k:k + 10000], self.X) / (2 * ell ** 2)) @ Q
            mean.append(m + Rq @ b)
            if std:  # of the underlying function (no rating noise): how sure the model is about the shape
                sd.append(np.sqrt(np.maximum(s2 * (1 - (Rq ** 2 / (lam + g)).sum(1)), 0)))
        mean = np.concatenate(mean)
        return (mean, np.concatenate(sd)) if std else mean


class GP:
    def fit(self, X, y):
        self.scale = np.median(np.sqrt(_sq_dist(X, X))[np.triu_indices(len(X), 1)]) or 1.0
        self.eigs = _Eigs(X, LENGTHS * self.scale)
        self.y = y
        self.choice = self.eigs.select(y)
        return self

    def predict(self, Xs):
        return self.eigs.predict(self.y, Xs, self.choice, std=True)

    def params(self):
        i, g, s2, m = self.choice
        return {"length": float(LENGTHS[i]), "noise": g, "signal_sd": float(np.sqrt(s2))}


def gp_cross_validate(X, y, permutations=hr.PERMUTATIONS, seed=0):
    """{r2, spearman, p} like height_ratings.cross_validate: out-of-fold predictions, the length and noise chosen
    inside each fold; p from doing the same on shuffled scores."""
    scale = np.median(np.sqrt(_sq_dist(X, X))[np.triu_indices(len(X), 1)]) or 1.0
    folds = []
    for test in hr._folds(len(y), seed):
        train = np.setdiff1d(np.arange(len(y)), test)
        folds.append((train, test, _Eigs(X[train], LENGTHS * scale)))

    def oof(yy):
        p = np.zeros(len(yy))
        for train, test, e in folds:
            p[test] = e.predict(yy[train], X[test])
        return p

    p = oof(y)
    score = hr.r2(y, p)
    rng = np.random.default_rng(seed + 1)
    null = [hr.r2(yp, oof(yp)) for yp in (rng.permutation(y) for _ in range(permutations))]
    return {"r2": float(score), "spearman": hr.spearman(y, p),
            "p": float((1 + sum(v >= score for v in null)) / (1 + permutations))}


def ball(n, d, radius, rng):
    v = rng.normal(size=(n, d))
    return v / np.linalg.norm(v, axis=1, keepdims=True) * radius * rng.uniform(size=(n, 1)) ** (1 / d)


# ---------------------------------------------------------------- run
def analyze(Z, n_rated, targets, latent=LATENT, epochs=EPOCHS, beta=BETA, seed=0, grid=None,
            permutations=hr.PERMUTATIONS, log=None):
    """Z: models x grid cells (rated first), targets: {crit: (indices into the rated models, scores, label)}."""
    nx, ny = grid or [int(round(Z.shape[1] ** 0.5))] * 2
    mask = np.all(np.isfinite(Z), axis=0)
    Zm = Z[:, mask]
    level = float(Zm.mean())
    Zc = hr.center_rows(Zm)
    sh = Shapes(Zc, mask, nx, ny)
    X = sh.images(Zc)
    model, val, val_r2 = train_vae(X, sh.image_mask(), latent, epochs, beta, seed, log=log)
    with torch.no_grad():
        mu = model.encode(X)[0].numpy().astype(float)

    def decode(z):
        with torch.no_grad():
            return hr.center_rows(sh.rows(model.decode(torch.as_tensor(z, dtype=torch.float32)))) + level

    steps = np.linspace(-2, 2, 5)
    out = {"mask": mask, "level": level, "val_r2": val_r2, "n_shapes": len(Z), "beta": beta, "epochs": epochs,
           "mean": Zc.mean(0) + level, "inside": float(np.mean(np.linalg.norm(mu, axis=1) <= RADIUS)),
           "recon": [(Zm[i], decode(mu[i:i + 1])[0]) for i in val[:4]],
           "axes": [(float(mu[:, a].std()), decode(np.outer(steps, np.eye(latent)[a]))) for a in range(latent)],
           "criteria": {}}
    rng = np.random.default_rng(seed)
    cand = np.vstack([ball(SAMPLES, latent, RADIUS, rng), mu])  # the models' own points: shapes known to exist
    for crit, (idx, y, label) in targets.items():
        gp = GP().fit(mu[idx], y)
        pred, sd = gp.predict(cand)
        k = int(np.argmax(pred - sd))
        res = {"label": label, "n": len(idx), "train_max": float(y.max()), "gp": gp.params(),
               "cv": gp_cross_validate(mu[idx], y, permutations, seed),
               "best": decode(cand[k:k + 1])[0], "best_pred": float(pred[k]), "best_sd": float(sd[k]),
               "best_train": float(gp.predict(mu[idx])[0].max()), "next": []}
        if len(Z) > n_rated:
            p2, s2 = gp.predict(mu[n_rated:])
            for j in np.argsort(-(p2 + s2))[:NEXT]:
                res["next"].append((n_rated + int(j), float(p2[j]), float(s2[j])))
        out["criteria"][crit] = res
    return out


def write_outputs(out_dir, result, grid, name, layout, ids, seeds):
    os.makedirs(out_dir, exist_ok=True)
    mask = result["mask"]
    full = lambda v: _list(hr.full_grid(v, mask))  # noqa: E731
    data = {"name": name, "grid": grid, "mean": full(result["mean"]), "val_r2": result["val_r2"],
            "n_shapes": result["n_shapes"], "beta": result["beta"], "epochs": result["epochs"],
            "inside": result["inside"], "radius": RADIUS,
            "recon": [[full(a), full(b)] for a, b in result["recon"]],
            "axes": [[sd, [full(s) for s in shapes]] for sd, shapes in result["axes"]], "criteria": []}
    for crit, r in result["criteria"].items():
        best = hr.full_grid(r["best"], mask)
        hr._write_points(os.path.join(out_dir, "best_%s_vae.csv" % crit), best, mask, layout)
        rows = [(ids[i], p, s, seeds[i]) for i, p, s in r["next"]]
        keys = sorted({k for *_, sd in rows for k in sd})
        if rows:
            with open(os.path.join(out_dir, "next_%s.csv" % crit), "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(["id", "predicted", "sd", "predicted+sd"] + keys)
                for mid, p, s, sd in rows:
                    w.writerow([mid, "%.3f" % p, "%.3f" % s, "%.3f" % (p + s)] + [sd.get(k, "") for k in keys])
        data["criteria"].append({
            "id": crit, "label": r["label"], "n": r["n"], "train_max": r["train_max"], "cv": r["cv"], "gp": r["gp"],
            "best": _list(best), "best_pred": r["best_pred"], "best_sd": r["best_sd"], "best_train": r["best_train"],
            "keys": keys, "next": [[mid, p, s, [sd.get(k) for k in keys]] for mid, p, s, sd in rows]})
    with open(os.path.join(out_dir, "vae.html"), "w", encoding="utf-8") as f:
        # labels come from reviews.json (may be imported from others): nothing in it may close the <script>
        js = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        f.write(REPORT.replace("/*DATA*/null", js.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")))


def _list(a):
    return [None if v is None or not np.isfinite(v) else round(float(v), 6) for v in a]


def main(argv=None):
    ap = argparse.ArgumentParser(description="屋根の形を VAE で学び、潜在空間のガウス過程で★評価を予測する")
    ap.add_argument("project", nargs="+", help="評価のあるプロジェクトフォルダ（複数はまとめて分析し、結果は最初のフォルダに保存）")
    ap.add_argument("--shapes", help="評価のない案（値だけ）のプロジェクトフォルダ。形の学習に加え、次に評価する案をここから選ぶ")
    ap.add_argument("--values", help="点の CSV の名前（1 つしかなければ省略可）")
    ap.add_argument("--criteria", help="評価項目の ID をカンマ区切り（例: custom1,custom2）。省略時は有効なものすべて")
    ap.add_argument("--objective", help="1 つの目標にまとめる項目と重み（例: custom1=1,metric:面積=-0.5）。"
                    "評価指標は --shapes の案の値も学習に使う。--criteria の代わり")
    ap.add_argument("--epochs", type=int, default=EPOCHS)
    ap.add_argument("--beta", type=float, default=BETA, help="KL の重み（大きいほど潜在空間がなめらか、再構成は粗く）")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--permutations", type=int, default=hr.PERMUTATIONS, help="並べ替え検定の回数")
    a = ap.parse_args(argv)
    rows, Z, seeds, n_rated, name, layout = load_projects(a.project, a.shapes, a.values)
    project, ids, rated = a.project[0], [m for _, m in rows], rows[:n_rated]
    if len(a.project) > 1:  # model ids repeat between projects: say which one
        ids = ["%s/%s" % (os.path.basename(os.path.normpath(d)), m) for d, m in rows]
    if a.objective:
        targets = hr.objective_target(project, None, a.objective, rows, rated)
    else:
        targets = hr.rating_targets(project, None, a.criteria.split(",") if a.criteria else None, rated)
    if not targets:
        raise SystemExit("評価が 10 件以上ある項目がありません")
    print("%d 案（評価のある案 %d）で VAE を学習します" % (len(ids), n_rated))
    grid = [layout["nx"], layout["ny"]]
    result = analyze(Z, n_rated, targets, epochs=a.epochs, beta=a.beta, seed=a.seed, grid=grid,
                     permutations=a.permutations, log=print)
    print("検証の再構成 R² %.3f ／ 潜在の平均が半径 %.1f 内にある案 %.0f%%" % (
        result["val_r2"], RADIUS, 100 * result["inside"]))
    out_dir = os.path.join(project, "analysis", name)
    write_outputs(out_dir, result, grid, name, layout, ids, seeds)
    for crit, r in result["criteria"].items():
        cv = r["cv"]
        print("%s（%s, %d 案）: 交差検証 R² %.3f / 順位相関 %.3f / p=%.3f / 最大化した形の予測 %.2f±%.2f" % (
            r["label"], crit, r["n"], cv["r2"], cv["spearman"], cv["p"], r["best_pred"], r["best_sd"]))
    print("→ %s" % os.path.join(out_dir, "vae.html"))
    return out_dir, result


REPORT = r"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>形の空間と評価</title>
<style>
:root{--bg:#fafaf9;--fg:#1c1917;--muted:#78716c;--line:#e7e5e4;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#1c1917;--fg:#f5f5f4;--muted:#a8a29e;--line:#44403c;--card:#292524}}
body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);font:14px/1.6 system-ui,sans-serif}
main{max-width:1100px;margin:auto}h1{font-size:20px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 8px}
.muted{color:var(--muted)}.maps{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px}
.axis{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-bottom:12px}
figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px}
figcaption{font-size:12px;margin-bottom:6px}canvas{width:100%;image-rendering:pixelated;display:block}
.scale{display:flex;justify-content:space-between;font-size:11px;color:var(--muted)}
h3{font-size:15px;margin:20px 0 4px}table{border-collapse:collapse;margin:8px 0}.wide{overflow-x:auto}
td,th{border-bottom:1px solid var(--line);padding:4px 12px 4px 0;text-align:left;font-weight:normal;white-space:nowrap}
</style></head><body><main>
<h1>形の空間と評価</h1>
<p class="muted" id="sub"></p>
<p class="muted">評価のない案も含めた全案の屋根の形を VAE で潜在空間に写し、評価のある案の位置から★をガウス過程で予測します。
格子の図は上から見た向き（x が右、y が上）。交差検証 R² が 0 以下、または p が 0.05 より大きい項目は、このデータでは関係が確かめられていません。</p>
<div id="out"></div>
</main><script>
const D = /*DATA*/null;
const [nx, ny] = D.grid;
document.getElementById("sub").textContent = "値の列: " + D.name + " ／ 格子 " + nx + "×" + ny + " ／ " + D.n_shapes +
  " 案で学習（" + D.epochs + " エポック、β=" + D.beta + "）／ 検証の再構成 R² " + D.val_r2.toFixed(3);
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
  s.innerHTML = "<span>" + lo.toPrecision(5) + "</span><span>" + hi.toPrecision(5) + "</span>"; fig.appendChild(s);
}
function figure(title) {
  const fig = document.createElement("figure"), cap = document.createElement("figcaption");
  cap.textContent = title; fig.appendChild(cap); return fig;
}
function draw(title, vals, div, fixed) {  // fixed: [lo, hi] shared by a row of shapes
  const fig = figure(title);
  const cv = document.createElement("canvas"); cv.width = nx; cv.height = ny; fig.appendChild(cv);
  const [lo, hi] = fixed || range(vals, div);
  const img = cv.getContext("2d").createImageData(nx, ny);
  vals.forEach((v, k) => { const i = k % nx, j = Math.floor(k / nx), p = ((ny - 1 - j) * nx + i) * 4;
    const [r, g, b] = v === null ? [128, 128, 128] : color(Math.min(1, Math.max(0, (v - lo) / (hi - lo || 1))), div);
    img.data.set([r, g, b, v === null ? 40 : 255], p); });
  cv.getContext("2d").putImageData(img, 0, 0);
  scale(fig, lo, hi);
  return fig;
}
const joint = (list) => range([].concat(...list), false);
const out = document.getElementById("out");
const add = (tag, text, cls) => { const e = document.createElement(tag); e.textContent = text;
  if (cls) e.className = cls; out.appendChild(e); return e; };
const grid = (cls) => { const g = document.createElement("div"); g.className = cls || "maps"; out.appendChild(g); return g; };
const row = (a, b) => "<tr><th>" + a + "</th><td>" + b + "</td></tr>";
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => "&#" + c.charCodeAt(0) + ";");

add("h2", "再構成の例（検証用の案）");
add("p", "左が元の形、右が VAE を通した形（同じ色の幅）。", "muted");
let g = grid();
D.recon.forEach(([a, b], i) => { const r = joint([a, b]);
  g.appendChild(draw("例 " + (i + 1) + " 元", a, false, r)); g.appendChild(draw("例 " + (i + 1) + " 再構成", b, false, r)); });

add("h2", "潜在の各軸");
add("p", "1 本の軸だけを −2〜+2 に動かし、ほかを 0 にしたときの形（行ごとに同じ色の幅）。案の散らばり（標準偏差）が小さい軸は、ほとんど使われていない軸です。", "muted");
D.axes.forEach(([sd, shapes], a) => {
  add("h3", "軸 " + (a + 1) + "（案の標準偏差 " + sd.toFixed(2) + "）");
  const r = joint(shapes), gg = grid("axis");
  shapes.forEach((s, i) => gg.appendChild(draw((i - 2 > 0 ? "+" : "") + (i - 2), s, false, r)));
});

for (const c of D.criteria) {
  add("h2", c.label + "（" + c.id + "）");
  const t = document.createElement("table"), cv = c.cv;
  t.innerHTML = row("評価のある案", c.n) +
    row("交差検証 R²", cv.r2.toFixed(3) + "　順位相関 " + cv.spearman.toFixed(3) + "　p=" + cv.p.toFixed(3)) +
    row("ガウス過程", "長さ " + c.gp.length.toFixed(2) + "（案どうしの距離の中央値に対する比）　ノイズ/信号の分散 " +
        c.gp.noise.toPrecision(2) + "　信号の標準偏差 " + c.gp.signal_sd.toFixed(2)) +
    row("最大化した形の予測", c.best_pred.toFixed(2) + " ± " + c.best_sd.toFixed(2) + "（学習した案の予測の最高 " +
        c.best_train.toFixed(2) + "、実際の最高 " + c.train_max.toFixed(2) + "）");
  out.appendChild(t);
  add("p", "最大化した形：潜在空間の半径 " + D.radius + " 内（全案の " + Math.round(D.inside * 100) +
    "% がこの中）と各案の位置から「予測 − 標準偏差」が最大の点。", "muted");
  g = grid();
  const r = joint([c.best, D.mean]);
  g.appendChild(draw("評価が最大になる形（予測）", c.best, false, r));
  g.appendChild(draw("平均形状", D.mean, false, r));
  g.appendChild(draw("その形 − 平均形状", c.best.map((v, k) => v === null ? null : v - D.mean[k]), true));
  if (c.next.length) {
    add("h3", "次に評価する案（予測 + 標準偏差の上位）");
    const box = grid("wide");
    box.innerHTML = "<table><tr><th>案</th><th>予測</th><th>標準偏差</th>" +
      c.keys.map((k) => "<th>" + esc(k) + "</th>").join("") + "</tr>" +
      c.next.map(([id, p, s, vals]) => "<tr><td>" + esc(id) + "</td><td>" + p.toFixed(2) + "</td><td>" + s.toFixed(2) +
        "</td>" + vals.map((v) => "<td>" + (v === null ? "" : esc(v)) + "</td>").join("") + "</tr>").join("") + "</table>";
  }
}
</script></body></html>
"""

if __name__ == "__main__":
    main()
