"""analysis/workflow.py: sync (or not) -> spectrum analysis of one target (★ and metrics, weighted) -> the best
shape's CSV, reported as one JSON line."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analysis import workflow  # noqa: E402

N = 10


def make_project(root, n=40, seed=0):
    """n roofs on an N x N grid of x,y,z points, a bump of height a rated 1 + 4a."""
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(N), np.arange(N))
    ratings = []
    for i in range(n):
        a = rng.uniform(0, 1)
        z = (9000 + 1000 * a * np.exp(-((x - 5) ** 2 + (y - 5) ** 2) / 4) + rng.normal(0, 10, x.shape)).ravel()
        mid = "M%06d" % (i + 1)
        os.makedirs(os.path.join(root, "images", mid))
        with open(os.path.join(root, "images", mid, "屋根点.csv"), "w", encoding="utf-8") as f:
            f.write("x,y,z\n" + "".join("%.3f,%.3f,%.3f\n" % (j % N * 1500.0, j // N * 2000.0, z[j]) for j in range(N * N)))
        with open(os.path.join(root, "images", mid, "params.json"), "w", encoding="utf-8") as f:
            json.dump({"id": mid, "seeds": {"a": round(a, 3)}, "value_files": {"屋根点": "屋根点.csv"},
                       "metrics": {"高さ": 1000 * a, "柱": 5}}, f)
        ratings.append({"model": mid, "criterion": "custom1", "author": "A", "score": int(round(1 + 4 * a))})
    with open(os.path.join(root, "reviews.json"), "w", encoding="utf-8") as f:
        json.dump({"criteria": [{"id": "custom1", "label": "波", "enabled": True}], "ratings": ratings}, f)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proj = os.path.join(self.tmp, "rated")
        make_project(self.proj)

    def test_not_published_then_best_shape(self):
        res = workflow.run(self.proj, "custom1", cfg={}, connect=lambda cfg, p: None)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["synced"], "not published")
        self.assertTrue(res["best_csv"].endswith("best_objective_spectrum.csv"))
        self.assertTrue(os.path.isfile(res["report"]))
        self.assertEqual(len(workflow.read_points(res["best_csv"])), N * N)
        self.assertEqual((res["summary"]["label"], res["summary"]["n"]), ("波", 40))
        self.assertGreater(res["summary"]["r2"], 0.3)

    def test_sync_called_and_failure_does_not_stop(self):
        calls = []
        res = workflow.run(self.proj, "custom1", cfg={}, connect=lambda cfg, p: ("db", "slug"),
                           do_sync=lambda p, db, slug: calls.append((p, db, slug)))
        self.assertEqual((res["synced"], calls), ("synced", [(self.proj, "db", "slug")]))

        def boom(cfg, p):
            raise OSError("offline")
        res = workflow.run(self.proj, "custom1", cfg={}, connect=boom)
        self.assertEqual(res["synced"], "error: offline")
        self.assertTrue(res["ok"])

    def test_unknown_criterion_and_json_line(self):
        res = workflow.run(self.proj, "custom9", cfg={}, connect=lambda cfg, p: None)
        self.assertFalse(res["ok"])
        self.assertIn("値が 10 件以上ない項目", res["error"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = workflow.main([os.path.join(self.tmp, "nope"), "--objective", "custom1"])
        line = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual((code, line["ok"]), (1, False))

    def test_metrics_and_weights(self):
        from analysis import height_ratings as hr
        ids = ["M%06d" % (i + 1) for i in range(40)]
        stars = hr.objective_target(self.proj, ids, "custom1")["objective"]
        high = hr.objective_target(self.proj, ids, "metric:高さ")["objective"]
        low = hr.objective_target(self.proj, ids, "metric:高さ=-1")["objective"]
        self.assertEqual((stars[2], high[2], low[2]), ("波", "高さ", "高さ ×-1（小さいほどよい）"))
        np.testing.assert_allclose(low[1], -high[1])                       # one part: its own units
        both = hr.objective_target(self.proj, ids, "custom1=1, metric:高さ=0.5, metric:柱=0")["objective"]
        self.assertTrue(both[2].startswith("総合: 波 ×1 ＋ 高さ ×0.5"))        # 柱 weighted 0: left out
        self.assertAlmostEqual(float(both[1].mean()), 0, places=9)          # standardised parts
        with self.assertRaises(SystemExit):
            hr.objective_target(self.proj, ids, "metric:柱=1, custom1")    # a constant part cannot be scaled
        with self.assertRaises(SystemExit):
            hr.objective_target(self.proj, ids, "custom1=0")
        res = workflow.run(self.proj, "metric:高さ=-1", cfg={}, connect=lambda cfg, p: None)
        self.assertTrue(res["ok"], res)
        self.assertGreaterEqual(res["summary"]["predicted"], low[1].max())  # at least the lowest model's -高さ

    def test_several_projects(self):
        from analysis import height_ratings as hr
        other = os.path.join(self.tmp, "other")
        make_project(other, n=15, seed=1)
        path = os.path.join(other, "reviews.json")  # the same criterion under another id, plus a metric of its own
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        doc["criteria"][0]["id"] = "custom2"
        for r in doc["ratings"]:
            r["criterion"] = "custom2"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        for i in range(15):
            p = os.path.join(other, "images", "M%06d" % (i + 1), "params.json")
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            rec["metrics"]["別"] = i
            with open(p, "w", encoding="utf-8") as f:
                json.dump(rec, f)
        rows = hr.load_projects([self.proj, other])[0]
        self.assertEqual(len(rows), 55)  # the same ids in both stay apart
        idx, _, label = hr.rating_targets(self.proj, None, ["custom1"], rows)["custom1"]
        self.assertEqual((len(idx), label), (55, "波"))  # matched by label
        self.assertEqual(len(hr.objective_target(self.proj, None, "metric:別", rated=rows)["objective"][0]), 15)
        self.assertEqual(len(hr.objective_target(self.proj, None, "star:波", rated=rows)["objective"][0]), 55)
        res = workflow.run([self.proj, other], "custom1", cfg={}, connect=lambda cfg, p: None)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["summary"]["n"], res["synced"]), (55, "not published"))
        self.assertTrue(res["report"].startswith(self.proj))


if __name__ == "__main__":
    unittest.main()
