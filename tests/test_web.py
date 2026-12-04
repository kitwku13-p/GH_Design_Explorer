import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.bridge_client import BridgeError  # noqa: E402
from common import projects  # noqa: E402
from common.config import VERSION, load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer.app import create_app, remap_sliders  # noqa: E402



class RemapSlidersTests(unittest.TestCase):
    def test_only_unambiguous_names_move(self):
        snap = [{"guid": "a", "nickname": "幅", "targets": ["Box.X"]}, {"guid": "b", "nickname": "高さ", "targets": ["Box.Z"]},
                {"guid": "c", "nickname": "Number Slider", "targets": []}, {"guid": "k", "nickname": "keep", "targets": []}]
        cur = [{"guid": "a2", "nickname": "幅", "targets": ["Box.X"]},
               {"guid": "b2", "nickname": "高さ", "targets": ["Box.Z"]}, {"guid": "b3", "nickname": "高さ", "targets": ["Wall.H"]},
               {"guid": "c2", "nickname": "Number Slider", "targets": []}, {"guid": "k", "nickname": "keep", "targets": []}]
        vals, moved = remap_sliders({"a": 1, "b": 2, "c": 3, "k": 4, "gone": 5}, snap, cur)
        self.assertEqual(vals, {"a2": 1, "b2": 2, "c": 3, "k": 4, "gone": 5})  # 高さ: two by name, one by targets
        self.assertEqual([m["name"] for m in moved], ["幅", "高さ"])
        # still ambiguous after targets: left as missing
        cur2 = [{"guid": "x", "nickname": "幅", "targets": ["Box.X"]}, {"guid": "y", "nickname": "幅", "targets": ["Box.X"]}]
        self.assertEqual(remap_sliders({"a": 1}, snap, cur2), ({"a": 1}, []))
        # a slider that is set by its own GUID is never also taken by name
        self.assertEqual(remap_sliders({"a": 1, "a2": 9}, snap, cur[:1]), ({"a": 1, "a2": 9}, []))


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)  # fixed test settings, independent of the user's config.json
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.fake = FakeBridge(self.cfg)
        self.proj = self._generate("--values", "11,22,33", "44,55,66")
        self.pid = os.path.basename(self.proj)
        self.base = "/p/%s/" % self.pid
        self.client = create_app(self.cfg, client=self.fake).test_client()

    def _generate(self, *argv):
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(list(argv)))
        proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=self.fake, project_dir=proj)
        return proj

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_project_list(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn(self.pid, html)
        self.assertIn("2 モデル", html)
        self.assertIn("v" + VERSION, html)  # the VERSION file, also used by the installer
        self.assertRegex(VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(self.client.get(self.base + "thumb").status_code, 200)
        self.assertIn('id="pdetail"', html)  # a click shows the summary pane
        self.assertIn('data-view="rows"', html)  # grid / list view

    def test_project_summary(self):
        d = self.client.get("/api/p/%s/summary" % self.pid).get_json()
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["count"], 2)
        self.assertEqual([p["name"] for p in d["params"]], [s["name"] for s in self.cfg["seed_params"]])
        self.assertEqual((d["comments"], d["ratings"], d["published"]), (0, 0, False))
        self.assertEqual(d["links"]["sheet"], self.base)
        self.assertEqual(self.client.get("/api/p/nope/summary").status_code, 404)

    def test_project_pages_share_one_header(self):
        def controls(path):
            html = self.client.get(self.base + path).get_data(as_text=True)
            head = html[html.index("<header"):html.index("</header>")]
            return head[head.index('<div class="controls">'):head.index("</span>", head.index('id="bridge"'))]
        sheet = controls("")
        self.assertIn('id="sheetShare"', sheet)
        self.assertIn('id="bridge"', sheet)
        on = lambda h: h.replace(' class="on" aria-current="page"', "")  # only the current page differs
        self.assertEqual(on(controls("map")), on(sheet))
        self.assertEqual(on(controls("comments")), on(sheet))
        for path in ("map", "comments"):  # the contact sheet's detail pane, filled by dpane.js
            html = self.client.get(self.base + path).get_data(as_text=True)
            self.assertIn('id="dpane"', html)
            self.assertIn("dpane.js", html)
            self.assertIn('class="d3d"', html)

    def test_metric_numbers_read_as_japanese_units(self):
        from web_explorer.app import fmt_num
        self.assertEqual([fmt_num(v) for v in (2.789e9, -5e6, 123456.7, 0.25, 3.2e13)],
                         ["27.89億", "-500万", "123457", "0.25", "32兆"])

    def test_contact_sheet_rows_and_columns(self):
        html = self.client.get(self.base).get_data(as_text=True)
        self.assertIn("M000001", html)
        self.assertIn("M000002", html)
        # newest first
        self.assertLess(html.index('id="M000002"'), html.index('id="M000001"'))
        # 4 view cells per model card, plus one "Rhino に適用" button
        self.assertEqual(html.count('class="cell" data-key="v:'), 8)
        self.assertEqual(html.count('class="btn sm primary apply-btn" data-model="M000001"'), 1)
        self.assertIn('id="dpane"', html)  # the selected model, large
        for page in (self.base, self.base + "map", self.base + "3d/M000001"):  # panes resizable by dragging
            self.assertIn("splitter.js", self.client.get(page).get_data(as_text=True), page)
        self.assertEqual(html.count('id="dtabs"'), 1)  # which view the pane shows
        # sort / filter run in the browser over every model: one page, raw values on each card
        self.assertIn('id="sortSel"', html)
        self.assertIn('id="fltKey"', html)
        self.assertEqual(html.count(" data-values='"), 2)
        self.assertNotIn('class="pager"', html)
        for label in ("ISO", "TOP", "FRONT", "RIGHT"):
            self.assertIn(label, html)

    def test_image_served(self):
        r = self.client.get(self.base + "images/M000001/iso.png")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/png")
        self.assertEqual(self.client.get(self.base + "images/M000001/params.json").status_code, 404)
        self.assertEqual(self.client.get(self.base + "images/..%2Fx/iso.png").status_code, 404)
        r = self.client.get("/p/..%2F/", follow_redirects=True)  # normalised by Flask, never a sheet
        self.assertNotIn('class="sheet"', r.get_data(as_text=True))
        self.assertEqual(self.client.get("/p/nope/").status_code, 404)

    def test_restore_sends_snapshot_and_view(self):
        r = self.client.post("/api/p/%s/restore" % self.pid, json={"model_id": "M000001", "view": "front"})
        d = r.get_json()
        self.assertTrue(d["ok"], d)
        self.assertEqual(self.fake.view, "front")
        sent = self.fake.calls[-1][1]
        for p, v in zip(self.cfg["seed_params"], (11, 22, 33)):
            self.assertEqual(sent[p["guid"]], v)
        self.assertIn("other", sent)
        self.assertEqual(self.fake.view_def["direction"], [0, 1, 0])  # stored definition is sent

    def test_restore_rematches_rebuilt_slider_by_name(self):
        rec_path = os.path.join(self.proj, "images", "M000001", "params.json")
        with open(rec_path, encoding="utf-8") as f:
            rec = json.load(f)
        for s in rec["sliders"]:
            if s["guid"] == "other":
                s["nickname"] = "屋根_厚"
        with open(rec_path, "w", encoding="utf-8") as f:
            json.dump(rec, f)
        # the definition was rebuilt: "屋根_厚" now has a new GUID
        s = self.fake.sliders.pop("other")
        self.fake.sliders["new-guid"] = dict(s, guid="new-guid", nickname="屋根_厚")
        d = self.client.post("/api/p/%s/restore" % self.pid, json={"model_id": "M000001", "view": "front"}).get_json()
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["rematched"], [{"from": "other", "to": "new-guid", "name": "屋根_厚"}])
        self.assertEqual(d["missing"], [])
        self.assertEqual(self.fake.calls[-1][1]["new-guid"], 1200.0)

    def test_variable_view_columns(self):
        pid = os.path.basename(self._generate("--values", "1,1,1", "--views", "top,front", "--format", "jpg"))
        html = self.client.get("/p/%s/" % pid).get_data(as_text=True)
        self.assertIn('data-model="M000001" data-view="top"', html)
        self.assertNotIn('data-view="iso"', html)  # not captured in this project
        r = self.client.get("/p/%s/images/M000001/top.jpg" % pid)
        self.assertEqual(r.status_code, 200)
        # a trial / re-captured view replaces the image under the same URL: the browser must ask again
        self.assertIn("max-age=0", r.headers.get("Cache-Control", ""))

    def test_legacy_models_folder(self):
        legacy = os.path.join(self.cfg["data_dir"], "models")
        shutil.copytree(os.path.join(self.proj, "images"), legacy)
        self.assertIn("/p/_/", self.client.get("/").get_data(as_text=True))
        self.assertEqual(self.client.get("/p/_/").status_code, 200)
        self.assertEqual(self.client.get("/p/_/images/M000001/iso.png").status_code, 200)

    def test_restore_errors(self):
        url = "/api/p/%s/restore" % self.pid
        self.assertEqual(self.client.post(url, json={"model_id": "M999", "view": "iso"}).status_code, 404)
        self.assertEqual(self.client.post(url, json={"model_id": "M000001", "view": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/api/p/nope/restore", json={"model_id": "M000001", "view": "iso"}).status_code, 404)

        def boom(values, view, view_def=None):
            raise BridgeError("Bridge に接続できません")
        self.fake.restore = boom
        r = self.client.post(url, json={"model_id": "M000001", "view": "iso"})
        self.assertEqual(r.status_code, 502)
        self.assertFalse(r.get_json()["ok"])


if __name__ == "__main__":
    unittest.main()
