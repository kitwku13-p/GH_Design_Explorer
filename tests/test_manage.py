"""Project management from the web UI: memo / rename / open folder / delete (Recycle Bin)."""
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer.app import create_app  # noqa: E402


class ManageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "roof"
        self.fake = FakeBridge(self.cfg)
        self.trash = os.path.join(self.tmp, "trash")
        os.makedirs(self.trash)
        self.recycled, self.opened = [], []

        def recycle(path):  # stand-in for the Recycle Bin
            self.recycled.append(path)
            shutil.move(path, os.path.join(self.trash, os.path.basename(path)))

        self.app = create_app(self.cfg, client=self.fake, recycle=recycle, opener=self.opened.append)
        self.client = self.app.test_client()
        self.p1 = self._generate()
        self.p2 = self._generate()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _generate(self):
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3"]))
        proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=self.fake, project_dir=proj)
        return os.path.basename(proj)

    def post(self, url, body=None, **kw):
        return self.client.post(url, json=body or {}, **kw)

    def ids(self):
        return [p["id"] for p in projects.list_projects(self.cfg["data_dir"])]

    # ------------------------------------------------------------------ memo / rename
    def test_memo(self):
        r = self.post("/api/p/%s/memo" % self.p1, {"memo": "  案A: 柱少なめ  "})
        self.assertEqual(r.get_json()["memo"], "案A: 柱少なめ")
        listed = {p["id"]: p for p in projects.list_projects(self.cfg["data_dir"])}
        self.assertEqual(listed[self.p1]["memo"], "案A: 柱少なめ")
        self.assertIn("案A: 柱少なめ", self.client.get("/").get_data(as_text=True))

    def test_rename_with_folder(self):
        stamp = self.p1.split("_", 1)[1]
        r = self.post("/api/p/%s/rename" % self.p1, {"name": "屋根B", "rename_folder": True}).get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["id"], "屋根B_" + stamp)
        new_dir = os.path.join(self.cfg["data_dir"], r["id"])
        self.assertTrue(os.path.isdir(new_dir))
        self.assertFalse(os.path.exists(os.path.join(self.cfg["data_dir"], self.p1)))
        self.assertEqual(projects.read_project_json(new_dir)["project_name"], "屋根B")
        with open(os.path.join(new_dir, projects.URL_FILE), encoding="utf-8") as f:
            self.assertIn(projects.project_url(self.cfg, new_dir), f.read())  # shortcut follows the rename
        self.assertEqual(self.client.get("/p/%s/" % r["id"]).status_code, 200)
        self.assertEqual(self.client.get("/p/%s/" % self.p1).status_code, 404)

    def test_follow_a_renamed_folder(self):
        old = os.path.join(self.cfg["data_dir"], self.p1)
        new_id = self.post("/api/p/%s/rename" % self.p1, {"name": "屋根B", "rename_folder": True}).get_json()["id"]
        new = os.path.join(self.cfg["data_dir"], new_id)
        self.assertEqual(projects.follow(old), new)  # Rhino's last run, found by its date time
        self.assertEqual(projects.follow(new), new)
        self.assertIsNone(projects.follow(None))
        os.makedirs(os.path.join(self.cfg["data_dir"], "other_" + self.p1.split("_", 1)[1], projects.IMAGES))
        self.assertIsNone(projects.follow(old))  # two folders with that date time: not a guess

    def test_rename_display_name_only(self):
        r = self.post("/api/p/%s/rename" % self.p1, {"name": " 表示名だけ ", "rename_folder": False}).get_json()
        self.assertEqual((r["id"], r["name"]), (self.p1, "表示名だけ"))  # the page shows the stored name
        self.assertEqual(projects.read_project_json(os.path.join(self.cfg["data_dir"], self.p1))["project_name"],
                         "表示名だけ")
        page = self.client.get("/p/%s/" % self.p1).get_data(as_text=True)
        self.assertIn('id="titleEdit"', page)  # contact sheet title can be edited in place
        self.assertIn('value="表示名だけ"', page)
        r = self.post("/api/p/%s/rename" % self.p1, {"name": "長" * 200, "rename_folder": False}).get_json()
        self.assertEqual(r["name"], "長" * 80)

    def test_rename_conflict_and_empty(self):
        os.makedirs(os.path.join(self.cfg["data_dir"], "taken_" + self.p1.split("_", 1)[1]))
        r = self.post("/api/p/%s/rename" % self.p1, {"name": "taken"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.post("/api/p/%s/rename" % self.p1, {"name": "  "}).status_code, 400)

    # ------------------------------------------------------------------ delete
    def test_delete_moves_to_recycle_bin(self):
        r = self.post("/api/p/%s/delete" % self.p1).get_json()
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.recycled, [os.path.join(self.cfg["data_dir"], self.p1)])
        self.assertTrue(os.path.isdir(os.path.join(self.trash, self.p1)))  # not destroyed
        self.assertEqual(self.ids(), [self.p2])

    def test_file_in_use_blocks_delete_without_changes(self):
        pdir = os.path.join(self.cfg["data_dir"], self.p1)
        with open(os.path.join(pdir, "images", "M000001", "iso.png"), "rb"):  # e.g. open in an image viewer
            r = self.post("/api/p/%s/delete" % self.p1)
            self.assertEqual(r.status_code, 400)
            self.assertIn("開かれている", r.get_json()["error"])
        self.assertEqual(self.recycled, [])
        self.assertTrue(os.path.isfile(os.path.join(pdir, "images", "M000001", "iso.png")))
        self.assertTrue(self.post("/api/p/%s/delete" % self.p1).get_json()["ok"])  # works once closed

    def test_delete_many_reports_each(self):
        r = self.post("/api/projects/delete", {"ids": [self.p1, "nope", self.p2]}).get_json()
        self.assertFalse(r["ok"])
        self.assertEqual(sorted(r["deleted"]), sorted([self.p1, self.p2]))
        self.assertIn("nope", r["errors"])
        self.assertEqual(self.ids(), [])

    def test_generating_project_is_protected(self):
        self.fake.generating = os.path.join(self.cfg["data_dir"], self.p1)
        r = self.post("/api/p/%s/delete" % self.p1)
        self.assertEqual(r.status_code, 400)
        self.assertIn("生成中", r.get_json()["error"])
        self.assertEqual(self.post("/api/p/%s/rename" % self.p1, {"name": "x"}).status_code, 400)
        r = self.post("/api/projects/delete", {"ids": [self.p1, self.p2]}).get_json()
        self.assertEqual(r["deleted"], [self.p2])
        self.assertTrue(os.path.isdir(os.path.join(self.cfg["data_dir"], self.p1)))

    def test_bridge_down_uses_file_timestamps(self):
        self.fake.down = True
        pdir = os.path.join(self.cfg["data_dir"], self.p1)
        info = projects.read_project_json(pdir)
        info["status"] = "running"
        projects.write_project_json(pdir, info)  # fresh write -> looks active
        self.assertEqual(self.post("/api/p/%s/delete" % self.p1).status_code, 400)
        old = time.time() - 3600  # a crashed run long ago -> deletable
        for rel in ("project.json", "index.jsonl", os.path.join("logs", "generate.log")):
            os.utime(os.path.join(pdir, rel), (old, old))
        self.assertTrue(self.post("/api/p/%s/delete" % self.p1).get_json()["ok"])

    def test_legacy_and_unknown_are_refused(self):
        legacy = os.path.join(self.cfg["data_dir"], "models")
        shutil.copytree(os.path.join(self.cfg["data_dir"], self.p1, "images"), legacy)
        self.assertEqual(self.post("/api/p/_/delete").status_code, 400)
        self.assertEqual(self.post("/api/p/nope/delete").status_code, 400)
        self.assertEqual(self.post("/api/p/..%2F..%2Fx/delete").status_code in (400, 404, 308), True)
        self.assertTrue(os.path.isdir(legacy))

    # ------------------------------------------------------------------ misc
    def test_open_folder(self):
        self.assertTrue(self.post("/api/p/%s/open_folder" % self.p1).get_json()["ok"])
        self.assertEqual(self.opened, [os.path.join(self.cfg["data_dir"], self.p1)])

    def test_cross_site_requests_are_rejected(self):
        url = "/api/p/%s/delete" % self.p1
        self.assertEqual(self.client.post(url, data="x", content_type="text/plain").status_code, 403)
        self.assertEqual(self.client.post(url, data={"a": "b"}).status_code, 403)  # form post
        self.assertEqual(self.post(url, headers={"Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(self.recycled, [])
        self.assertTrue(self.post(url, headers={"Origin": "http://localhost"}).get_json()["ok"])

    def test_rebound_host_is_rejected(self):
        evil = "http://rebind.attacker.example:5000"  # attacker's name now resolving to 127.0.0.1
        self.assertEqual(self.client.get("/api/projects", base_url=evil).status_code, 403)
        self.assertEqual(self.post("/api/p/%s/delete" % self.p1, base_url=evil, headers={"Origin": evil}).status_code,
                         403)
        self.assertEqual(self.recycled, [])
        me = socket.gethostname()
        for host in ("localhost:5000", "127.0.0.1:5000", "[::1]:5000", "192.168.1.5:5000", "localhost.:5000",
                     "foo.localhost:5000", me + ":5000", me + ".local:5000", socket.getfqdn() + ":5000"):
            self.assertEqual(self.client.get("/api/projects", base_url="http://" + host).status_code, 200, host)
        # a page opened by this PC's name may change things too (a Windows name may contain "_")
        own = "http://" + me + ":5000"
        self.assertTrue(self.post("/api/p/%s/memo" % self.p1, base_url=own, headers={"Origin": own.lower()},
                                  body={"memo": "x"}).get_json()["ok"])


if __name__ == "__main__":
    unittest.main()
