"""analysis/height_vae.py on synthetic roofs set by two parameters, the score following one of them.
Skipped without PyTorch (analysis/requirements-vae.txt; not installed in CI)."""
import csv
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

try:
    import torch  # noqa: F401
except ImportError:
    raise unittest.SkipTest("PyTorch がありません（analysis/requirements-vae.txt）")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis import height_vae as hv  # noqa: E402

N = 12


def roofs(n, seed=0):
    """n roofs on an N x N grid, x running first: a bump of height a (0..1) along a ridge at position b (0..1);
    NaN in one corner cell. Returns (Z, a, b)."""
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(N), np.arange(N))
    a, b = rng.uniform(0, 1, n), rng.uniform(0, 1, n)
    Z = np.array([9000 + 1000 * ai * np.exp(-((x - 2 - 7 * bi) ** 2 + (y - 6) ** 2) / 6).ravel()
                  + 300 * np.sin(2 * np.pi * (x - 2 - 7 * bi) / 12).ravel() for ai, bi in zip(a, b)])
    Z += rng.normal(0, 10, Z.shape)
    Z[:, -1] = np.nan
    return Z, a, b


class HeightVaeTests(unittest.TestCase):
    def test_predicts_the_score_and_finds_a_better_shape(self):
        Z, a, b = roofs(240)
        idx = np.arange(120)  # the first half rated, the rest only shapes
        y = 1 + 4 * a[idx] + np.random.default_rng(1).normal(0, 0.2, len(idx))
        res = hv.analyze(Z, 120, {"c": (idx, y, "高さ")}, latent=4, epochs=60, permutations=5)
        r = res["criteria"]["c"]
        self.assertGreater(res["val_r2"], 0.5)
        self.assertGreater(r["cv"]["r2"], 0.5, r["cv"])
        self.assertGreaterEqual(r["best_pred"], r["best_train"] - 1e-9)
        self.assertTrue(res["mask"][:-1].all() and not res["mask"][-1])
        self.assertEqual(len(r["next"]), hv.NEXT)
        self.assertTrue(all(i >= 120 for i, *_ in r["next"]))           # only unrated models are proposed
        self.assertGreater(np.mean([a[i] for i, *_ in r["next"]]), 0.5)  # and they lean to high bumps

    def test_project_files_to_report(self):
        Z, a, b = roofs(60, seed=2)
        x0, y0, dx, dy = 36029.43, -97419.31, 1697.2, 2184.6
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rated, shapes = os.path.join(tmp, "rated"), os.path.join(tmp, "shapes")
        ratings = []
        for i, z in enumerate(Z):
            project, mid = (rated, "M%06d" % (i + 1)) if i < 30 else (shapes, "M%06d" % (i - 29))
            os.makedirs(os.path.join(project, "images", mid))
            k = np.flatnonzero(np.isfinite(z))
            if project == shapes:
                k = k[k % N > 0]  # this project's roofs lack a column: the joint grid must still line up
            with open(os.path.join(project, "images", mid, "屋根点.csv"), "w", encoding="utf-8") as f:
                f.write("x,y,z\n" + "".join("%.6f,%.6f,%.6f\n" % (x0 + (j % N) * dx, y0 + (j // N) * dy, z[j]) for j in k))
            with open(os.path.join(project, "images", mid, "params.json"), "w", encoding="utf-8") as f:
                json.dump({"id": mid, "seeds": {"a": round(float(a[i]), 3), "b": round(float(b[i]), 3)},
                           "value_files": {"屋根点": "屋根点.csv"}}, f)
            if project == rated:
                ratings.append({"model": mid, "criterion": "custom1", "author": "A", "score": int(1 + 4 * a[i])})
        with open(os.path.join(rated, "reviews.json"), "w", encoding="utf-8") as f:
            json.dump({"criteria": [{"id": "custom1", "label": "波</script>", "enabled": True}], "ratings": ratings}, f)
        ids, Zj, seeds, n_rated, name, layout = hv.load_projects(rated, shapes)
        self.assertEqual((len(ids), n_rated, layout["nx"], layout["ny"]), (60, 30, N, N))
        self.assertAlmostEqual(Zj[30][1], Z[30][1], places=4)  # same cell in both projects
        self.assertTrue(np.isnan(Zj[30][0]))
        hv.main([rated, "--shapes", shapes, "--epochs", "5", "--permutations", "2"])
        out = os.path.join(rated, "analysis", "屋根点")
        with open(os.path.join(out, "vae.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("/*DATA*/null", html)
        self.assertEqual(html.count("</script>"), 1)  # the label "波</script>" cannot end the script early
        best = np.loadtxt(os.path.join(out, "best_custom1_vae.csv"), delimiter=",", skiprows=1)
        self.assertEqual(best.shape, (N * N - 1 - N, 3))                 # inside every model's roof
        with open(os.path.join(out, "next_custom1.csv"), encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["id", "predicted", "sd", "predicted+sd", "a", "b"])
        self.assertEqual(len(rows), 1 + hv.NEXT)


if __name__ == "__main__":
    unittest.main()
