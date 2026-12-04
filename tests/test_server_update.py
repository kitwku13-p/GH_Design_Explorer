"""A web server started before a code update shows a restart page instead of failing (500)."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config import load_config  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import app as webapp  # noqa: E402


class OutdatedServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        os.makedirs(self.cfg["data_dir"])
        self.restarts = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_restart_page_after_code_update(self):
        with mock.patch.object(webapp, "_code_stamp", return_value=100.0):
            app = webapp.create_app(self.cfg, client=FakeBridge(self.cfg), restarter=lambda: self.restarts.append(1))
        c = app.test_client()
        with mock.patch.object(webapp, "_code_stamp", return_value=100.0):
            self.assertEqual(c.get("/").status_code, 200)
        with mock.patch.object(webapp, "_code_stamp", return_value=200.0):   # code changed on disk
            r = c.get("/")
            self.assertEqual(r.status_code, 503)
            self.assertIn("再起動", r.get_data(as_text=True))
            self.assertEqual(c.get("/static/style.css").status_code, 200)   # assets / APIs still served
            self.assertEqual(c.get("/api/projects").status_code, 200)
            self.assertEqual(c.post("/api/server/restart", data="x").status_code, 403)
            self.assertTrue(c.post("/api/server/restart", json={}).get_json()["ok"])
        self.assertEqual(self.restarts, [1])

    def test_no_restarter_in_tests(self):
        c = webapp.create_app(self.cfg, client=FakeBridge(self.cfg)).test_client()
        self.assertEqual(c.post("/api/server/restart", json={}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
