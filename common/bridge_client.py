"""HTTP client for the Rhino Capture & Bridge (standard library only)."""
import json
import urllib.error
import urllib.request


class BridgeError(Exception):
    pass


class BridgeClient:
    def __init__(self, host="127.0.0.1", port=8710, timeout=300):
        self.base = "http://%s:%d" % (host, port)
        self.timeout = timeout

    @classmethod
    def from_config(cls, cfg):
        b = cfg["bridge"]
        return cls(b["host"], b["port"], timeout=b.get("ui_timeout_sec", 180) + 30)

    def _call(self, method, path, body=None, timeout=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                payload = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise BridgeError("HTTP %d %s" % (e.code, path))
        except (urllib.error.URLError, OSError) as e:
            raise BridgeError("Bridge に接続できません (%s): %s" % (self.base, e))
        if not payload.get("ok"):
            raise BridgeError(payload.get("error") or "bridge error at %s" % path)
        return payload

    def status(self, timeout=5):
        return self._call("GET", "/status", timeout=timeout)

    def params(self):
        return self._call("GET", "/params")

    def apply(self, values, metrics=None):
        return self._call("POST", "/apply", {"values": values, "metrics": metrics})

    def compute_metrics(self, project_dir, metrics=True, meshes=False):
        return self._call("POST", "/compute_metrics", {"project": project_dir, "metrics": metrics,
                                                       "meshes": meshes}, timeout=15)

    def export_mesh(self, path, max_faces=None, origin=None, sources=None):
        return self._call("POST", "/export_mesh", {"path": path, "max_faces": max_faces, "origin": origin,
                                                   "sources": sources})

    def export_context(self, path, origin, margin=None):
        return self._call("POST", "/export_context", {"path": path, "origin": origin, "margin": margin})

    def scope(self, keep, preview=False):
        """Solve only what the GH guids in keep (+ the previewed objects) need; keep None: everything again."""
        return self._call("POST", "/scope", {"keep": keep, "preview": preview})

    def capture(self, out_dir, views=None, **opts):
        """opts: view_defs, width, height, format, display_mode, margin, view (override config)."""
        body = {"out_dir": out_dir, "views": views}
        body.update(opts)
        return self._call("POST", "/capture", body)

    def set_view(self, view, view_def=None):
        return self._call("POST", "/set_view", {"view": view, "view_def": view_def})

    def restore(self, values, view, view_def=None):
        return self._call("POST", "/restore", {"values": values, "view": view, "view_def": view_def})
