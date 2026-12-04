"""Web publishing (web_explorer/publish.py, common/publishing.py) against a local fake of the Cloudflare API."""
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from blake3 import blake3  # noqa: E402

from common import projects, publishing  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import publish  # noqa: E402
from web_explorer.app import create_app  # noqa: E402

ACCOUNT = "0123456789abcdef0123456789abcdef"
TOKEN = "test-token"


class FakeCloudflare:
    """Just enough of api.cloudflare.com/client/v4 for Pages Direct Upload."""

    def __init__(self):
        self.project = None
        self.assets = {}        # hash -> (base64 text, contentType)
        self.deployments = []   # manifests
        self.uploads = 0
        self.token = TOKEN
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, result=None, errors=()):
                body = json.dumps({"success": status < 300, "errors": [{"code": c, "message": m} for c, m in errors],
                                   "result": result}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                return self._raw

            def handle_one(self, method):
                # read first, whatever the route: answering with the body unread makes Windows reset the
                # connection, and the publisher then saw a random "cannot connect" (flaky tests)
                self._raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("/client/v4", 1)[-1]
                auth = self.headers.get("Authorization", "")
                acct = "/accounts/%s/pages/projects" % ACCOUNT
                if path.startswith("/pages/assets/"):
                    if auth != "Bearer jwt-1":
                        return self._send(401, None, [(8000000, "bad jwt")])
                    body = json.loads(self._body())
                    if path.endswith("check-missing"):
                        return self._send(200, [h for h in body["hashes"] if h not in fake.assets])
                    if path.endswith("upload"):
                        fake.uploads += 1
                        for item in body:
                            assert item["base64"] is True
                            fake.assets[item["key"]] = (item["value"], item["metadata"]["contentType"])
                        return self._send(200, None)
                    if path.endswith("upsert-hashes"):
                        return self._send(200, True)
                if auth != "Bearer " + fake.token:
                    return self._send(403, None, [(10000, "Authentication error")])
                if method == "GET" and path == acct + "/site":
                    if not fake.project:
                        return self._send(404, None, [(8000007, "Project not found")])
                    return self._send(200, fake.project)
                if method == "POST" and path == acct:
                    body = json.loads(self._body())
                    fake.project = {"name": body["name"], "subdomain": "site-x1.pages.dev",
                                    "production_branch": body["production_branch"]}
                    return self._send(200, fake.project)
                if method == "GET" and path == acct + "/site/upload-token":
                    return self._send(200, {"jwt": "jwt-1"})
                if method == "POST" and path == acct + "/site/deployments":
                    raw = self._body().decode()
                    manifest = json.loads(re.search(r'name="manifest"\r\n\r\n(.*?)\r\n--', raw, re.S).group(1))
                    branch = re.search(r'name="branch"\r\n\r\n(.*?)\r\n--', raw, re.S).group(1)
                    missing = [k for k, h in manifest.items() if h not in fake.assets]
                    if missing:
                        return self._send(400, None, [(8000096, "missing assets %s" % missing[:3])])
                    fake.deployments.append({"manifest": manifest, "branch": branch, "headers": "_headers" in raw})
                    return self._send(200, {"id": "d%d" % len(fake.deployments),
                                            "latest_stage": {"name": "deploy", "status": "success"}})
                return self._send(404, None, [(7003, "no route %s %s" % (method, path))])

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d/client/v4" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def served(self, manifest_path):
        """Bytes Cloudflare would serve for a path of the latest deployment."""
        return base64.b64decode(self.assets[self.deployments[-1]["manifest"][manifest_path]][0])


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(self.tmp, "appdata"),
                                           publishing.TOKEN_ENV: TOKEN})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "屋根A"
        self.cfg["publish"] = {"enabled": True, "account_id": ACCOUNT, "pages_project": "site", "auto_new": True}
        self.proj = self.make_project(["1,2,3", "4,5,6"])
        self.cf = FakeCloudflare()
        self.addCleanup(self.cf.close)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_project(self, values):
        fake = FakeBridge(self.cfg)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values"] + values))
        proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=fake, project_dir=proj)
        return proj

    def client(self, token=TOKEN):
        return publish.Pages(ACCOUNT, token, "site", api=self.cf.url, timeout=10)

    def test_asset_hash_matches_wrangler_formula(self):
        p = os.path.join(self.tmp, "a.glb")
        with open(p, "wb") as f:
            f.write(b"\x00\x01hello")
        expect = blake3(base64.b64encode(b"\x00\x01hello") + b"glb").hexdigest()[:32]
        self.assertEqual(publish.asset_hash(p), expect)

    def test_make_slug(self):
        self.assertEqual(publishing.make_slug(r"C:\x\屋根A_20261026_155900", "屋根A"), "a-20261026-155900")
        self.assertEqual(publishing.make_slug(r"C:\x\屋根_20261026_155900", "屋根"), "project-20261026-155900")
        self.assertEqual(publishing.make_slug(r"C:\x\Roof v2_20261026_155900", "Roof v2"), "roof-v2-20261026-155900")

    def test_publish_new_project(self):
        r = publish.publish(self.cfg, enable=[self.proj], client=self.client())
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(self.cf.project["production_branch"], "main")  # created on first use
        st = publishing.read_state(self.proj)
        slug = st["slug"]
        self.assertEqual((st["enabled"], st["status"]), (True, "published"))
        self.assertEqual(st["url"], "https://site-x1.pages.dev/%s/" % slug)
        self.assertEqual(publishing.site_url(self.cfg), "https://site-x1.pages.dev/")
        dep = self.cf.deployments[-1]
        self.assertEqual(dep["branch"], "main")
        self.assertTrue(dep["headers"])
        m = dep["manifest"]
        for k in ("/index.html", "/%s/index.html" % slug, "/%s/map.html" % slug, "/%s/viewer.html" % slug,
                  "/%s/data/points.js" % slug, "/%s/data/M000001.glb" % slug, "/%s/assets/ghde_runtime.js" % slug,
                  "/%s/img/M000002/iso.png" % slug):
            self.assertIn(k, m)
        self.assertFalse([k for k in m if k.endswith((".tmp", "site.json", "hashes.json"))])
        with open(os.path.join(self.proj, "images", "M000001", "model.glb"), "rb") as f:
            self.assertEqual(self.cf.served("/%s/data/M000001.glb" % slug), f.read())
        self.assertEqual(self.cf.assets[m["/%s/data/M000001.glb" % slug]][1], "model/gltf-binary")
        index = self.cf.served("/index.html").decode("utf-8")
        self.assertIn('href="%s/"' % slug, index)
        # the list page uses the local list's style and filter / sort script, published at the site root
        self.assertIn('href="%s/map.html"' % slug, index)
        for asset in ("assets/style.css", "assets/projects.js"):
            self.assertRegex(index, re.escape(asset) + r"\?v=[0-9a-f]{10}")  # versioned: never a stale cached copy
            self.assertIn("/" + asset, m)
        self.assertIn("屋根A", index)
        # a click on a card shows the embedded summary (the local list's pane, read-only)
        self.assertIn('id="pdetail"', index)
        self.assertIn('data-view="rows"', index)
        self.assertIn("/assets/splitter.js", m)
        sums = json.loads(re.search(r"window\.GHDE_SUMMARIES = (.*?);</script>", index).group(1))
        self.assertEqual(sums[slug]["count"], 2)
        self.assertEqual(sums[slug]["links"]["map"], slug + "/map.html")
        self.assertNotIn(self.tmp.replace("\\", "\\\\"), index)  # no local folder (project, GH file) on the site
        self.assertNotIn(self.tmp, index)
        page = self.cf.served("/%s/index.html" % slug).decode("utf-8")
        self.assertIn('href="../"', page)
        self.assertIn("公開版", page)
        for p in ("index.html", "map.html", "comments.html"):  # the local header, without its editing parts
            head = self.cf.served("/%s/%s" % (slug, p)).decode("utf-8").split("</header>")[0]
            self.assertIn('<a class="back" href="../"', head)
            self.assertIn("2 モデル", head)
            self.assertNotIn("sheetShare", head)
        runtime = self.cf.served("/%s/assets/ghde_runtime.js" % slug).decode("utf-8")
        self.assertIn('.glb', runtime)  # web loader fetches plain .glb files
        self.assertNotIn('atob(b64)', runtime)
        self.assertFalse(any(k.endswith("/data/M000001.js") for k in m))
        # the export lives outside the (synced) output folder
        self.assertTrue(publishing.cache_root(self.cfg).startswith(os.path.join(self.tmp, "appdata")))
        self.assertFalse(os.path.exists(os.path.join(self.proj, slug)))

    def test_republish_sends_only_changes(self):
        publish.publish(self.cfg, enable=[self.proj], client=self.client())
        first = len(self.cf.assets)
        r = publish.publish(self.cfg, rebuild=[self.proj], client=self.client())
        self.assertEqual(r["status"], "done", r)
        self.assertLess(r["sent"], first / 3)  # images / 3D / runtime are already there
        # a second project joins the same site; the first stays
        proj2 = self.make_project(["7,8,9"])
        r = publish.publish(self.cfg, enable=[proj2], client=self.client())
        m = self.cf.deployments[-1]["manifest"]
        slugs = {publishing.read_state(p)["slug"] for p in (self.proj, proj2)}
        self.assertEqual(len(slugs), 2)
        for s in slugs:
            self.assertIn("/%s/index.html" % s, m)
        self.assertIn("/assets/projects.js", m)  # not swept away as an unknown folder on a later publish

    def test_app_update_rebuilds_every_published_page(self):
        proj2 = self.make_project(["7,8,9"])
        publish.publish(self.cfg, enable=[self.proj, proj2], client=self.client())
        self.assertFalse(publish.outdated(self.cfg))
        r = publish.publish(self.cfg, rebuild=[self.proj], client=self.client())
        self.assertEqual(len(r["projects"]), 1)  # same code: only the asked-for project
        with mock.patch.object(publish, "page_code", return_value="newer"):
            self.assertTrue(publish.outdated(self.cfg))
            with mock.patch.object(publish.Pages, "deploy", side_effect=publish.PublishError("boom")):
                publish.publish(self.cfg, client=self.client())
            self.assertTrue(publish.outdated(self.cfg))  # not live yet: still to do
            r = publish.publish(self.cfg, client=self.client())  # what the web server starts after an update
            self.assertEqual(r["status"], "done", r)
            self.assertEqual(len(r["projects"]), 2)
            self.assertFalse(publish.outdated(self.cfg))
        # the web server starts that publish only when needed
        from web_explorer.app import _refresh_published_pages
        calls = []
        with mock.patch.object(publish, "page_code", return_value="newer"):
            self.assertFalse(_refresh_published_pages(self.cfg, spawn=lambda c, python=None: calls.append(c)))
        with mock.patch.object(publish, "page_code", return_value="newest"):
            self.assertTrue(_refresh_published_pages(self.cfg, spawn=lambda c, python=None: calls.append(c)))
        self.assertEqual(len(calls), 1)

    def test_page_code_is_the_app_version(self):
        from common.config import VERSION
        self.assertEqual(publish.page_code(), VERSION)  # development edits do not republish; a release does

    def test_unpublish_and_deleted_projects_leave_the_site(self):
        proj2 = self.make_project(["7,8,9"])
        publish.publish(self.cfg, enable=[self.proj, proj2], client=self.client())
        slug1, slug2 = (publishing.read_state(p)["slug"] for p in (self.proj, proj2))
        r = publish.publish(self.cfg, disable=[self.proj], client=self.client())
        self.assertEqual(r["removed"], [slug1])
        m = self.cf.deployments[-1]["manifest"]
        self.assertFalse([k for k in m if k.startswith("/%s/" % slug1)])
        self.assertIn("/%s/index.html" % slug2, m)
        self.assertEqual(publishing.read_state(self.proj)["status"], "unpublished")
        shutil.rmtree(proj2)  # deleted locally
        publish.publish(self.cfg, client=self.client())
        m = self.cf.deployments[-1]["manifest"]
        self.assertEqual([k for k in m if k.count("/") > 1 and not k.startswith("/assets/")], [])  # no project left
        self.assertNotIn(slug2, self.cf.served("/index.html").decode("utf-8"))

    def test_bad_token_is_recorded_not_raised(self):
        r = publish.publish(self.cfg, enable=[self.proj], client=self.client(token="wrong"))
        self.assertEqual(r["status"], "error")
        self.assertIn("API トークン", r["error"])
        self.assertTrue(r["error"].startswith("準備: "))  # the failing stage is named
        st = publishing.read_state(self.proj)
        self.assertEqual((st["enabled"], st["status"]), (True, "error"))
        self.assertFalse(os.path.exists(os.path.join(publishing.cache_root(self.cfg), ".lock")))

    def test_failing_stage_is_named(self):
        for method, stage in (("upload", "アップロード"), ("deploy", "デプロイ")):
            with mock.patch.object(publish.Pages, method, side_effect=publish.PublishError("boom")):
                r = publish.publish(self.cfg, enable=[self.proj], client=self.client())
            self.assertEqual(r["error"], stage + ": boom")
            self.assertEqual(publishing.read_state(self.proj)["error"], stage + ": boom")

    def test_missing_settings(self):
        self.cfg["publish"]["account_id"] = "nope"
        with mock.patch.dict(os.environ, {publishing.TOKEN_ENV: ""}):
            probs = publishing.problems(self.cfg)
        self.assertEqual(len(probs), 2)
        r = publish.publish(self.cfg, enable=[self.proj], client=self.client())
        self.assertEqual(r["status"], "error")
        self.assertIn("アカウント ID", r["error"])

    def test_busy_publisher_queues_the_request(self):
        root = publishing.cache_root(self.cfg)
        os.makedirs(root, exist_ok=True)
        open(os.path.join(root, ".lock"), "w").close()  # another publisher is running
        r = publish.publish(self.cfg, enable=[self.proj], client=self.client())
        self.assertEqual(r["status"], "queued")
        self.assertEqual(publishing.read_state(self.proj)["status"], "queued")
        self.assertEqual(self.cf.deployments, [])
        os.remove(os.path.join(root, ".lock"))
        proj2 = self.make_project(["7,8,9"])
        publish.publish(self.cfg, enable=[proj2], client=self.client())  # also handles the queued one
        self.assertEqual(publishing.read_state(self.proj)["status"], "published")
        self.assertEqual(publishing.read_state(proj2)["status"], "published")
        self.assertFalse(os.path.exists(os.path.join(root, ".pending")))

    def test_token_storage(self):
        with mock.patch.dict(os.environ, {publishing.TOKEN_ENV: ""}):
            self.assertEqual(publishing.read_token(), "")
            publishing.save_token("  abc  ")
            self.assertEqual(publishing.read_token(), "abc")
            self.assertTrue(publishing.token_path().startswith(os.path.join(self.tmp, "appdata")))
            publishing.save_token("")
            self.assertEqual(publishing.read_token(), "")

    def test_after_run(self):
        calls = []
        with mock.patch.object(publishing, "spawn", side_effect=lambda c, **kw: calls.append(kw)):
            publishing.after_run(self.cfg, self.proj, "generate", "done")       # new project, auto_new
            publishing.after_run(self.cfg, self.proj, "metrics", "done")        # not published: nothing
            publishing.after_run(self.cfg, self.proj, "generate", "error")      # failed run: nothing
            publishing.write_state(self.proj, enabled=True)
            publishing.after_run(self.cfg, self.proj, "metrics", "done")        # published: refresh
            self.cfg["publish"]["enabled"] = False
            publishing.after_run(self.cfg, self.proj, "metrics", "done")        # publishing off
            self.cfg["publish"]["enabled"] = True
            publishing.write_state(self.proj, enabled=False)
            projects.write_project_json(self.proj, dict(projects.read_project_json(self.proj), values_only=True))
            publishing.after_run(self.cfg, self.proj, "generate", "done")       # values only: no images to show
        self.assertEqual(calls, [{"enable": [self.proj]}, {"rebuild": [self.proj]}])

    def test_rename_and_memo_reach_the_site(self):
        publish.publish(self.cfg, enable=[self.proj], client=self.client())
        slug = publishing.read_state(self.proj)["slug"]
        calls = []
        app = create_app(self.cfg, client=FakeBridge(self.cfg),
                         publisher=lambda c, rebuild=(), enable=(), disable=(): calls.append(list(rebuild)))
        c = app.test_client()
        d = c.post("/api/p/%s/rename" % os.path.basename(self.proj), json={"name": "屋根B"}).get_json()
        new_dir = os.path.join(self.cfg["data_dir"], d["id"])
        self.assertEqual(calls, [[new_dir]])
        c.post("/api/p/%s/memo" % d["id"], json={"memo": "南面案"})
        self.assertEqual(calls[-1], [new_dir])
        r = publish.publish(self.cfg, rebuild=calls[-1], client=self.client())
        self.assertEqual(r["status"], "done", r)
        index = self.cf.served("/index.html").decode("utf-8")
        self.assertIn("屋根B", index)
        self.assertIn("南面案", index)
        self.assertNotIn("屋根A", index)
        self.assertEqual(publishing.read_state(new_dir)["url"], "https://site-x1.pages.dev/%s/" % slug)  # same URL
        # not published: nothing to refresh
        proj2 = self.make_project(["7,8,9"])
        c.post("/api/p/%s/memo" % os.path.basename(proj2), json={"memo": "x"})
        self.assertEqual(len(calls), 2)

    def test_web_endpoint(self):
        calls = []
        app = create_app(self.cfg, client=FakeBridge(self.cfg),
                         publisher=lambda c, rebuild=(), enable=(), disable=(): calls.append((rebuild, enable, disable)))
        c = app.test_client()
        pid = os.path.basename(self.proj)
        self.assertIn('id="sheetPublish"', c.get("/p/%s/" % pid).get_data(as_text=True))
        d = c.get("/api/p/%s/publish" % pid).get_json()
        self.assertEqual((d["ok"], d["enabled"], d["problems"]), (True, True, []))
        self.assertEqual(c.post("/api/p/%s/publish" % pid, data="x").status_code, 403)
        self.assertEqual(c.post("/api/p/%s/publish" % pid, json={}).status_code, 400)  # update: not published
        d = c.post("/api/p/%s/publish" % pid, json={"enabled": True}).get_json()
        self.assertEqual(d["state"]["status"], "starting")
        self.assertEqual(calls[-1], ((), [self.proj], ()))
        publishing.write_state(self.proj, enabled=True)
        c.post("/api/p/%s/publish" % pid, json={})
        self.assertEqual(calls[-1], ([self.proj], (), ()))
        c.post("/api/p/%s/publish" % pid, json={"enabled": False})
        self.assertEqual(calls[-1], ((), (), [self.proj]))
        # deleting a published project takes it off the site
        with mock.patch.object(projects, "move_to_recycle_bin", side_effect=shutil.rmtree):
            self.assertTrue(c.post("/api/p/%s/delete" % pid, json={}).get_json()["ok"])
        self.assertEqual(calls[-1], ((), (), ()))
        self.cfg["publish"]["enabled"] = False
        proj2 = self.make_project(["7,8,9"])
        r = c.post("/api/p/%s/publish" % os.path.basename(proj2), json={"enabled": True})
        self.assertEqual(r.status_code, 400)
        self.assertIn("オフ", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
