"""Read-only export (web_explorer/export_static.py): a folder that opens from file:// without a server."""
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import export_static  # noqa: E402
from web_explorer.app import create_app  # noqa: E402


def read(path, mode="r"):
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        return f.read()


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "屋根A"
        self.cfg["metrics"] = [{"name": "面積", "guid": "m-1", "output": "Area", "agg": "sum", "k": 1}]
        self.fake = FakeBridge(self.cfg)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3", "4,5,6"]))
        self.proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=self.fake, project_dir=self.proj)
        # the Recycle Bin is not touched in tests
        self.recycled = []
        patcher = mock.patch.object(projects, "move_to_recycle_bin",
                                    side_effect=lambda p: (self.recycled.append(p), shutil.rmtree(p)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_folder_contents(self):
        st = export_static.export_project(self.cfg, self.proj)
        out = st["folder"]
        self.assertEqual(os.path.basename(out), "閲覧用_屋根A")
        self.assertEqual(os.path.dirname(out), self.proj)
        self.assertEqual((st["models"], st["meshes"]), (2, 2))
        for f in ("index.html", "map.html", "viewer.html", "はじめにお読みください.txt", "assets/style.css",
                  "assets/sheet.js", "assets/stats.js", "assets/map.js", "assets/ghde_runtime.js", "assets/three.LICENSE.txt",
                  "data/points.js", "data/context.js", "data/M000001.js", "data/M000002.js",
                  "img/M000001/iso.png", "img/M000002/right.png"):
            self.assertTrue(os.path.isfile(os.path.join(out, f)), f)
        self.assertFalse(os.path.exists(out + ".building"))
        # not mistaken for a project by the project list
        self.assertEqual([p["id"] for p in projects.list_projects(self.cfg["data_dir"])], [os.path.basename(self.proj)])

    def test_embedded_mesh_is_byte_identical(self):
        out = export_static.export_project(self.cfg, self.proj)["folder"]
        js = read(os.path.join(out, "data", "M000002.js"))
        b64 = re.search(r'\["M000002"\] = "([A-Za-z0-9+/=]+)";', js).group(1)
        self.assertEqual(base64.b64decode(b64), read(os.path.join(self.proj, "images", "M000002", "model.glb"), "rb"))

    def test_points_payload(self):
        out = export_static.export_project(self.cfg, self.proj)["folder"]
        js = read(os.path.join(out, "data", "points.js"))
        data = json.loads(js[len("window.GHDE_POINTS = "):].rstrip().rstrip(";"))
        self.assertEqual([p["id"] for p in data["points"]], ["M000002", "M000001"])  # newest first
        p = data["points"][0]
        self.assertEqual(p["images"]["iso"], "img/M000002/iso.png")
        self.assertEqual((p["mesh"], p["viewer"]), ("M000002", "viewer.html?m=M000002"))
        self.assertIn("面積", p["metrics"])
        self.assertEqual(data["metrics"][0]["name"], "面積")
        self.assertEqual(data["configured"], [])

    def test_pages_have_no_server_dependencies(self):
        out = export_static.export_project(self.cfg, self.proj)["folder"]
        for page in ("index.html", "map.html", "viewer.html"):
            html = read(os.path.join(out, page))
            for bad in ("/api/", "/static/", "url_for", 'type="importmap"', "Rhino に適用", "apply-btn"):
                self.assertNotIn(bad, html, (page, bad))
            self.assertIn('src="assets/ghde_runtime.js?v=', html)
            # scripts / styles / data carry their own content hash, so no cache can pair a page with a stale file
            for rel, v in re.findall(r'(?:src|href)="((?:assets|data)/[^"?]+\.(?:js|css))\?v=([0-9a-f]{10})"', html):
                with open(os.path.join(out, rel), "rb") as f:
                    self.assertEqual(v, hashlib.sha1(f.read()).hexdigest()[:10], (page, rel))
            self.assertNotRegex(html, r'(?:src|href)="(?:assets|data)/[^"?]+\.(?:js|css)"')  # none left unversioned
            for src in re.findall(r'(?:src|href)="([^"#?]+)', html):  # every local reference exists
                if not src.startswith(("http", "data:")):
                    self.assertTrue(os.path.exists(os.path.join(out, src)), (page, src))
        sheet = read(os.path.join(out, "index.html"))
        self.assertEqual(sheet.count(' data-mesh="'), 2)  # one 3D model per card, shown in the detail pane
        self.assertIn('data-mesh="M000001"', sheet)
        self.assertIn('id="sync3d"', sheet)  # linked 3D cameras work offline too
        self.assertIn('href="viewer.html?m=M000001"', sheet)
        runtime = read(os.path.join(out, "assets", "ghde_runtime.js"))
        for name in ("three", "ghde/orbit", "ghde/lib3d", "ghde/static", "ghde/sheet3d", "ghde/viewer"):
            self.assertIn('"%s":' % name, runtime)
        self.assertNotIn('from "./lib3d.js"', runtime)  # modules resolve each other through the import map

    def test_reexport_replaces_previous(self):
        first = export_static.export_project(self.cfg, self.proj)["folder"]
        marker = os.path.join(first, "old.txt")
        open(marker, "w").close()
        second = export_static.export_project(self.cfg, self.proj)["folder"]
        self.assertEqual(first, second)
        self.assertFalse(os.path.exists(marker))
        self.assertEqual(self.recycled, [first])  # the old copy went to the (mocked) Recycle Bin

    def test_failed_export_leaves_nothing(self):
        with mock.patch.object(export_static, "_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                export_static.export_project(self.cfg, self.proj)
        self.assertEqual([d for d in os.listdir(self.proj) if d.startswith("閲覧用")], [])

    def test_web_export_endpoint(self):
        opened = []
        client = create_app(self.cfg, client=self.fake, opener=opened.append).test_client()
        pid = os.path.basename(self.proj)
        html = client.get("/p/%s/" % pid).get_data(as_text=True)
        self.assertIn('id="sheetExport"', html)
        r = client.post("/api/p/%s/export" % pid, json={}).get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(opened, [r["folder"]])
        self.assertTrue(os.path.isfile(os.path.join(r["folder"], "index.html")))
        self.assertEqual(client.post("/api/p/%s/export" % pid, data="x").status_code, 403)
        self.fake.generating = self.proj
        self.assertEqual(client.post("/api/p/%s/export" % pid, json={}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
