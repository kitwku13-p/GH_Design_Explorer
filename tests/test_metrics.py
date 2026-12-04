"""Evaluation metrics: recorded during generation, computed later for old projects, shown on the map."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import notifications, projects  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer.app import create_app  # noqa: E402

SPECS = [{"name": "面積", "guid": "m-1", "output": "Area", "index": 0, "agg": "sum", "scale": 1, "k": 2},
         {"name": "柱本数", "guid": "m-2", "output": "Length", "index": 0, "agg": "first", "scale": 0.5, "k": 1}]


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class MetricTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.fake = FakeBridge(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def generate(self, *values, metrics=None):
        self.cfg["metrics"] = metrics or []
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values"] + list(values)))
        proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=self.fake, project_dir=proj)
        return proj

    def rec(self, proj, mid):
        return read_json(os.path.join(proj, "images", mid, "params.json"))

    def test_metrics_recorded_while_generating(self):
        proj = self.generate("1,2,3", "4,5,6", metrics=SPECS)
        # fake metric = (sum of sliders incl. the 1200 'other' slider) * k * scale
        self.assertEqual(self.rec(proj, "M000001")["metrics"], {"面積": (6 + 1200) * 2, "柱本数": (6 + 1200) * 0.5})
        self.assertEqual(self.rec(proj, "M000002")["metrics"]["面積"], (15 + 1200) * 2)
        self.assertEqual([m["name"] for m in projects.read_project_json(proj)["metrics"]], ["面積", "柱本数"])

    def test_compute_metrics_for_existing_project(self):
        proj = self.generate("1,2,3", "4,5,6")  # generated before metrics were configured
        self.assertEqual(self.rec(proj, "M000001").get("metrics"), {})
        for s in self.fake.sliders.values():
            s["value"] = 77.0  # the user moved sliders afterwards
        self.cfg["metrics"] = SPECS
        ok, fail, stopped = generate.compute_metrics(self.cfg, proj, self.fake)
        self.assertEqual((ok, fail, stopped), (2, 0, False))
        self.assertEqual(self.rec(proj, "M000002")["metrics"]["面積"], (15 + 1200) * 2)  # each model's own values
        self.assertEqual({s["value"] for s in self.fake.sliders.values()}, {77.0})      # sliders put back
        self.assertEqual(len(projects.read_project_json(proj)["metrics"]), 2)

    def test_compute_metrics_requires_specs_and_can_stop(self):
        proj = self.generate("1,2,3", "4,5,6")
        self.cfg["metrics"] = []
        with self.assertRaises(ValueError):
            generate.compute_metrics(self.cfg, proj, self.fake)
        self.cfg["metrics"] = SPECS
        ok, fail, stopped = generate.compute_metrics(self.cfg, proj, self.fake, should_stop=lambda: True)
        self.assertEqual((ok, stopped), (0, True))

    def test_compute_only_chosen_metrics(self):
        proj = self.generate("1,2,3", metrics=SPECS[:1])  # 面積 at generation, 柱本数 added to the panel later
        self.cfg["metrics"] = SPECS
        self.assertEqual(generate.missing_metrics(proj, ["面積", "柱本数"]), ["柱本数"])
        path = os.path.join(proj, "images", "M000001", "params.json")
        rec = self.rec(proj, "M000001")
        rec["metrics"]["面積"] = -1  # a marker: computing 面積 again would overwrite it
        generate.write_json_atomic(path, rec)
        generate.compute_metrics(self.cfg, proj, self.fake, metrics=["柱本数"])
        m = self.rec(proj, "M000001")["metrics"]
        self.assertEqual(m["面積"], -1)  # not computed again
        self.assertIn("柱本数", m)
        self.assertEqual([x["name"] for x in projects.read_project_json(proj)["metrics"]], ["面積", "柱本数"])
        self.assertEqual(generate.missing_metrics(proj, ["面積", "柱本数"]), [])
        self.assertEqual(generate.missing_metrics(proj, ["幅", "面積"]), ["幅"])
        with self.assertRaises(ValueError):  # a name the panel does not have
            generate.compute_metrics(self.cfg, proj, self.fake, metrics=["幅"])

    def test_backfill_solves_only_what_it_needs(self):
        proj = self.generate("1,2,3")
        self.cfg["metrics"] = SPECS
        self.fake.calls.clear()
        generate.compute_metrics(self.cfg, proj, self.fake, metrics=["柱本数"])
        names = [c[0] for c in self.fake.calls]
        self.assertEqual(self.fake.calls[names.index("scope")], ("scope", ["m-2"], False))  # only 柱本数's part
        self.assertEqual(self.fake.calls[len(names) - 2], ("scope", None, False))  # unlocked again ...
        self.assertEqual(names[-1], "apply")                                       # ... before the full solve
        self.fake.calls.clear()
        generate.compute_metrics(self.cfg, proj, self.fake, metrics=False, views=["top"])
        self.assertIn(("scope", [], True), self.fake.calls)  # a view without its own list: what is previewed

    def test_value_lists_saved_as_csv(self):
        heights = {"name": "高さ", "guid": "m-3", "output": "Z", "index": 0, "agg": "values", "scale": 1, "k": 1}
        proj = self.generate("1,2,3", metrics=SPECS[:1] + [heights])
        rec = self.rec(proj, "M000001")
        self.assertNotIn("高さ", rec["metrics"])  # the pages only show numbers
        self.assertEqual(rec["value_files"], {"高さ": "高さ.csv"})
        with open(os.path.join(proj, "images", "M000001", "高さ.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "value\n1206.0\n2412.0\nnan\n")
        self.assertEqual(generate.missing_metrics(proj, ["面積", "高さ"]), [])
        self.assertEqual(generate.project_status(proj, ["高さ"], [])["metrics"], {"高さ": 0})
        pts = dict(heights, name="点", guid="m-4", points=True)
        proj3 = self.generate("7,8,9", metrics=[pts])
        with open(os.path.join(proj3, "images", "M000001", "点.csv"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "x,y,z\n0.0,0.0,1224.0\n500.0,0.0,2448.0\n")
        # backfill into a project generated without it
        proj2 = self.generate("4,5,6", metrics=SPECS[:1])
        self.cfg["metrics"] = SPECS[:1] + [heights]
        self.assertEqual(generate.missing_metrics(proj2, ["面積", "高さ"]), ["高さ"])
        generate.compute_metrics(self.cfg, proj2, self.fake, metrics=["高さ"])
        self.assertEqual(self.rec(proj2, "M000001")["value_files"], {"高さ": "高さ.csv"})
        self.assertTrue(os.path.isfile(os.path.join(proj2, "images", "M000001", "高さ.csv")))
        # not a metric column on the map
        client = create_app(self.cfg, client=self.fake).test_client()
        d = client.get("/api/p/%s/points" % os.path.basename(proj2)).get_json()
        self.assertEqual([m["name"] for m in d["metrics"]], ["面積"])
        self.assertEqual(d["configured"], ["面積"])

    def test_values_only_generation(self):
        heights = {"name": "高さ", "guid": "m-3", "output": "Z", "index": 0, "agg": "values", "scale": 1, "k": 1}
        self.cfg["metrics"] = SPECS[:1] + [heights]
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3"]))
        opts["values_only"] = True
        proj = projects.create_project(cfg)
        self.assertEqual(generate.run(cfg, opts, client=self.fake, project_dir=proj), (1, 0))
        self.assertFalse([c for c in self.fake.calls if c[0] in ("capture", "export_mesh")])
        scopes = [c for c in self.fake.calls if c[0] == "scope"]
        self.assertEqual(scopes, [("scope", ["m-1", "m-3"], False), ("scope", None, False)])  # locked, then back
        rec = self.rec(proj, "M000001")
        self.assertEqual((rec["images"], rec["value_files"]), ({}, {"高さ": "高さ.csv"}))
        self.assertEqual(rec["metrics"], {"面積": (6 + 1200) * 2})
        self.assertTrue(projects.read_project_json(proj)["values_only"])
        # nothing to look at: not on the web project list (a normal project stays)
        normal = self.generate("4,5,6", metrics=SPECS[:1])
        listed = create_app(self.cfg, client=self.fake).test_client().get("/api/projects").get_json()
        self.assertEqual([p["folder"] for p in listed], [normal])
        cfg["metrics"] = []
        with self.assertRaises(ValueError):  # values only, but no values to record
            generate.run(cfg, opts, client=self.fake, project_dir=projects.create_project(cfg))

    def test_points_api_and_pages(self):
        proj = self.generate("1,2,3", "4,5,6", metrics=SPECS)
        pid = os.path.basename(proj)
        self.cfg["metrics"] = SPECS
        client = create_app(self.cfg, client=self.fake).test_client()
        d = client.get("/api/p/%s/points" % pid).get_json()
        self.assertEqual([m["name"] for m in d["metrics"]], ["面積", "柱本数"])
        self.assertEqual(len(d["points"]), 2)
        self.assertIn("iso", d["points"][0]["images"])
        self.assertEqual(client.get(d["points"][0]["images"]["iso"]).status_code, 200)
        self.assertEqual([v["key"] for v in d["views"]], ["iso", "top", "front", "right"])
        self.assertEqual(client.get("/p/%s/map" % pid).status_code, 200)
        self.assertEqual(client.get("/p/nope/map").status_code, 404)
        sheet = client.get("/p/%s/" % pid).get_data(as_text=True)
        self.assertIn("面積", sheet)  # metric values on the contact sheet
        self.assertIn("/p/%s/map" % pid, client.get("/").get_data(as_text=True))  # link on the project card

    def test_compute_endpoint_calls_bridge(self):
        proj = self.generate("1,2,3")
        pid = os.path.basename(proj)
        client = create_app(self.cfg, client=self.fake).test_client()
        r = client.post("/api/p/%s/compute_metrics" % pid, json={})
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(self.fake.calls[-1], ("compute_metrics", proj, True, False))
        self.assertEqual(client.post("/api/p/%s/compute_metrics" % pid, data="x").status_code, 403)
        client.post("/api/p/%s/compute_metrics" % pid, json={"metrics": ["面積"]})
        self.assertEqual(self.fake.calls[-1], ("compute_metrics", proj, ["面積"], False))
        self.assertEqual(client.post("/api/p/%s/compute_metrics" % pid, json={"metrics": "面積"}).status_code, 400)

    def test_metrics_notification_text(self):
        title, msg = notifications.summary({"kind": "metrics", "status": "done", "project_name": "A",
                                            "ok": 5, "failed": 0, "planned": 5, "elapsed": 30})
        self.assertIn("評価指標の計算完了", title)


if __name__ == "__main__":
    unittest.main()
