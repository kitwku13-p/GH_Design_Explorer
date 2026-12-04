"""Design reviews (common/reviews.py), their web API and the shared-page export."""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects, reviews  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import export_static  # noqa: E402
from web_explorer.app import create_app  # noqa: E402


def imp(file_id):
    """The id an imported comment gets (reviews.merge never keeps a file's id)."""
    return "imp-" + hashlib.sha256(file_id.encode("utf-8")).hexdigest()[:32]


class ReviewStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_defaults(self):
        doc = reviews.load(self.tmp)
        ids = [c["id"] for c in doc["criteria"]]
        self.assertEqual(ids[0], "design")
        self.assertEqual([c["id"] for c in doc["criteria"] if c["enabled"]], ["design"])
        for extra in ("structure", "environment", "cost", "regulation", "construction"):
            self.assertIn(extra, ids)

    def test_comment_targets(self):
        a = reviews.put_comment(self.tmp, {"model": "M000001", "text": "全体の印象", "author": "A"})
        b = reviews.put_comment(self.tmp, {"model": "M000001", "target": {"kind": "image", "view": "iso"},
                                           "text": "屋根の端", "author": "A", "criterion": "design"})
        c = reviews.put_comment(self.tmp, {"model": "M000001", "target": {"kind": "pin", "view": "top", "x": 0.25, "y": 0.75},
                                           "text": "ここ", "author": "B"})
        self.assertEqual(a["target"], {"kind": "model"})
        self.assertEqual(b["target"], {"kind": "image", "view": "iso"})
        self.assertEqual(c["target"], {"kind": "pin", "view": "top", "x": 0.25, "y": 0.75})
        self.assertEqual(len(reviews.load(self.tmp)["comments"]), 3)
        for bad in ({"kind": "pin", "view": "top", "x": 1.5, "y": 0}, {"kind": "image"}, {"kind": "what"}):
            with self.assertRaises(reviews.ReviewError):
                reviews.put_comment(self.tmp, {"model": "M000001", "target": bad, "text": "x"})
        with self.assertRaises(reviews.ReviewError):
            reviews.put_comment(self.tmp, {"model": "M000001", "text": "  "})
        with self.assertRaises(reviews.ReviewError):
            reviews.put_comment(self.tmp, {"model": "M000001", "text": "x", "criterion": "nope"})
        with self.assertRaises(reviews.ReviewError):
            reviews.put_comment(self.tmp, {"model": "../x", "text": "x"})

    def test_edit_resolve_delete(self):
        c = reviews.put_comment(self.tmp, {"model": "M1", "text": "a", "author": "A"})
        reviews.put_comment(self.tmp, {"id": c["id"], "text": "b", "resolved": True})
        cur = reviews.load(self.tmp)["comments"][0]
        self.assertEqual((cur["text"], cur["resolved"]), ("b", True))
        reviews.put_comment(self.tmp, {"id": c["id"], "delete": True})
        self.assertEqual(reviews.load(self.tmp)["comments"], [])
        with self.assertRaises(reviews.ReviewError):
            reviews.put_comment(self.tmp, {"id": c["id"], "text": "x"})

    def test_ratings_and_summary(self):
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "design", "author": "A", "score": 4})
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "design", "author": "B", "score": 2})
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "design", "author": "A", "score": 5})  # replaces A's
        doc = reviews.load(self.tmp)
        self.assertEqual(len(doc["ratings"]), 2)
        self.assertEqual(reviews.summary(doc)["M1"]["ratings"]["design"], {"avg": 3.5, "n": 2})
        self.assertEqual(reviews.rating_metrics(doc), {"M1": {"★意匠性": 3.5}})
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "design", "author": "B", "score": 0})  # clear
        self.assertEqual(reviews.summary(reviews.load(self.tmp))["M1"]["ratings"]["design"], {"avg": 5.0, "n": 1})
        for bad in (6, -1, "x"):
            with self.assertRaises(reviews.ReviewError):
                reviews.put_rating(self.tmp, {"model": "M1", "criterion": "design", "author": "A", "score": bad})
        with self.assertRaises(reviews.ReviewError):
            reviews.put_rating(self.tmp, {"model": "M1", "criterion": None, "author": "A", "score": 3})

    def test_criteria_are_extensible(self):
        crit = reviews.load(self.tmp)["criteria"]
        crit[1]["enabled"] = True                     # structure on
        crit.append({"id": "daylight", "label": "採光", "group": "環境", "enabled": True})
        reviews.put_criteria(self.tmp, crit)
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "daylight", "author": "A", "score": 3})
        reviews.put_rating(self.tmp, {"model": "M1", "criterion": "structure", "author": "A", "score": 2})
        self.assertEqual(reviews.rating_metrics(reviews.load(self.tmp))["M1"], {"★採光": 3.0, "★構造": 2.0})
        for bad in ([], [{"id": "1bad", "label": "x"}], [{"id": "a", "label": ""}],
                    [{"id": "a", "label": "x"}, {"id": "a", "label": "y"}]):
            with self.assertRaises(reviews.ReviewError):
                reviews.put_criteria(self.tmp, bad)

    def test_merge_from_shared_page(self):
        own = reviews.put_comment(self.tmp, {"model": "M1", "text": "own", "author": "A"})
        payload = {"format": "ghde-review", "comments": [
            {"id": "a" * 32, "model": "M1", "target": {"kind": "pin", "view": "iso", "x": .5, "y": .5}, "text": "shared",
             "author": "B", "criterion": "design", "created": "2026-10-30T10:00:00", "updated": "2026-10-30T10:00:00"},
            {"id": "b" * 32, "model": "M1", "text": "", "author": "B"},             # invalid: empty
            {"id": "c" * 32, "model": "M1", "text": "x", "criterion": "gone"}],     # unknown criterion -> none
            "ratings": [{"model": "M1", "criterion": "design", "author": "B", "score": 4, "updated": "2026-10-30T10:00:00"},
                        {"model": "M1", "criterion": "design", "author": "B", "score": 9}]}
        r = reviews.merge(self.tmp, payload)
        self.assertEqual(r, {"comments": 2, "ratings": 1, "skipped": 2})
        r = reviews.merge(self.tmp, payload)               # same file again: nothing new
        self.assertEqual((r["comments"], r["ratings"]), (0, 0))
        doc = reviews.load(self.tmp)
        self.assertEqual(len(doc["comments"]), 3)
        self.assertIn(own["id"], [c["id"] for c in doc["comments"]])
        self.assertIsNone(next(c for c in doc["comments"] if c["id"] == imp("c" * 32))["criterion"])
        # a file only adds: no comment or rating already here changes, whatever name it gives (F2 / F10)
        evil = {"comments": [dict(id=own["id"], model="M1", text="hijacked", author="A", updated="2099-01-01T00:00:00"),
                             dict(id="a" * 32, model="M1", text="edited", author="B", updated="2099-01-01T00:00:00")],
                "ratings": [{"model": "M1", "criterion": "design", "author": "B", "score": 1, "updated": "2099-01-01T00:00:00"}]}
        self.assertEqual(reviews.merge(self.tmp, evil), {"comments": 0, "ratings": 0, "skipped": 0})
        doc = reviews.load(self.tmp)
        texts = {c["id"]: c["text"] for c in doc["comments"]}
        self.assertEqual((texts[own["id"]], texts[imp("a" * 32)]), ("own", "shared"))
        self.assertEqual([r["score"] for r in doc["ratings"] if r["author"] == "B"], [4])
        # a file's ids are never used as is (a site comment missing here could be overwritten by the next sync):
        # they are hashed, so the same file still adds nothing new
        doc = reviews.load(self.tmp)
        self.assertNotIn("a" * 32, [c["id"] for c in doc["comments"]])
        self.assertTrue(all(c["id"].startswith("imp-") for c in doc["comments"] if c["id"] != own["id"]))
        self.assertEqual(reviews.merge(self.tmp, {"comments": [dict(id=own["id"], model="M1", text="x")]})["comments"], 0)
        # far-future times are clamped to now
        future = {"comments": [dict(id="e" * 32, model="M1", text="x", updated="2099-01-01T00:00:00")]}
        reviews.merge(self.tmp, future)
        e = next(c for c in reviews.load(self.tmp)["comments"] if c["id"] == imp("e" * 32))
        self.assertLess(reviews.ts(e["updated"]), reviews.ts("2030-01-01T00:00:00"))
        # junk after 32 chars must not hide a future time from the check
        sneaky = {"comments": [dict(id="d" * 32, model="M1", text="x", updated="2099-01-01T00:00:00+00:00" + "x" * 20)]}
        reviews.merge(self.tmp, sneaky)
        d = next(c for c in reviews.load(self.tmp)["comments"] if c["id"] == imp("d" * 32))
        self.assertLess(reviews.ts(d["updated"]), reviews.ts("2030-01-01T00:00:00"))
        with self.assertRaises(reviews.ReviewError):
            reviews.merge(self.tmp, {"comments": "nope"})


class ReviewWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "屋根A"
        fake = FakeBridge(self.cfg)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3", "4,5,6"]))
        self.proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=fake, project_dir=self.proj)
        self.pid = os.path.basename(self.proj)
        self.c = create_app(self.cfg, client=fake).test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def url(self, a=""):
        return "/api/p/%s/reviews%s" % (self.pid, "/" + a if a else "")

    def test_api_round_trip(self):
        html = self.c.get("/p/%s/" % self.pid).get_data(as_text=True)
        self.assertIn("review.js", html)
        d = self.c.get(self.url()).get_json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["comments"], [])
        r = self.c.post(self.url("comment"), json={"model": "M000001", "text": "良い", "author": "A",
                                                   "target": {"kind": "pin", "view": "iso", "x": .1, "y": .2}}).get_json()
        self.assertTrue(r["ok"], r)
        cid = r["result"]["id"]
        self.assertEqual(r["summary"]["M000001"]["comments"], 1)
        self.assertTrue(self.c.post(self.url("rating"), json={"model": "M000001", "criterion": "design", "author": "A", "score": 5}).get_json()["ok"])
        bad = self.c.post(self.url("rating"), json={"model": "M000001", "criterion": "design", "author": "A", "score": 7})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.c.post(self.url("comment"), data="x").status_code, 403)
        self.assertTrue(self.c.post(self.url("comment"), json={"id": cid, "resolved": True}).get_json()["ok"])
        # ratings appear as a map metric
        pts = self.c.get("/api/p/%s/points" % self.pid).get_json()
        self.assertIn("★意匠性", [m["name"] for m in pts["metrics"]])
        p1 = next(p for p in pts["points"] if p["id"] == "M000001")
        self.assertEqual(p1["metrics"]["★意匠性"], 5.0)
        # export -> import into a fresh project folder copy is idempotent
        exp = self.c.get(self.url("export"))
        self.assertIn("attachment", exp.headers["Content-Disposition"])
        payload = json.loads(exp.get_data(as_text=True))
        r = self.c.post(self.url("import"), json={"payload": payload}).get_json()
        self.assertEqual((r["result"]["comments"], r["result"]["ratings"]), (0, 0))
        self.assertEqual(self.c.get("/api/p/nope/reviews").status_code, 404)

    def test_criteria_api(self):
        crit = self.c.get(self.url()).get_json()["criteria"]
        crit[1]["enabled"] = True
        r = self.c.post(self.url("criteria"), json={"criteria": crit}).get_json()
        self.assertTrue(r["ok"])
        self.assertTrue(r["criteria"][1]["enabled"])
        self.assertEqual(self.c.post(self.url("criteria"), json={"criteria": []}).status_code, 400)

    def test_shared_export_embeds_reviews(self):
        reviews.put_comment(self.proj, {"model": "M000002", "text": "共有前のコメント", "author": "A"})
        reviews.put_rating(self.proj, {"model": "M000002", "criterion": "design", "author": "A", "score": 3})
        out = export_static.export_project(self.cfg, self.proj, out_dir=os.path.join(self.tmp, "share"))["folder"]
        with open(os.path.join(out, "data", "reviews.js"), encoding="utf-8") as f:
            js = f.read()
        data = json.loads(re.match(r"window\.GHDE_REVIEWS = (.*);\s*$", js, re.S).group(1))
        self.assertEqual(data["comments"][0]["text"], "共有前のコメント")
        self.assertEqual(data["project"], self.pid)
        self.assertTrue(os.path.isfile(os.path.join(out, "assets", "review.js")))
        for page in ("index.html", "map.html", "viewer.html"):  # pane width handles in the shared copy too
            self.assertIn("assets/splitter.js", open(os.path.join(out, page), encoding="utf-8").read(), page)
        self.assertTrue(os.path.isfile(os.path.join(out, "assets", "splitter.js")))
        for page in ("map.html", "comments.html"):  # the shared detail pane
            html = open(os.path.join(out, page), encoding="utf-8").read()
            self.assertIn('id="dpane"', html)
            self.assertIn("assets/dpane.js", html)
        self.assertTrue(os.path.isfile(os.path.join(out, "assets", "dpane.js")))
        html = open(os.path.join(out, "index.html"), encoding="utf-8").read()
        self.assertLess(html.index("data/reviews.js"), html.index("assets/review.js"))
        with open(os.path.join(out, "data", "points.js"), encoding="utf-8") as f:
            pts = json.loads(f.read()[len("window.GHDE_POINTS = "):].rstrip().rstrip(";"))
        self.assertEqual(next(p for p in pts["points"] if p["id"] == "M000002")["metrics"]["★意匠性"], 3.0)


if __name__ == "__main__":
    unittest.main()
