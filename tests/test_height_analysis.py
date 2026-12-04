"""analysis/height_ratings.py on synthetic roofs whose score is known: high where one corner is raised."""
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis import height_ratings as hr  # noqa: E402

N = 12


def roofs(n, seed=0):
    """n random smooth roofs (sums of bumps) on an N x N grid, x running first; NaN in one corner cell."""
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(N), np.arange(N))
    Z = np.zeros((n, N * N))
    for m in range(n):
        for _ in range(4):
            cx, cy, h = rng.uniform(0, N), rng.uniform(0, N), rng.normal(0, 1000)
            Z[m] += (h * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / 8)).ravel()
    Z += 9000
    Z[:, -1] = np.nan
    region = ((x < 4) & (y < 4)).ravel()
    return Z, region, rng


class HeightAnalysisTests(unittest.TestCase):
    def test_finds_the_region_and_a_better_shape(self):
        Z, region, rng = roofs(160)
        Zc = Z - np.nanmean(Z, axis=1, keepdims=True)
        y = 3 + np.nanmean(Zc[:, region], axis=1) / 500 + rng.normal(0, 0.2, len(Z))
        res = hr.analyze(Z, {"c": (np.arange(len(Z)), y, "角")}, permutations=20)
        r = res["criteria"]["c"]["models"]["pixel"]
        self.assertGreater(r["cv"]["r2"], 0.3)
        self.assertLess(r["cv"]["p"], 0.1)
        pat = hr.full_grid(np.split(r["pattern"], 2)[0], res["mask"])
        self.assertGreater(np.nanmean(pat[region]), np.nanmean(pat[~region]))  # the raised corner shows
        self.assertTrue(res["mask"][:-1].all() and not res["mask"][-1])          # the NaN cell is left out
        self.assertGreaterEqual(r["best_score"], r["best_train"] - 1e-9)        # no worse than the best model
        best = hr.full_grid(r["best"], res["mask"])
        self.assertGreater(np.nanmean(best[region]), np.nanmean(best[~region]))

    def test_project_files_to_report(self):
        Z, region, rng = roofs(30, seed=1)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ratings = []
        for i, z in enumerate(Z):
            mid = "M%06d" % (i + 1)
            os.makedirs(os.path.join(tmp, "images", mid))
            with open(os.path.join(tmp, "images", mid, "高さ.csv"), "w", encoding="utf-8") as f:
                f.write("value\n" + "".join("%r\n" % float(v) for v in z))
            with open(os.path.join(tmp, "images", mid, "params.json"), "w", encoding="utf-8") as f:
                json.dump({"id": mid, "seeds": {"a": i % 5, "b": i // 5}, "value_files": {"高さ": "高さ.csv"}}, f)
            for author, bias in (("A", 0), ("B", 1)):  # B rates everything one star higher
                ratings.append({"model": mid, "criterion": "custom1", "author": author, "score": int(1 + i % 4 + bias)})
        with open(os.path.join(tmp, "reviews.json"), "w", encoding="utf-8") as f:
            json.dump({"criteria": [{"id": "custom1", "label": "波</script>", "enabled": True}], "ratings": ratings}, f)
        targets = hr.rating_targets(tmp, ["M%06d" % (i + 1) for i in range(30)])
        idx, y, label = targets["custom1"]
        self.assertEqual((len(idx), label), (30, "波</script>"))
        self.assertAlmostEqual(y[0], 1.5)  # both raters' 1 and 2 count alike: their means taken out, overall mean back
        hr.main([tmp, "--grid", "%dx%d" % (N, N), "--permutations", "5"])
        out = os.path.join(tmp, "analysis", "高さ")
        with open(os.path.join(out, "report.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn("/*DATA*/null", html)
        self.assertEqual(html.count("</script>"), 1)  # the label "波</script>" cannot end the script early
        best = np.loadtxt(os.path.join(out, "best_custom1_spectrum.csv"), skiprows=1)
        self.assertEqual(len(best), N * N)
        self.assertTrue(np.isnan(best[-1]))
        with self.assertRaises(SystemExit):
            hr.parse_grid("5x5", N * N)

    def test_spectrum_sees_waves_wherever_they_are(self):
        """Score = height of a wave of one length and direction at a random phase (so at no fixed place), next to
        an unrated longer wave the other way: the spectrum tells them apart, point by point z² mixes them."""
        rng = np.random.default_rng(4)
        n = 160
        x, y = np.meshgrid(np.arange(N), np.arange(N))
        amp, other = rng.uniform(0, 1, n), rng.uniform(0, 1, n)
        wave = lambda a, v, length: a * np.sin(2 * np.pi * v / length + rng.uniform(0, 2 * np.pi)).ravel() * 1000
        Z = np.array([wave(a, y, 4) + wave(b, x, 12) + rng.normal(0, 100, N * N) for a, b in zip(amp, other)]) + 9000
        res = hr.analyze(Z, {"c": (np.arange(n), 1 + 4 * amp, "波")}, permutations=10)
        m = res["criteria"]["c"]["models"]
        self.assertGreater(m["spectrum"]["cv"]["r2"], 0.8)
        self.assertGreater(m["spectrum"]["cv"]["r2"], m["pixel"]["cv"]["r2"])
        spec = res["spectrum"]
        t = spec.table(m["spectrum"]["pattern"]).reshape(spec.n_wave, spec.n_dir)
        waves, ridges = spec.labels()
        i, d = np.unravel_index(np.nanargmax(t), t.shape)
        self.assertEqual(ridges[d], "0°")          # crests run along x (the wave travels along y)
        lo, hi = (float(v) for v in waves[i].split("–"))
        self.assertTrue(lo <= 4 <= hi, waves[i])   # wavelength 4 cells

    def test_points_on_a_grid(self):
        """x,y,z points in any order, y running first and downwards, only inside the roof: back on their grid."""
        Z, region, rng = roofs(3, seed=2)
        x0, y0, dx, dy = 36029.43, -97419.31, 1697.2, 2184.6
        g = None
        rows = []
        for z in Z:
            pts = [[x0 + (k % N) * dx, y0 + (k // N) * dy, z[k]] for k in range(N * N) if np.isfinite(z[k])]
            pts = [p for p in pts if not (p[0] > x0 + 9 * dx and p[1] > y0 + 9 * dy)]  # a corner outside the roof
            rows.append(np.array(pts)[rng.permutation(len(pts))])
        g = hr.grid_layout(np.vstack(rows))
        self.assertEqual((g["nx"], g["ny"]), (N, N))
        self.assertAlmostEqual(g["dx"], dx, places=0)
        back = hr.on_grid(rows[0], g)
        self.assertTrue(np.isnan(back[-1]))                    # the corner outside: empty
        self.assertAlmostEqual(back[0], Z[0][0])
        self.assertAlmostEqual(back[N + 1], Z[0][N + 1])


if __name__ == "__main__":
    unittest.main()
