"""Generation time estimate from earlier runs (common/eta.py) and its use in generate.run."""
import json
import os
import random
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import eta, projects  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402


def rec(cols, seed, fp="A", overhead=2.0):
    """solve time grows with the column count; the seed has no effect"""
    return {"fp": fp, "solve": 5.0 + 0.5 * cols, "total": 5.0 + 0.5 * cols + overhead,
            "x": {"cols": float(cols), "seed": float(seed)}}


class EstimatorTests(unittest.TestCase):
    def test_learns_what_makes_a_model_slow(self):
        r = random.Random(1)
        hist = [rec(r.randint(5, 30), r.randint(0, 99)) for _ in range(60)]
        est = eta.Estimator(hist, "A", ["cols", "seed"])
        self.assertAlmostEqual(est.overhead, 2.0)
        self.assertAlmostEqual(est.predict({"cols": 10, "seed": 3}), 12.0, delta=0.3)
        self.assertAlmostEqual(est.predict({"cols": 30, "seed": 3}), 22.0, delta=0.3)
        self.assertIn("同じ定義の過去 60 モデル", est.basis())

    def test_edited_definition_falls_back_to_the_whole_file(self):
        hist = [rec(10, i, fp="old") for i in range(40)] + [rec(10, i, fp="new") for i in range(3)]
        est = eta.Estimator(hist, "new", ["cols"])
        self.assertEqual(est.n, 43)
        self.assertIn("同じ GH ファイル", est.basis())
        # enough records of the edited definition: only those count
        hist += [dict(rec(10, i, fp="new"), solve=30.0, total=32.0) for i in range(10)]
        self.assertTrue(eta.Estimator(hist, "new", ["cols"]).same_definition)

    def test_few_records_give_the_mean_only(self):
        est = eta.Estimator([rec(5, 0), rec(30, 0)], None, ["cols"])
        self.assertEqual(est.feats, [])
        self.assertAlmostEqual(est.predict({"cols": 30}), (7.5 + 20) / 2 + 2)

    def test_extrapolation_is_bounded(self):
        est = eta.Estimator([rec(c, 0) for c in range(5, 31)] * 2, "A", ["cols"])
        self.assertLessEqual(est.predict({"cols": 10000}), 2 * 20 + 2)
        self.assertGreater(est.predict({"cols": -10000}), 0)

    def test_running_correction(self):
        run = eta.RunEta([10.0] * 10)
        self.assertEqual(run.remaining(0), 100.0)
        for i in range(5):           # this PC runs twice as slow as the history says
            run.done(i, 20.0)
        self.assertAlmostEqual(run.remaining(5), 50 * (100 + 30) / (50 + 30))
        run.done(5, None)            # skipped model: not a timing sample
        self.assertAlmostEqual(run.ratio(), (100 + 30) / (50 + 30))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_once(self, *values):
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values"] + list(values)))
        seen = []
        generate.run(cfg, opts, client=FakeBridge(self.cfg), project_dir=projects.create_project(cfg),
                     estimate=seen.append)
        return seen

    def test_second_run_is_estimated_from_the_first(self):
        self.assertEqual(self.run_once("1,2,3", "4,5,6"), [])          # nothing to go by yet
        seen = self.run_once("1,2,3", "4,5,6", "7,8,9")
        self.assertEqual(len(seen), 4)                                 # before the first model + after each
        self.assertGreaterEqual(seen[0]["remaining"], seen[1]["remaining"])   # the fake bridge takes ~0 s
        self.assertEqual(seen[-1]["remaining"], 0)
        self.assertIn("過去 2 モデル", seen[0]["basis"])
        hist = eta.load_history(projects.output_root(self.cfg), "fake.gh")
        self.assertEqual(len(hist), 5)
        self.assertEqual(eta.load_history(projects.output_root(self.cfg), "other.gh"), [])
        with open(os.path.join(projects.output_root(self.cfg), os.listdir(projects.output_root(self.cfg))[0],
                               "images", "M000001", "params.json"), encoding="utf-8") as f:
            self.assertIn("gh_fingerprint", json.load(f))


if __name__ == "__main__":
    unittest.main()
