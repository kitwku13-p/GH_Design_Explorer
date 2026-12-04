"""Live review sharing: local reviews.json <-> the published site's D1 database, and the publisher's
site setup (database, binding, worker upload). Cloudflare is faked; D1 SQL runs in a real SQLite."""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects, publishing, reviews, reviews_cloud  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import publish  # noqa: E402
from web_explorer.app import create_app  # noqa: E402

ACCOUNT = "0123456789abcdef0123456789abcdef"
TOKEN = "test-token"


class FakeCloudflare:
    """Pages Direct Upload + D1 (list / create / query) + project PATCH."""

    def __init__(self, d1_allowed=True):
        self.d1_allowed = d1_allowed
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.lock = threading.Lock()
        self.databases = []
        self.project = None
        self.patches = []
        self.assets = set()
        self.deployments = []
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

            def route(self, method):
                # read first, whatever the route: answering with the body unread makes Windows reset the
                # connection, and the publisher then saw a random "cannot connect" (flaky tests)
                self._raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("/client/v4", 1)[-1]
                auth = self.headers.get("Authorization", "")
                acct = "/accounts/%s" % ACCOUNT
                if path.startswith("/pages/assets/"):
                    body = json.loads(self._body())
                    if path.endswith("check-missing"):
                        return self._send(200, [h for h in body["hashes"] if h not in fake.assets])
                    if path.endswith("upload"):
                        fake.assets.update(i["key"] for i in body)
                    return self._send(200, True)
                if auth != "Bearer " + TOKEN:
                    return self._send(403, None, [(10000, "Authentication error")])
                if path.startswith(acct + "/d1/"):
                    if not fake.d1_allowed:
                        return self._send(401, None, [(10000, "Authentication error")])
                    if method == "GET" and path.startswith(acct + "/d1/database?"):
                        return self._send(200, [{"uuid": d, "name": n} for d, n in fake.databases])
                    if method == "POST" and path == acct + "/d1/database":
                        name = json.loads(self._body())["name"]
                        fake.databases.append(("db-%d" % (len(fake.databases) + 1), name))
                        return self._send(200, {"uuid": fake.databases[-1][0], "name": name})
                    m = re.match(re.escape(acct) + r"/d1/database/([^/]+)/query$", path)
                    if method == "POST" and m:
                        body = json.loads(self._body())
                        stmts = body.get("batch") or [body]
                        out = []
                        with fake.lock:
                            for st in stmts:
                                cur = fake.db.execute(st["sql"], st.get("params") or [])
                                cols = [c[0] for c in cur.description or []]
                                out.append({"success": True, "results": [dict(zip(cols, r)) for r in cur.fetchall()], "meta": {}})
                            fake.db.commit()
                        return self._send(200, out)
                proj = acct + "/pages/projects"
                if method == "GET" and path == proj + "/site":
                    return self._send(200, fake.project) if fake.project else self._send(404, None, [(8000007, "nf")])
                if method == "POST" and path == proj:
                    fake.project = {"name": "site", "subdomain": "site-x1.pages.dev",
                                    "deployment_configs": {"production": {"compatibility_date": "2026-10-26"}}}
                    return self._send(200, fake.project)
                if method == "PATCH" and path == proj + "/site":
                    body = json.loads(self._body())
                    fake.patches.append(body)
                    fake.project["deployment_configs"]["production"].update(body["deployment_configs"]["production"])
                    return self._send(200, fake.project)
                if method == "GET" and path == proj + "/site/upload-token":
                    return self._send(200, {"jwt": "jwt-1"})
                if method == "POST" and path == proj + "/site/deployments":
                    raw = self._body()
                    ctype = self.headers.get("Content-Type")
                    fake.deployments.append(parse_multipart(raw, ctype))
                    return self._send(200, {"id": "d%d" % len(fake.deployments),
                                            "latest_stage": {"name": "deploy", "status": "success"}})
                return self._send(404, None, [(7003, "no route %s %s" % (method, path))])

            def do_GET(self):
                self.route("GET")

            def do_POST(self):
                self.route("POST")

            def do_PATCH(self):
                self.route("PATCH")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d/client/v4" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def sql(self, sql, params=()):
        with self.lock:
            cur = self.db.execute(sql, params)
            cols = [c[0] for c in cur.description or []]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            self.db.commit()
            return rows


def parse_multipart(raw, ctype):
    """{name: (headers dict, bytes)} of a multipart/form-data body."""
    boundary = re.search(r"boundary=([^;]+)", ctype).group(1).encode()
    out = {}
    for part in raw.split(b"--" + boundary)[1:-1]:
        head, _, body = part.strip(b"\r\n").partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        name = re.search(r'name="([^"]+)"', headers["Content-Disposition"]).group(1)
        out[name] = (headers, body)
    return out


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(self.tmp, "appdata"), publishing.TOKEN_ENV: TOKEN})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "屋根A"
        self.cfg["publish"] = {"enabled": True, "account_id": ACCOUNT, "pages_project": "site", "auto_new": True}
        fake = FakeBridge(self.cfg)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3", "4,5,6"]))
        self.proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=fake, project_dir=self.proj)
        self.bridge = fake
        self.cf = FakeCloudflare()
        self.addCleanup(self.cf.close)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def publish(self):
        return publish.publish(self.cfg, enable=[self.proj],
                               client=publish.Pages(ACCOUNT, TOKEN, "site", api=self.cf.url, timeout=10))

    def test_publisher_sets_up_shared_comments(self):
        reviews.put_comment(self.proj, {"model": "M000001", "text": "公開前のコメント", "author": "A"})
        r = self.publish()
        self.assertEqual(r["status"], "done", r)
        self.assertTrue(r["live"], r)
        self.assertEqual(self.cf.databases, [("db-1", "ghde-reviews-site")])
        prod = self.cf.project["deployment_configs"]["production"]
        self.assertEqual(prod["d1_databases"], {"DB": {"id": "db-1"}})
        self.assertEqual(prod["compatibility_date"], "2026-10-26")          # kept
        # the worker went up as wrangler's _worker.bundle (inner multipart: metadata + ES module)
        dep = self.cf.deployments[-1]
        headers, bundle = dep["_worker.bundle"]
        inner = parse_multipart(bundle, headers["Content-Type"])
        self.assertEqual(json.loads(inner["metadata"][1]), {"main_module": "_worker.js"})
        self.assertEqual(inner["_worker.js"][0]["Content-Type"], "application/javascript+module")
        self.assertIn(b"export default", inner["_worker.js"][1])
        # pages know the API; the existing comment was copied into D1
        slug = publishing.read_state(self.proj)["slug"]
        root = publishing.cache_root(self.cfg)
        with open(os.path.join(root, slug, "data", "reviews.js"), encoding="utf-8") as f:
            self.assertIn('window.GHDE_LIVE = {"api": "/api/reviews/%s"}' % slug, f.read())
        self.assertEqual([x["text"] for x in self.cf.sql("SELECT text FROM comments WHERE slug = ?", [slug])], ["公開前のコメント"])
        # second publish: no new database, no new binding
        self.publish()
        self.assertEqual(len(self.cf.databases), 1)
        self.assertEqual(len(self.cf.patches), 1)

    def test_publisher_without_d1_permission_still_publishes(self):
        self.cf.d1_allowed = False
        r = self.publish()
        self.assertEqual(r["status"], "done", r)
        self.assertFalse(r["live"])
        self.assertIn("D1", r["live_error"])
        self.assertNotIn("_worker.bundle", self.cf.deployments[-1])
        slug = publishing.read_state(self.proj)["slug"]
        with open(os.path.join(publishing.cache_root(self.cfg), slug, "data", "reviews.js"), encoding="utf-8") as f:
            self.assertNotIn("GHDE_LIVE", f.read())
        self.assertIsNone(reviews_cloud.connect(self.cfg, self.proj))

    def test_run_progress_reaches_the_status_page(self):
        self.assertFalse(reviews_cloud.push_status(self.cfg, {"done": 1}, api=self.cf.url))  # no site yet
        self.publish()
        root = publishing.cache_root(self.cfg)
        with open(os.path.join(root, "status.html"), encoding="utf-8") as f:
            self.assertIn("api/status", f.read())
        with open(os.path.join(root, "index.html"), encoding="utf-8") as f:
            self.assertIn('href="status.html"', f.read())
        run = {"status": "running", "label": "生成", "project_name": "屋根A", "done": 3, "total": 10, "eta": 1.5e9,
               "project": "C:/out/屋根A", "url": "http://127.0.0.1:5000/p/x/"}
        self.assertTrue(reviews_cloud.push_status(self.cfg, run, api=self.cf.url))
        self.assertTrue(reviews_cloud.push_status(self.cfg, dict(run, done=4), api=self.cf.url))  # upsert
        rows = self.cf.sql("SELECT data FROM status")
        self.assertEqual(len(rows), 1)
        data = json.loads(rows[0]["data"])
        self.assertEqual(data["done"], 4)
        self.assertNotIn("project", data)   # local paths and 127.0.0.1 links stay home
        self.assertNotIn("url", data)
        reviews_cloud.push_status(self.cfg, dict(run, status="error", error=r"C:\Users\x\secret.gh: 失敗", message="m"),
                                  api=self.cf.url)
        data = json.loads(self.cf.sql("SELECT data FROM status")[0]["data"])
        self.assertEqual(data["status"], "error")
        self.assertNotIn("error", data)     # free text can carry local paths
        self.assertNotIn("message", data)

    def test_old_ratings_table_gets_edit_key(self):
        d1 = reviews_cloud.D1(ACCOUNT, TOKEN, "db-x", api=self.cf.url)
        self.cf.sql("CREATE TABLE ratings (slug TEXT NOT NULL, model TEXT NOT NULL, criterion TEXT NOT NULL, "
                    "author TEXT NOT NULL, score INTEGER NOT NULL, updated TEXT, PRIMARY KEY (slug, model, criterion, author))")
        reviews_cloud.setup_schema(d1)
        reviews_cloud.setup_schema(d1)      # twice: no duplicate column
        self.assertIn("edit_key", [c["name"] for c in self.cf.sql("PRAGMA table_info(ratings)")])

    def test_two_way_sync(self):
        self.publish()
        d1, slug = reviews_cloud.connect(self.cfg, self.proj, api=self.cf.url)
        # local -> site
        mine = reviews.put_comment(self.proj, {"model": "M000001", "text": "ローカル", "author": "A"})
        reviews.put_rating(self.proj, {"model": "M000001", "criterion": "design", "author": "A", "score": 4})
        reviews_cloud.sync(self.proj, d1, slug)
        self.assertEqual(self.cf.sql("SELECT text FROM comments WHERE id = ?", [mine["id"]])[0]["text"], "ローカル")
        self.assertEqual(self.cf.sql("SELECT score FROM ratings WHERE author = 'A'")[0]["score"], 4)
        # site -> local (as the worker writes it: UTC "Z" times)
        self.cf.sql("INSERT INTO comments (id, slug, model, target, criterion, text, author, email, created, updated, resolved, deleted, edit_key) "
                    "VALUES ('w1', ?, 'M000002', '{\"kind\":\"pin\",\"view\":\"iso\",\"x\":0.5,\"y\":0.25}', 'design', '公開ページ', 'B', '', "
                    "'2030-01-01T00:00:00Z', '2030-01-01T00:00:00Z', 0, 0, 'k')", [slug])
        self.cf.sql("INSERT INTO ratings VALUES (?, 'M000002', 'design', 'B', 2, '2030-01-01T00:00:00Z', 'k')", [slug])
        doc = reviews_cloud.sync(self.proj, d1, slug)
        w1 = next(c for c in doc["comments"] if c["id"] == "w1")
        self.assertEqual((w1["text"], w1["target"]["kind"], w1["criterion"]), ("公開ページ", "pin", "design"))
        self.assertIn({"model": "M000002", "criterion": "design", "author": "B", "score": 2, "updated": "2030-01-01T00:00:00Z"}, doc["ratings"])
        # deleted on the site -> gone locally
        self.cf.sql("UPDATE comments SET deleted = 1, updated = '2031-01-01T00:00:00Z' WHERE id = 'w1'")
        doc = reviews_cloud.sync(self.proj, d1, slug)
        self.assertNotIn("w1", [c["id"] for c in doc["comments"]])
        # edited locally (newer) -> site gets the edit
        reviews.put_comment(self.proj, {"id": mine["id"], "text": "ローカル（修正）", "resolved": True})
        reviews_cloud.sync(self.proj, d1, slug)
        row = self.cf.sql("SELECT text, resolved FROM comments WHERE id = ?", [mine["id"]])[0]
        self.assertEqual((row["text"], row["resolved"]), ("ローカル（修正）", 1))
        # a rating cleared on the site disappears locally
        self.cf.sql("UPDATE ratings SET score = 0, updated = '2032-01-01T00:00:00Z' WHERE author = 'B'")
        doc = reviews_cloud.sync(self.proj, d1, slug)
        self.assertNotIn("B", [r["author"] for r in doc["ratings"]])
        # a comment id from another project's site is never written over (F5),
        # nor a visitor's own rating (keyed, as the worker writes it) (F10)
        self.cf.sql("INSERT INTO comments (id, slug, model, target, criterion, text, author, email, created, updated, resolved, deleted, edit_key) "
                    "VALUES ('other1', 'another-site', 'M000001', '{}', NULL, '他のサイト', 'C', '', '2030-01-01T00:00:00Z', "
                    "'2030-01-01T00:00:00Z', 0, 0, 'k')")
        self.cf.sql("INSERT INTO ratings VALUES (?, 'M000001', 'design', 'D', 5, '2030-01-01T00:00:00Z', 'k')", [slug])
        reviews_cloud.push_comment(d1, slug, {"id": "other1", "model": "M000001", "text": "上書き", "author": "C"})
        reviews_cloud.push_rating(d1, slug, {"model": "M000001", "criterion": "design", "author": "D", "score": 1,
                                             "updated": "2040-01-01T00:00:00Z"})
        self.assertEqual(self.cf.sql("SELECT text, slug FROM comments WHERE id = 'other1'")[0]["text"], "他のサイト")
        self.assertEqual(self.cf.sql("SELECT score FROM ratings WHERE author = 'D'")[0]["score"], 5)
        self.cf.sql("DELETE FROM comments WHERE id = 'other1'")
        self.cf.sql("DELETE FROM ratings WHERE author = 'D'")
        # idempotent
        before = json.dumps(reviews.load(self.proj), sort_keys=True)
        reviews_cloud.sync(self.proj, d1, slug)
        self.assertEqual(json.dumps(reviews.load(self.proj), sort_keys=True), before)

    def test_local_web_ui_shares_live(self):
        self.publish()
        slug = publishing.read_state(self.proj)["slug"]
        c = create_app(self.cfg, client=self.bridge, cloud_api=self.cf.url).test_client()
        pid = os.path.basename(self.proj)
        url = "/api/p/%s/reviews" % pid
        d = c.get(url).get_json()
        self.assertTrue(d["live"])
        self.assertIsNone(d["cloud_error"])
        r = c.post(url + "/comment", json={"model": "M000001", "text": "共有", "author": "A",
                                           "target": {"kind": "image", "view": "iso"}}).get_json()
        self.assertTrue(r["ok"], r)
        cid = r["result"]["id"]
        self.assertEqual(self.cf.sql("SELECT text FROM comments WHERE id = ?", [cid])[0]["text"], "共有")
        c.post(url + "/rating", json={"model": "M000001", "criterion": "design", "author": "A", "score": 5})
        c.post(url + "/rating", json={"model": "M000001", "criterion": "design", "author": "A", "score": 0})
        self.assertEqual(self.cf.sql("SELECT score FROM ratings WHERE author = 'A'")[0]["score"], 0)   # tombstone
        c.post(url + "/comment", json={"id": cid, "delete": True})
        self.assertEqual(self.cf.sql("SELECT deleted FROM comments WHERE id = ?", [cid])[0]["deleted"], 1)
        # a visitor's comment shows up on the next load of the local UI
        self.cf.sql("INSERT INTO comments (id, slug, model, target, criterion, text, author, email, created, updated, resolved, deleted, edit_key) "
                    "VALUES ('v1', ?, 'M000002', '{\"kind\":\"model\"}', '', '来場者', 'C', '', '2030-01-01T00:00:00Z', '2030-01-01T00:00:00Z', 0, 0, '')", [slug])
        d = c.get(url).get_json()
        self.assertEqual([x["text"] for x in d["comments"]], ["来場者"])
        self.assertIsNone(d["comments"][0]["criterion"])
        # the list page renders
        html = c.get("/p/%s/comments" % pid).get_data(as_text=True)
        self.assertIn("GHDE_MODELS", html)
        self.assertIn("review.js", html)

    def test_sync_failure_keeps_local_change(self):
        self.publish()
        c = create_app(self.cfg, client=self.bridge, cloud_api="http://127.0.0.1:9/client/v4").test_client()  # unreachable
        url = "/api/p/%s/reviews" % os.path.basename(self.proj)
        r = c.post(url + "/comment", json={"model": "M000001", "text": "オフライン", "author": "A"}).get_json()
        self.assertTrue(r["ok"])
        self.assertTrue(r["cloud_error"])
        self.assertEqual(reviews.load(self.proj)["comments"][0]["text"], "オフライン")
        self.assertTrue(c.get(url).get_json()["cloud_error"])


if __name__ == "__main__":
    unittest.main()
