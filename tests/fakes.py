"""In-memory stand-in for the Rhino Bridge so generator / web can be tested without Rhino."""
import os
import struct
import zlib

from common import glb
from common.bridge_client import BridgeError

# a unit cube (Rhino Z-up coordinates) used as the fake "GH preview" mesh
CUBE_POS = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1]
CUBE_IDX = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7]

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_fixture.json")

# 1x1 grey PNG
_PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
        + struct.pack(">I", zlib.crc32(b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)))
        + struct.pack(">I", 10) + b"IDAT" + zlib.compress(b"\x00\x80")[:10].ljust(10, b"\x00")
        + struct.pack(">I", 0) + struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND")))


class FakeBridge:
    def __init__(self, cfg, fail_on_apply=None, fail_capture_views=()):
        self.sliders = {p["guid"]: {"guid": p["guid"], "nickname": "Number Slider", "min": 1.0,
                                    "max": 100.0, "value": 10.0, "decimals": 0, "type": "Integer"}
                        for p in cfg["seed_params"]}
        self.sliders["other"] = {"guid": "other", "nickname": "Number Slider", "min": 0.0, "max": 5000.0,
                                 "value": 1200.0, "decimals": 3, "type": "Float"}
        self.capture_opts = None
        self.calls = []
        self.fail_on_apply = fail_on_apply or set()
        self.fail_capture_views = set(fail_capture_views)
        self.view = None

    generating = None  # project folder reported as "being generated"
    down = False       # simulate an unreachable bridge

    def status(self, timeout=5):
        if self.down:
            raise BridgeError("down")
        return {"ok": True, "gh_document": {"file_path": "fake.gh"}, "generating": self.generating}

    def params(self):
        return {"ok": True, "sliders": list(self.sliders.values())}

    @staticmethod
    def metric_value(sliders, spec):
        """Deterministic stand-in for a GH output: sum of slider values times the spec's 'k'."""
        v = sum(s["value"] for s in sliders.values()) * spec.get("k", 1) * float(spec.get("scale") or 1)
        if spec.get("agg") == "values":
            return [[0.0, 0.0, v], [500.0, 0.0, 2 * v]] if spec.get("points") else [v, 2 * v, float("nan")]
        return v

    def apply(self, values, metrics=None):
        self.calls.append(("apply", dict(values)))
        if tuple(sorted(values.values())) in self.fail_on_apply:
            raise BridgeError("simulated solve failure")
        missing = []
        for g, v in values.items():
            if g in self.sliders:
                self.sliders[g]["value"] = float(v)
            else:
                missing.append(g)
        res = {"ok": True, "sliders": [dict(s) for s in self.sliders.values()], "missing": missing,
               "clamped": [], "gh_errors": [], "solve_sec": 0.01, "bbox": [[30000, -100000, -450], [96000, -9000, 12000]],
               "gh_document": "fake.gh"}
        if metrics:
            res["metrics"] = {m["name"]: self.metric_value(self.sliders, m) for m in metrics}
            res["metric_errors"] = {}
        return res

    def compute_metrics(self, project_dir, metrics=True, meshes=False):
        self.calls.append(("compute_metrics", project_dir, metrics, meshes))
        return {"ok": True, "project": project_dir}

    def capture(self, out_dir, views=None, **opts):
        self.calls.append(("capture", out_dir, list(views)))
        self.capture_opts = opts
        ext = opts.get("format", "png")
        files, errors = {}, {}
        for v in views:
            if v in self.fail_capture_views:
                errors[v] = "simulated capture failure"
                continue
            p = os.path.join(out_dir, v + "." + ext)
            with open(p, "wb") as f:
                f.write(_PNG)
            files[v] = p
        if not files:
            raise BridgeError("all views failed")
        res = {"ok": True, "files": files, "errors": errors}
        if opts.get("mesh"):
            p = os.path.join(out_dir, "model.glb")
            res["mesh_stats"] = self.export_mesh(p, opts["mesh"].get("max_faces"), opts["mesh"].get("origin"),
                                                 opts["mesh"].get("sources"))
            files["mesh"] = p
        return res

    def export_mesh(self, path, max_faces=None, origin=None, sources=None):
        self.calls.append(("export_mesh", path, max_faces, origin, sources))
        names = [s.get("label") for s in sources] if sources else ["model"]
        size = glb.write_glb(path, meshes=[{"name": n, "positions": CUBE_POS, "indices": CUBE_IDX} for n in names],
                             origin=tuple(origin or (0, 0, 0)))
        return {"ok": True, "faces": 12 * len(names), "vertices": 8 * len(names), "bytes": size, "origin": origin,
                "parts": names}

    def scope(self, keep, preview=False):
        self.calls.append(("scope", None if keep is None else sorted(keep), preview))
        return {"ok": True, "objects": 10, "locked": 0 if keep is None else 6, "total_ms": 20000, "kept_ms": 2000}

    def export_context(self, path, origin, margin=None):
        self.calls.append(("export_context", path, origin))
        size = glb.write_glb(path, lines=[{"name": "site", "positions": [0, 0, 0, 10, 0, 0], "indices": [0, 1]}],
                             origin=tuple(origin))
        return {"ok": True, "segments": 1, "faces": 0, "bytes": size}

    def restore(self, values, view, view_def=None):
        res = self.apply(values)
        self.view = view
        self.view_def = view_def
        res["view"] = {"viewport": "Perspective", "view": view}
        return res
