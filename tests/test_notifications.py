import json
import os
import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import notifications  # noqa: E402

RESULT = {"project_name": "屋根A", "status": "done", "ok": 9, "failed": 1, "planned": 10, "elapsed": 125,
          "url": "http://127.0.0.1:5000/p/x/", "folder": r"C:\out\屋根A_20261025_120000"}


class SummaryTests(unittest.TestCase):
    def test_done(self):
        title, msg = notifications.summary(RESULT)
        self.assertIn("生成完了", title)
        self.assertIn("屋根A", msg)
        self.assertIn("成功 9 / 失敗 1（予定 10）", msg)
        self.assertIn("所要 2:05", msg)
        self.assertIn(RESULT["url"], msg)

    def test_stopped_and_error(self):
        self.assertIn("停止", notifications.summary(dict(RESULT, status="stopped"))[0])
        title, msg = notifications.summary(dict(RESULT, status="error", error="Bridge に接続できません"))
        self.assertIn("エラー", title)
        self.assertIn("Bridge に接続できません", msg)

    def test_settings_defaults(self):
        s = notifications.settings({})
        self.assertEqual((s["rhino_popup"], s["windows"], s["sound"], s["webhook_kind"]), (True, True, True, "none"))
        self.assertEqual(notifications.settings({"notify": {"sound": False}})["sound"], False)


class RequestTests(unittest.TestCase):
    def body(self, kind, url="https://example.com/hook"):
        title, msg = notifications.summary(RESULT)
        return notifications.build_request(kind, url, title, msg, RESULT)

    def test_discord_slack_json(self):
        self.assertIn("生成完了", json.loads(self.body("discord")[1])["content"])
        self.assertIn("生成完了", json.loads(self.body("slack")[1])["text"])
        j = json.loads(self.body("json")[1])
        self.assertEqual((j["project"], j["ok"], j["failed"], j["status"]), ("屋根A", 9, 1, "done"))

    def test_ntfy(self):
        url, data, headers = self.body("ntfy", "https://ntfy.sh/my-topic")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertIn("生成完了", q["title"][0])
        self.assertEqual(q["click"][0], RESULT["url"])
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        self.assertIn("屋根A", data.decode("utf-8"))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            self.body("discord", "ftp://x")
        with self.assertRaises(ValueError):
            self.body("none")


class SendTests(unittest.TestCase):
    def test_send_webhook_posts_json(self):
        received = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers["Content-Length"])
                received.append((self.path, self.headers["Content-Type"], self.rfile.read(n)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        title, msg = notifications.summary(RESULT)
        status = notifications.send_webhook("json", "http://127.0.0.1:%d/hook" % srv.server_port, title, msg, RESULT)
        srv.server_close()
        self.assertEqual(status, 204)
        path, ctype, data = received[0]
        self.assertEqual(path, "/hook")
        self.assertTrue(ctype.startswith("application/json"))
        self.assertEqual(json.loads(data)["project"], "屋根A")

    def test_unreachable_raises(self):
        with self.assertRaises(Exception):
            notifications.send_webhook("json", "http://127.0.0.1:9/none", "t", "m", timeout=2)


if __name__ == "__main__":
    unittest.main()


class RunStatusTests(unittest.TestCase):
    def test_speed_and_eta(self):
        st = notifications.run_status({"label": "生成"}, 1000.0, 12, 50, now=1100.0)
        self.assertAlmostEqual(st["sec_per_model"], 100 / 12)
        self.assertAlmostEqual(st["remaining"], 100 / 12 * 38)
        self.assertAlmostEqual(st["eta"], 1100 + 100 / 12 * 38)
        self.assertEqual(st["label"], "生成")
        self.assertIn("12 / 50（24%）  8.3 秒/モデル  残り 5:16（", notifications.progress_text(st))

    def test_no_speed_before_the_first_model(self):
        st = notifications.run_status({}, 1000.0, 0, 50, now=1005.0)
        self.assertNotIn("eta", st)
        self.assertEqual(notifications.progress_text(st), "0 / 50（0%）")
