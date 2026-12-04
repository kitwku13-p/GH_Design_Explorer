"""3D meshes: .glb writer, saving meshes while generating, backfill, and the browser viewer routes."""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from array import array

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import glb, projects  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import CUBE_IDX, CUBE_POS, FIXTURE, FakeBridge  # noqa: E402
from web_explorer.app import create_app  # noqa: E402


def accessor(doc, binary, i):
    a, v = doc["accessors"][i], doc["bufferViews"][doc["accessors"][i]["bufferView"]]
    n = a["count"] * {"SCALAR": 1, "VEC3": 3}[a["type"]]
    return array("f" if a["componentType"] == glb.FLOAT else "I",
                 binary[v.get("byteOffset", 0):v.get("byteOffset", 0) + 4 * n])


class GlbTests(unittest.TestCase):
    def test_roundtrip_y_up_and_origin(self):
        data = glb.build_glb(meshes=[{"name": "m", "positions": [10, 20, 30, 11, 20, 30, 10, 21, 30],
                                      "indices": [0, 1, 2], "normals": [0, 0, 1] * 3}],
                             lines=[{"name": "l", "positions": [10, 20, 30, 12, 20, 30], "indices": [0, 1]}],
                             origin=(10, 20, 30))
        self.assertEqual(len(data) % 4, 0)
        self.assertEqual(struct.unpack_from("<I", data, 0)[0], glb.GLB_MAGIC)
        doc, binary = glb.read_glb(data)
        self.assertEqual(doc["asset"]["version"], "2.0")
        self.assertEqual(doc["asset"]["extras"]["origin"], [10, 20, 30])
        prim = doc["meshes"][0]["primitives"][0]
        pos = list(accessor(doc, binary, prim["attributes"]["POSITION"]))
        self.assertEqual(pos, [0, 0, 0, 1, 0, 0, 0, 0, -1])          # (x, y, z) -> (x, z, -y), relative
        self.assertEqual(list(accessor(doc, binary, prim["attributes"]["NORMAL"]))[:3], [0, 1, 0])  # Z-up -> Y-up
        self.assertEqual(list(accessor(doc, binary, prim["indices"])), [0, 1, 2])
        self.assertEqual(doc["accessors"][prim["attributes"]["POSITION"]]["min"], [0, 0, -1])
        self.assertEqual(doc["meshes"][1]["primitives"][0]["mode"], glb.MODE_LINES)
        for v in doc["bufferViews"]:
            self.assertEqual(v["byteOffset"] % 4, 0)

    def test_empty_parts_skipped(self):
        doc, _ = glb.read_glb(glb.build_glb(meshes=[{"positions": [], "indices": []}]))
        self.assertEqual(doc["meshes"], [])

    def test_read_rejects_other_files(self):
        with self.assertRaises(ValueError):
            glb.read_glb(b"\x89PNG" + b"\x00" * 20)


class MeshProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.fake = FakeBridge(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def generate(self, *values, mesh=True):
        self.cfg["capture"]["mesh"] = mesh
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values"] + list(values)))
        proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=self.fake, project_dir=proj)
        return proj

    def rec(self, proj, mid):
        with open(os.path.join(proj, "images", mid, "params.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_meshes_saved_while_generating(self):
        proj = self.generate("1,2,3", "4,5,6")
        info = projects.read_project_json(proj)
        self.assertEqual(info["origin"], [63000.0, -54000.0, 0.0])  # rounded centre (-54500 -> -54000), min Z
        self.assertTrue(os.path.isfile(os.path.join(proj, "context.glb")))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "export_context"]), 1)  # once per project
        for mid in ("M000001", "M000002"):
            r = self.rec(proj, mid)
            self.assertEqual(r["mesh"], "model.glb")
            self.assertNotIn("mesh", r["images"])  # the mesh is not a view
            self.assertEqual(r["mesh_stats"]["faces"], 12)
            doc, _ = glb.read_glb(open(os.path.join(proj, "images", mid, "model.glb"), "rb").read())
            self.assertEqual(doc["asset"]["extras"]["origin"], info["origin"])  # shared origin

    def test_chosen_gh_sources_become_named_parts(self):
        self.cfg["capture"]["mesh_sources"] = [
            {"guid": "g-roof", "io": "out", "param": "Surface", "label": "屋根"},
            {"guid": "g-col", "io": "out", "param": "Breps", "label": "柱"}]
        proj = self.generate("1,2,3")
        call = [c for c in self.fake.calls if c[0] == "export_mesh"][-1]
        self.assertEqual([s["label"] for s in call[4]], ["屋根", "柱"])  # sources reach the bridge
        with open(os.path.join(proj, "images", "M000001", "model.glb"), "rb") as f:
            doc, _ = glb.read_glb(f.read())
        self.assertEqual([m["name"] for m in doc["meshes"]], ["屋根", "柱"])
        self.assertEqual(self.rec(proj, "M000001")["mesh_stats"]["parts"], ["屋根", "柱"])

    def test_no_sources_means_whole_preview(self):
        self.cfg["capture"]["mesh_sources"] = []
        self.generate("1,2,3")
        self.assertIsNone([c for c in self.fake.calls if c[0] == "export_mesh"][-1][4])

    def test_sheet_has_3d_column(self):
        proj = self.generate("1,2,3", "4,5,6")
        pid = os.path.basename(proj)
        html = create_app(self.cfg, client=self.fake).test_client().get("/p/%s/" % pid).get_data(as_text=True)
        self.assertEqual(html.count(' data-mesh="'), 2)
        self.assertIn("sheet3d.js", html)
        self.assertIn('"ghde/orbit"', html)  # importmap for the shared 3D module
        self.assertIn("context.glb", html)
        proj2 = self.generate("7,8,9", mesh=False)  # 3D off in Rhino -> no 3D column
        html2 = create_app(self.cfg, client=self.fake).test_client().get(
            "/p/%s/" % os.path.basename(proj2)).get_data(as_text=True)
        self.assertNotIn("data-mesh", html2)
        self.assertNotIn('class="d3d"', html2)
        self.assertNotIn("sheet3d.js", html2)

    def test_mesh_can_be_turned_off(self):
        proj = self.generate("1,2,3", mesh=False)
        self.assertIsNone(self.rec(proj, "M000001")["mesh"])
        self.assertFalse(os.path.exists(os.path.join(proj, "context.glb")))

    def test_add_to_existing_views_missing_meshes_and_context(self):
        self.cfg["view_order"] = ["iso"]
        proj = self.generate("1,2,3", "4,5,6", mesh=False)
        self.assertFalse(os.path.exists(os.path.join(proj, "context.glb")))  # no 3D yet: no site either
        self.fake.export_mesh(os.path.join(proj, "images", "M000001", "model.glb"))  # M000001 has its 3D already
        st = generate.project_status(proj, [], ["iso", "top"])
        self.assertEqual((st["models"], st["views"], st["meshes"], st["failed"]), (2, {"iso": 0, "top": 2}, 1, 0))
        self.fake.calls.clear()
        ok, fail, _ = generate.compute_metrics(self.cfg, proj, self.fake, metrics=False, views=["top"],
                                               meshes="missing", context=True)
        self.assertEqual((ok, fail), (2, 0))
        rec = self.rec(proj, "M000002")
        self.assertEqual((rec["images"]["top"], rec["view_order"], rec["mesh"]), ("top.png", ["iso", "top"], "model.glb"))
        self.assertEqual([c[1] for c in self.fake.calls if c[0] == "export_mesh"],
                         [os.path.join(proj, "images", "M000002", "model.glb")])  # only the model without one
        self.assertTrue(os.path.isfile(os.path.join(proj, "context.glb")))
        self.assertIn("top", projects.read_project_json(proj)["views"])
        self.assertEqual(generate.project_status(proj, [], ["top"])["views"], {"top": 0})

    def test_backfill_meshes(self):
        proj = self.generate("1,2,3", "4,5,6", mesh=False)
        ok, fail, stopped = generate.compute_metrics(self.cfg, proj, self.fake, metrics=False, meshes=True)
        self.assertEqual((ok, fail), (2, 0))
        self.assertEqual(self.rec(proj, "M000002")["mesh"], "model.glb")
        self.assertTrue(os.path.isfile(os.path.join(proj, "images", "M000002", "model.glb")))
        self.assertTrue(os.path.isfile(os.path.join(proj, "context.glb")))
        self.assertIn("origin", projects.read_project_json(proj))

    def test_viewer_routes(self):
        proj = self.generate("1,2,3", "4,5,6")
        pid = os.path.basename(proj)
        client = create_app(self.cfg, client=self.fake).test_client()
        pts = client.get("/api/p/%s/points" % pid).get_json()["points"]
        self.assertTrue(pts[0]["mesh"].endswith("/model.glb"))
        self.assertIn("iso", pts[0]["views"])
        r = client.get(pts[0]["mesh"])
        self.assertEqual((r.status_code, r.mimetype), (200, "model/gltf-binary"))
        glb.read_glb(r.get_data())
        self.assertEqual(client.get("/p/%s/context.glb" % pid).status_code, 200)
        page = client.get(pts[0]["viewer"])
        self.assertEqual(page.status_code, 200)
        self.assertIn("importmap", page.get_data(as_text=True))
        self.assertEqual(client.get("/p/%s/3d/M999999" % pid).status_code, 404)
        self.assertEqual(client.get("/p/%s/images/M000001/params.json" % pid).status_code, 404)
        self.assertIn("/3d/M000001", client.get("/p/%s/" % pid).get_data(as_text=True))  # 3D link on the sheet
        self.assertEqual(client.get("/static/vendor/three.module.min.js").status_code, 200)

    def test_build_meshes_endpoint(self):
        proj = self.generate("1,2,3", mesh=False)
        client = create_app(self.cfg, client=self.fake).test_client()
        self.assertTrue(client.post("/api/p/%s/build_meshes" % os.path.basename(proj), json={}).get_json()["ok"])
        self.assertEqual(self.fake.calls[-1], ("compute_metrics", proj, False, True))


if __name__ == "__main__":
    unittest.main()
