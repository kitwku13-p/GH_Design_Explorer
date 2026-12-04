"""Lightweight meshes of the Grasshopper preview (no baking) for the browser 3D viewer.

model.glb   : the GH geometry chosen in the panel ("sources", one part each) - or,
              when none is chosen, everything the GH canvas currently previews -
              meshed and reduced to at most `max_faces` triangles in total.
context.glb : Rhino document objects around the model (curves as lines,
              surfaces/meshes as a coarse mesh) - written once per project.
Must run on the Rhino UI thread.
"""
import Rhino
from Rhino.Geometry import Brep, BoundingBox, Extrusion, Mesh, MeshingParameters, SubD, Surface

from common import glb


class MeshError(Exception):
    pass


def _preview_params(obj):
    from Grasshopper.Kernel import IGH_Component, IGH_Param, IGH_PreviewObject
    if not isinstance(obj, IGH_PreviewObject) or obj.Hidden or not obj.IsPreviewCapable:
        return []
    if isinstance(obj, IGH_Param):
        return [obj]
    if isinstance(obj, IGH_Component):
        if obj.Name == "Custom Preview":  # draws its *input* geometry
            return [p for p in obj.Params.Input if p.Name == "Geometry"]
        return list(obj.Params.Output)
    return []


MESHABLE = (Brep, Mesh, Extrusion, Surface, SubD)


def _geometry_of(param):
    out = []
    for goo in param.VolatileData.AllData(True):
        if goo is None:
            continue
        try:
            g = goo.ScriptVariable()
        except Exception:
            continue
        if isinstance(g, MESHABLE):
            out.append(g)
    return out


def _first_is_geometry(param):
    for goo in param.VolatileData.AllData(True):
        if goo is None:
            continue
        try:
            return isinstance(goo.ScriptVariable(), MESHABLE)
        except Exception:
            return False
    return False


def _source_params(obj):
    """(io, name, param) candidates of an object: outputs, or Custom Preview's Geometry input."""
    from Grasshopper.Kernel import IGH_Component, IGH_Param
    if isinstance(obj, IGH_Param):
        return [("out", "", obj)]
    if isinstance(obj, IGH_Component):
        if obj.Name == "Custom Preview":
            return [("in", p.Name, p) for p in obj.Params.Input if p.Name == "Geometry"]
        return [("out", p.Name, p) for p in obj.Params.Output]
    return []


def list_geometry_sources(gh_doc):
    """Every GH output (or Custom Preview input) that currently carries meshable geometry."""
    from Grasshopper.Kernel import IGH_PreviewObject
    out = []
    for o in gh_doc.Objects:
        previewed = isinstance(o, IGH_PreviewObject) and not o.Hidden and o.IsPreviewCapable
        for io, name, p in _source_params(o):
            try:
                if not _first_is_geometry(p):
                    continue
                geoms = _geometry_of(p)
            except Exception:
                continue
            if not geoms:
                continue
            kinds = {}
            for g in geoms:
                kinds[type(g).__name__] = kinds.get(type(g).__name__, 0) + 1
            out.append({"guid": str(o.InstanceGuid), "object": o.Name, "nickname": o.NickName, "io": io,
                        "param": name, "count": len(geoms), "kinds": kinds, "previewed": bool(previewed),
                        "x": float(o.Attributes.Pivot.X), "y": float(o.Attributes.Pivot.Y)})
    return out


def source_geometry(gh_doc, spec):
    import System
    obj = gh_doc.FindObject(System.Guid(spec["guid"]), True)
    if obj is None:
        raise MeshError("形状のコンポーネントが見つかりません: %s" % (spec.get("label") or spec["guid"]))
    match = [p for io, n, p in _source_params(obj) if io == spec.get("io", "out") and n == spec.get("param", "")]
    if not match:
        raise MeshError("出力 '%s' が見つかりません" % spec.get("param"))
    return _geometry_of(match[0])


def preview_geometry(gh_doc):
    geoms = []
    for o in gh_doc.Objects:
        for p in _preview_params(o):
            for goo in p.VolatileData.AllData(True):
                if goo is None:
                    continue
                try:
                    g = goo.ScriptVariable()
                except Exception:
                    continue
                if isinstance(g, Rhino.Geometry.GeometryBase):
                    geoms.append(g)
    return geoms


def _to_meshes(g, mp):
    if isinstance(g, Mesh):
        return [g.DuplicateMesh()]
    if isinstance(g, Extrusion):
        g = g.ToBrep()
    elif isinstance(g, Surface):
        g = Brep.CreateFromSurface(g)
    elif isinstance(g, SubD):
        m = Mesh.CreateFromSubD(g, 1)
        return [m] if m else []
    if isinstance(g, Brep):
        return [m for m in (Mesh.CreateFromBrep(g, mp) or []) if m]
    return []


def merged_mesh(geoms, max_faces, quality="fast"):
    mp = MeshingParameters.FastRenderMesh if quality == "fast" else MeshingParameters.Default
    out = Mesh()
    for g in geoms:
        for m in _to_meshes(g, mp):
            out.Append(m)
    if out.Faces.Count == 0:
        raise MeshError("プレビューにメッシュ化できる形状がありません")
    out.Faces.ConvertQuadsToTriangles()
    if max_faces and out.Faces.Count > max_faces:
        out.Reduce(int(max_faces), True, 5, False)  # allowDistortion, accuracy 1-10, normalizeSize
        out.Faces.ConvertQuadsToTriangles()
    out.Compact()
    out.Normals.ComputeNormals()
    return out


def _mesh_arrays(m):
    return list(m.Vertices.ToFloatArray()), list(m.Faces.ToIntArray(True)), list(m.Normals.ToFloatArray())


def project_origin(bbox, step=1000.0):
    """Shared origin for all meshes of a project: rounded XY centre, ground at min Z."""
    c = bbox.Center
    r = lambda v: round(v / step) * step
    return [r(c.X), r(c.Y), r(bbox.Min.Z)]


def export_model(gh_doc, path, max_faces=80000, origin=None, sources=None, color=(0.86, 0.87, 0.88, 1.0)):
    """Write model.glb. sources: [{guid, io, param, label}] chosen in the panel (one part each);
    empty / None = everything currently previewed on the GH canvas as one part."""
    if sources:
        groups, errors = [], {}
        for spec in sources:
            try:
                geoms = source_geometry(gh_doc, spec)
                if geoms:
                    groups.append((spec.get("label") or spec.get("param") or "形状", geoms))
            except Exception as e:  # a missing source must not drop the others
                errors[spec.get("label") or spec["guid"]] = str(e)
        if not groups:
            raise MeshError("選択した形状がありません: %s" % (errors or "空"))
    else:
        groups, errors = [("model", preview_geometry(gh_doc))], {}
    # mesh each part, then share the face budget in proportion to the parts' sizes
    parts = [(name, merged_mesh(geoms, 0)) for name, geoms in groups]
    total = sum(m.Faces.Count for _, m in parts)
    if max_faces and total > max_faces:
        for name, m in parts:
            target = max(200, int(max_faces * m.Faces.Count / float(total)))
            if m.Faces.Count > target:
                m.Reduce(target, True, 5, False)
                m.Faces.ConvertQuadsToTriangles()
                m.Compact()
                m.Normals.ComputeNormals()
    if origin is None:
        bb = BoundingBox.Empty
        for _, m in parts:
            bb.Union(m.GetBoundingBox(False))
        origin = project_origin(bb)
    meshes = []
    for name, m in parts:
        pos, idx, nrm = _mesh_arrays(m)
        meshes.append({"name": name, "positions": pos, "indices": idx, "normals": nrm, "color": color})
    size = glb.write_glb(path, meshes=meshes, origin=tuple(origin),
                         units=str(Rhino.RhinoDoc.ActiveDoc.ModelUnitSystem))
    return {"faces": sum(m.Faces.Count for _, m in parts), "vertices": sum(m.Vertices.Count for _, m in parts),
            "bytes": size, "origin": list(origin), "parts": [name for name, _ in parts], "errors": errors}


def export_context(rhino_doc, path, bbox, origin, margin=0.6, max_faces=60000):
    """Visible Rhino objects near the model: curves -> lines, breps/meshes -> one coarse mesh."""
    if not bbox.IsValid:
        raise MeshError("モデルの範囲が取得できません")
    grow = max(bbox.Diagonal.X, bbox.Diagonal.Y) * margin
    area = BoundingBox(bbox.Min.X - grow, bbox.Min.Y - grow, bbox.Min.Z - grow,
                       bbox.Max.X + grow, bbox.Max.Y + grow, bbox.Max.Z + grow)
    tol = max(rhino_doc.ModelAbsoluteTolerance * 20, 1e-6)
    settings = Rhino.DocObjects.ObjectEnumeratorSettings()
    settings.VisibleFilter = True
    settings.HiddenObjects = False
    line_pos, line_idx = [], []
    surf = Mesh()
    for ro in rhino_doc.Objects.GetObjectList(settings):
        g = ro.Geometry
        gb = g.GetBoundingBox(False)
        if not gb.IsValid or not BoundingBox.Intersection(gb, area).IsValid:
            continue
        if isinstance(g, Rhino.Geometry.Curve):
            pl = g.ToPolyline(tol, 0.1, 0, 0)  # (tolerance, angleTolerance, minimumLength, maximumLength)
            ok, poly = pl.TryGetPolyline() if pl else (False, None)
            if not ok:
                continue
            base = len(line_pos) // 3
            for p in poly:
                line_pos.extend((p.X, p.Y, p.Z))
            for i in range(poly.Count - 1):
                line_idx.extend((base + i, base + i + 1))
        else:
            for m in _to_meshes(g, MeshingParameters.FastRenderMesh):
                surf.Append(m)
    meshes = []
    if surf.Faces.Count:
        surf.Faces.ConvertQuadsToTriangles()
        if surf.Faces.Count > max_faces:
            surf.Reduce(int(max_faces), True, 3, False)
            surf.Faces.ConvertQuadsToTriangles()
        surf.Normals.ComputeNormals()
        pos, idx, nrm = _mesh_arrays(surf)
        meshes.append({"name": "context-surfaces", "positions": pos, "indices": idx, "normals": nrm,
                       "color": (0.93, 0.93, 0.92, 1.0)})
    lines = [{"name": "context-lines", "positions": line_pos, "indices": line_idx,
              "color": (0.25, 0.26, 0.28, 1.0)}] if line_idx else []
    if not meshes and not lines:
        raise MeshError("モデルの周辺に表示できる Rhino オブジェクトがありません")
    size = glb.write_glb(path, meshes=meshes, lines=lines, origin=tuple(origin),
                         units=str(rhino_doc.ModelUnitSystem))
    return {"segments": len(line_idx) // 2, "faces": surf.Faces.Count, "bytes": size}
