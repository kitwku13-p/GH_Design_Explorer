"""Bridge HTTP API refuses browser (cross-site / DNS-rebinding) requests but serves BridgeClient."""
import http.client
import json
import os
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.bridge_client import BridgeClient  # noqa: E402

_RHINO = ("System", "Rhino", "Rhino.Geometry", "Grasshopper", "Grasshopper.Kernel", "Grasshopper.Kernel.Special")
with mock.patch.dict(sys.modules, {name: mock.MagicMock() for name in _RHINO}):
    from rhino_bridge import server  # noqa: E402


class BridgeBindTests(unittest.TestCase):
    def test_port_in_use_is_refused_and_restart_works(self):
        first = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)  # reuses, like v1.2
        port = first.server_address[1]
        try:
            with self.assertRaises(OSError):
                server.Server(("127.0.0.1", port), BaseHTTPRequestHandler)
        finally:
            first.server_close()
        a = server.Server(("127.0.0.1", port), BaseHTTPRequestHandler)
        threading.Thread(target=a.serve_forever, daemon=True).start()
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/x", headers={"Host": "127.0.0.1:%d" % port})
        c.getresponse().read()
        c.close()
        a.shutdown()
        a.server_close()
        server.Server(("127.0.0.1", port), BaseHTTPRequestHandler).server_close()  # rebind after use


class BridgeRequestGuardTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        names = ("status", "params", "apply", "capture", "set_view", "restore",
                 "compute_metrics", "export_mesh", "export_context", "scope")
        fake = types.SimpleNamespace(cfg={"bridge": {"host": "127.0.0.1"}}, log=mock.MagicMock(),
                                     **{n: (lambda n: lambda body: self.calls.append(n) or {})(n) for n in names})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(fake))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def req(self, method, path, body=None, **headers):
        headers.setdefault("Host", "127.0.0.1:%d" % self.port)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request(method, path, body=body, headers=headers)
            return c.getresponse().status
        finally:
            c.close()

    def test_bridge_client_still_works(self):
        client = BridgeClient("127.0.0.1", self.port, timeout=5)
        self.assertTrue(client.status()["ok"])
        self.assertTrue(client.capture("out", ["front"])["ok"])
        self.assertEqual(self.req("GET", "/status", Host="localhost:%d" % self.port), 200)
        self.assertEqual(self.calls, ["status", "capture", "status"])

    def test_cross_site_requests_rejected(self):
        body = json.dumps({"out_dir": "C:\\Users\\Public", "path": "C:\\x.glb"})
        self.assertEqual(self.req("POST", "/capture", body, **{"Content-Type": "text/plain"}), 403)
        self.assertEqual(self.req("POST", "/export_mesh", body), 403)  # no Content-Type
        self.assertEqual(self.req("POST", "/capture", body, **{"Content-Type": "application/json",
                                                              "Origin": "https://evil.example"}), 403)
        self.assertEqual(self.req("POST", "/shutdown", "", **{"Content-Type": "text/plain"}), 403)
        self.assertEqual(self.req("POST", "/shutdown", "", Origin="null",
                                  **{"Content-Type": "application/json"}), 403)
        # DNS rebinding: the attacker's host name reaches 127.0.0.1 but the Host header gives it away
        self.assertEqual(self.req("GET", "/params", Host="evil.example:%d" % self.port), 403)
        self.assertEqual(self.req("POST", "/apply", "{}", Host="evil.example:%d" % self.port,
                                  **{"Content-Type": "application/json"}), 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
