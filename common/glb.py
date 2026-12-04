"""Minimal glTF 2.0 binary (.glb) writer / reader - no dependencies, works in Rhino's CPython 3.9.

Input coordinates are Rhino's Z-up model space. They are stored relative to
`origin` (keeps float32 precision for large site coordinates) and converted
to glTF's Y-up: (x, y, z) -> (x, z, -y). The origin and units are kept in
asset.extras so the file can be placed back in model space.
"""
import json
import struct
from array import array

GLB_MAGIC = 0x46546C67  # "glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
FLOAT, UINT = 5126, 5125
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
MODE_LINES, MODE_TRIANGLES = 1, 4


def _to_y_up(flat_xyz, origin):
    ox, oy, oz = origin
    out = array("f", bytes(4 * len(flat_xyz)))
    out[0::3] = array("f", [v - ox for v in flat_xyz[0::3]])
    out[1::3] = array("f", [v - oz for v in flat_xyz[2::3]])
    out[2::3] = array("f", [-(v - oy) for v in flat_xyz[1::3]])
    return out


def _normals_y_up(flat_xyz):
    out = array("f", bytes(4 * len(flat_xyz)))
    out[0::3] = array("f", flat_xyz[0::3])
    out[1::3] = array("f", flat_xyz[2::3])
    out[2::3] = array("f", [-v for v in flat_xyz[1::3]])
    return out


def _bounds(pos):
    xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
    return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]


def build_glb(meshes=(), lines=(), origin=(0.0, 0.0, 0.0), units="Millimeters", extras=None):
    """meshes: [{name, positions(flat xyz), indices(flat tri), normals?(flat xyz), color?(rgba 0-1)}]
    lines : [{name, positions(flat xyz), indices(flat pairs), color?}]
    Returns the .glb bytes."""
    bin_parts, views, accessors, gl_meshes, nodes, materials = [], [], [], [], [], []
    offset = [0]

    def add_view(data, target):
        raw = data.tobytes()
        pad = (-len(raw)) % 4
        bin_parts.append(raw + b"\x00" * pad)
        views.append({"buffer": 0, "byteOffset": offset[0], "byteLength": len(raw), "target": target})
        offset[0] += len(raw) + pad
        return len(views) - 1

    def add_accessor(view, ctype, count, kind, mn=None, mx=None):
        acc = {"bufferView": view, "componentType": ctype, "count": count, "type": kind}
        if mn is not None:
            acc["min"], acc["max"] = mn, mx
        accessors.append(acc)
        return len(accessors) - 1

    def material(color, unlit=False):
        m = {"pbrMetallicRoughness": {"baseColorFactor": list(color), "metallicFactor": 0.0, "roughnessFactor": 0.85},
             "doubleSided": True}
        materials.append(m)
        return len(materials) - 1

    for item, mode in [(m, MODE_TRIANGLES) for m in meshes] + [(l, MODE_LINES) for l in lines]:
        pos = _to_y_up(item["positions"], origin)
        if not len(pos) or not len(item["indices"]):
            continue
        mn, mx = _bounds(pos)
        attrs = {"POSITION": add_accessor(add_view(pos, ARRAY_BUFFER), FLOAT, len(pos) // 3, "VEC3", mn, mx)}
        if mode == MODE_TRIANGLES and item.get("normals") is not None and len(item["normals"]) == len(pos):
            nrm = _normals_y_up(item["normals"])
            attrs["NORMAL"] = add_accessor(add_view(nrm, ARRAY_BUFFER), FLOAT, len(nrm) // 3, "VEC3")
        idx = array("I", item["indices"])
        prim = {"attributes": attrs, "mode": mode,
                "indices": add_accessor(add_view(idx, ELEMENT_ARRAY_BUFFER), UINT, len(idx), "SCALAR"),
                "material": material(item.get("color") or ((0.82, 0.83, 0.85, 1.0) if mode == MODE_TRIANGLES
                                                           else (0.1, 0.1, 0.12, 1.0)))}
        gl_meshes.append({"name": item.get("name", ""), "primitives": [prim]})
        nodes.append({"name": item.get("name", ""), "mesh": len(gl_meshes) - 1})

    binary = b"".join(bin_parts)
    doc = {"asset": {"version": "2.0", "generator": "GH Design Explorer",
                     "extras": dict({"origin": list(origin), "units": units, "up": "Z (Rhino) -> Y"}, **(extras or {}))},
           "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}], "nodes": nodes, "meshes": gl_meshes,
           "materials": materials, "accessors": accessors, "bufferViews": views,
           "buffers": [{"byteLength": len(binary)}]}
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((-len(js)) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    return (struct.pack("<III", GLB_MAGIC, 2, total) + struct.pack("<II", len(js), CHUNK_JSON) + js +
            struct.pack("<II", len(binary), CHUNK_BIN) + binary)


def write_glb(path, **kw):
    data = build_glb(**kw)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    import os
    os.replace(tmp, path)
    return len(data)


def read_glb(data):
    """Parse a .glb produced here (or any simple glb): returns (json dict, bin bytes)."""
    magic, version, total = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC or version != 2 or total != len(data):
        raise ValueError("not a glTF 2.0 binary")
    jlen, jtype = struct.unpack_from("<II", data, 12)
    if jtype != CHUNK_JSON:
        raise ValueError("first chunk is not JSON")
    doc = json.loads(data[20:20 + jlen].decode("utf-8"))
    pos = 20 + jlen
    binary = b""
    if pos < len(data):
        blen, btype = struct.unpack_from("<II", data, pos)
        if btype != CHUNK_BIN:
            raise ValueError("second chunk is not BIN")
        binary = data[pos + 8:pos + 8 + blen]
    return doc, binary
