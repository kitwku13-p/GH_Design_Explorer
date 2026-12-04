"""Grasshopper Generation Engine - in-Rhino part.

Reads / writes Number Slider values of the existing definition and runs a
synchronous solution. The definition itself is never modified structurally
and never saved. All functions must be called on the Rhino UI thread.

Verified APIs (Rhino 8.35 / GH 1.0.0008):
  GH_NumberSlider.SetSliderValue(Decimal) -> expires without solving;
  GH_Document.NewSolution(False)         -> one synchronous solve.
  (Setting Slider.Value directly triggers a solve per slider - avoid.)
"""
import os

import System
import Grasshopper
from Grasshopper.Kernel import GH_RuntimeMessageLevel, IGH_ActiveObject, IGH_PreviewObject
from Grasshopper.Kernel.Special import GH_NumberSlider


class GHError(Exception):
    pass


def _num(d):
    """System.Decimal -> float (Python float() rejects System.Decimal)."""
    return System.Decimal.ToDouble(d)  # Convert.ToDouble(d) can bind to ToSByte and overflow above 127


def find_document(name_hint=None):
    """Open GH document whose file name matches name_hint, else the active canvas doc."""
    server = Grasshopper.Instances.DocumentServer
    if server is None:
        raise GHError("Grasshopper がロードされていません (Rhino で Grasshopper を開いてください)")
    if name_hint:
        for d in server:
            if d.FilePath and os.path.basename(d.FilePath) == name_hint:
                return d
    canvas = Grasshopper.Instances.ActiveCanvas
    if canvas is not None and canvas.Document is not None:
        return canvas.Document
    raise GHError("対象の Grasshopper 定義が開かれていません")


def _targets(param, depth=0, seen=None):
    """Names of the inputs a slider feeds, following Relay chains ("Populate Geometry.Seed")."""
    seen = seen if seen is not None else set()
    out = []
    for r in param.Recipients:
        owner = r.Attributes.GetTopLevel.DocObject
        if owner is None or owner.InstanceGuid in seen:
            continue
        seen.add(owner.InstanceGuid)
        if owner.Name == "Relay" and depth < 20:
            out.extend(_targets(owner, depth + 1, seen))
        elif owner is r:  # floating parameter
            out.append(owner.Name)
        else:
            out.append("%s.%s" % (owner.Name, r.Name))
    return out


def selected_slider_guids(doc):
    return [str(o.InstanceGuid) for o in doc.SelectedObjects() if isinstance(o, GH_NumberSlider)]


def _slider_info(s):
    return {
        "targets": _targets(s),
        "guid": str(s.InstanceGuid),
        "nickname": s.NickName,
        "min": _num(s.Slider.Minimum),
        "max": _num(s.Slider.Maximum),
        "value": _num(s.Slider.Value),
        "decimals": int(s.Slider.DecimalPlaces),
        "type": str(s.Slider.Type),
        "x": float(s.Attributes.Pivot.X),
        "y": float(s.Attributes.Pivot.Y),
    }


def list_sliders(doc):
    return [_slider_info(o) for o in doc.Objects if isinstance(o, GH_NumberSlider)]


def fingerprint(doc):
    """Short hash of the definition's structure: component types + wires. Slider values do not count,
    so it changes when the program is edited (also unsaved) - the generation-time history keys on it."""
    import hashlib
    from Grasshopper.Kernel import IGH_Component, IGH_Param
    parts = []
    for o in doc.Objects:
        parts.append("o%s%s" % (o.ComponentGuid, o.InstanceGuid))
        params = list(o.Params.Input) if isinstance(o, IGH_Component) else [o] if isinstance(o, IGH_Param) else []
        parts.extend("w%s>%s" % (src.InstanceGuid, p.InstanceGuid) for p in params for src in p.Sources)
    return hashlib.sha1("\n".join(sorted(parts)).encode("utf-8")).hexdigest()[:12]


def doc_info(doc):
    return {
        "fingerprint": fingerprint(doc),
        "file_path": doc.FilePath,
        "enabled": bool(doc.Enabled),
        "modified": bool(doc.IsModified),
        "solution_state": str(doc.SolutionState),
        "object_count": doc.ObjectCount,
    }


def runtime_errors(doc):
    errs = []
    for o in doc.Objects:
        if isinstance(o, IGH_ActiveObject) and o.RuntimeMessageLevel == GH_RuntimeMessageLevel.Error:
            msgs = list(o.RuntimeMessages(GH_RuntimeMessageLevel.Error))
            errs.append({"guid": str(o.InstanceGuid), "name": o.Name, "messages": msgs[:3]})
    return errs


def set_values(doc, values, solve=True):
    """values: {guid: number}. Clamps to slider range. Returns report dict."""
    applied, missing, clamped = {}, [], []
    for guid, v in values.items():
        try:
            obj = doc.FindObject(System.Guid(guid), True)
        except Exception:
            obj = None
        if not isinstance(obj, GH_NumberSlider):
            missing.append(guid)
            continue
        lo, hi = _num(obj.Slider.Minimum), _num(obj.Slider.Maximum)
        fv = float(v)
        if fv < lo or fv > hi:
            clamped.append({"guid": guid, "requested": fv})
            fv = min(max(fv, lo), hi)
        obj.SetSliderValue(System.Decimal(fv))
        applied[guid] = _num(obj.Slider.Value)
    if solve:
        if not doc.Enabled:
            raise GHError("Grasshopper のソルバーが無効 (Disable Solver) になっています")
        doc.NewSolution(False)
    return {"applied": applied, "missing": missing, "clamped": clamped}


def preview_bbox(doc):
    """Union of clipping boxes of all visible preview objects (no baking)."""
    import Rhino
    bb = Rhino.Geometry.BoundingBox.Empty
    for o in doc.Objects:
        if isinstance(o, IGH_PreviewObject) and (not o.Hidden) and o.IsPreviewCapable:
            try:
                cb = o.ClippingBox
            except Exception:
                continue
            if cb.IsValid:
                bb.Union(cb)
    return bb


def show_only(doc, guids):
    """Preview only the objects in guids (per-view filter); returns a function restoring the Hidden flags."""
    keep = set(guids)
    saved = [(o, o.Hidden) for o in doc.Objects if isinstance(o, IGH_PreviewObject) and o.IsPreviewCapable]
    solved = _set_hidden(doc, [(o, str(o.InstanceGuid) not in keep) for o, _ in saved])

    def restore():
        # that solve may have re-solved hidden objects downstream (e.g. a Custom Preview of a shown param):
        # shown again, they too need a solve to draw
        _set_hidden(doc, saved, solve=solved)
    return restore


def _set_hidden(doc, flags, solve=True):
    """Set the Hidden flags [(obj, hidden)]. An end object solved while hidden (Custom Preview: it keeps what it
    draws itself, not in an output) has nothing to draw, so the end objects it shows are solved again
    (solve=False: only the flags). Objects with something downstream draw their output data: only their
    display cache is renewed, since solving them again would re-solve everything downstream.
    Returns True if it solved."""
    shown = []
    for o, hidden in flags:
        if o.Hidden and not hidden:
            if _is_end(o):
                shown.append(o)
            else:
                o.ExpirePreview(False)  # its display meshes, made while hidden or never, are made again
        o.Hidden = hidden
    if not (solve and shown and doc.Enabled):
        return False
    for o in shown:
        o.ExpireSolution(False)
    doc.NewSolution(False)
    return True


def _is_end(o):
    """Nothing downstream: re-solving it costs only itself."""
    from Grasshopper.Kernel import IGH_Component
    outs = o.Params.Output if isinstance(o, IGH_Component) else [o]
    return not any(p.Recipients.Count for p in outs)


# ---------------------------------------------------------------- partial solve
def upstream(doc, guids):
    """Instance guids (str) of the objects that the results of `guids` depend on, those included."""
    from Grasshopper.Kernel import IGH_Component, IGH_Param
    stack = [o for o in (doc.FindObject(System.Guid(g), True) for g in guids) if o is not None]
    seen = set()
    while stack:
        o = stack.pop()
        key = str(o.InstanceGuid)
        if key in seen:
            continue
        seen.add(key)
        ins = o.Params.Input if isinstance(o, IGH_Component) else ([o] if isinstance(o, IGH_Param) else [])
        for p in ins:
            for s in p.Sources:
                top = s.Attributes.GetTopLevel.DocObject
                if top is not None:
                    stack.append(top)
    return seen


def _ms(o):
    try:
        return o.ProcessorTime.TotalMilliseconds
    except Exception:
        return 0.0


def solve_scope(doc, keep, preview=False, dry=False):
    """Lock every computing object that `keep` (+ every previewed object, if preview) does not need, so the
    following solves compute only that part of the definition. Sliders are never locked.

    Returns (restore, stats): restore() unlocks and expires them again (the next solve computes them);
    stats = {"objects", "locked", "total_ms", "kept_ms"} from the times of the last solve.
    The file is not touched, but the open definition stays locked until restore() runs.
    dry: only the stats (an estimate for the panel), nothing is locked.
    """
    keep = list(keep or [])
    if preview:
        keep += [str(o.InstanceGuid) for o in doc.Objects
                 if isinstance(o, IGH_PreviewObject) and o.IsPreviewCapable and not o.Hidden]
    need = upstream(doc, keep)
    locked, total, kept, n = [], 0.0, 0.0, 0
    for o in doc.Objects:
        if not isinstance(o, IGH_ActiveObject) or isinstance(o, GH_NumberSlider) or o.Locked:
            continue
        n += 1
        t = _ms(o)
        total += t
        if str(o.InstanceGuid) in need:
            kept += t
        else:
            locked.append(o)
            if not dry:
                o.Locked = True

    was_modified = doc.IsModified

    def restore():
        for o in locked if not dry else []:
            o.Locked = False
            o.ExpireSolution(False)
        if not dry and not was_modified:  # back as it was: no "save changes?" for a definition nobody edited
            doc.IsModified = False
    return restore, {"objects": n, "locked": len(locked), "total_ms": round(total), "kept_ms": round(kept)}


# ---------------------------------------------------------------- evaluation metrics
AGGREGATES = ("first", "sum", "mean", "min", "max", "count", "last", "values")  # values: the whole list, saved as a CSV


def _numeric_values(param, points=False):
    """Numbers in a parameter's current data (GH_Number / GH_Integer / numeric text). None if not numeric.
    points: also take points, as [x, y, z] (a list is all numbers or all points)."""
    vals = []
    for goo in param.VolatileData.AllData(True):
        if goo is None:
            continue
        v = getattr(goo, "Value", None)
        if points and all(hasattr(v, a) for a in ("X", "Y", "Z")) and not isinstance(v, (int, float)):
            vals.append([float(v.X), float(v.Y), float(v.Z)])
            continue
        try:
            vals.append(float(v))
        except (TypeError, ValueError):
            try:
                vals.append(float(str(goo)))
            except (TypeError, ValueError):
                return None
    if vals and len({isinstance(x, list) for x in vals}) > 1:
        return None
    return vals


def _metric_params(obj):
    from Grasshopper.Kernel import IGH_Component, IGH_Param
    if isinstance(obj, IGH_Param):
        return [(0, "", obj)]
    if isinstance(obj, IGH_Component):
        return [(i, p.Name, p) for i, p in enumerate(obj.Params.Output)]
    return []


def list_numeric_outputs(doc):
    """Every output that currently carries numbers (candidates for evaluation metrics)."""
    out = []
    for o in doc.Objects:
        if isinstance(o, GH_NumberSlider):
            continue  # inputs, not results
        for idx, name, p in _metric_params(o):
            try:
                vals = _numeric_values(p, points=True)
            except Exception:
                vals = None
            if not vals:
                continue
            pts = isinstance(vals[0], list)  # points: only for まとめ方「値の列」; first/sum describe their z
            z = [v[2] for v in vals] if pts else vals
            out.append({"guid": str(o.InstanceGuid), "object": o.Name, "nickname": o.NickName,
                        "output": name, "index": idx, "count": len(vals), "first": z[0], "sum": sum(z),
                        "points": pts, "x": float(o.Attributes.Pivot.X), "y": float(o.Attributes.Pivot.Y)})
    return out


def selected_object_guids(doc):
    return [str(o.InstanceGuid) for o in doc.SelectedObjects()]


def aggregate(vals, how):
    if how == "count":
        return float(len(vals))
    if how == "values":
        return list(vals) or None
    if not vals:
        return None
    if how == "sum":
        return sum(vals)
    if how == "mean":
        return sum(vals) / len(vals)
    if how == "min":
        return min(vals)
    if how == "max":
        return max(vals)
    if how == "last":
        return vals[-1]
    return vals[0]


def read_metric(doc, spec):
    """spec: {name, guid, output, index, agg, scale}. Returns (value or None, error or None)."""
    try:
        obj = doc.FindObject(System.Guid(spec["guid"]), True)
    except Exception:
        obj = None
    if obj is None:
        return None, "オブジェクトが見つかりません"
    params = _metric_params(obj)
    match = [p for i, n, p in params if n == spec.get("output")] or \
        [p for i, n, p in params if i == spec.get("index", 0)]
    if not match:
        return None, "出力 '%s' が見つかりません" % spec.get("output")
    agg = spec.get("agg", "first")
    vals = _numeric_values(match[0], points=agg == "values")
    if vals is None:
        return None, "数値ではありません" + ("（点は まとめ方「値の列（CSV）」で記録できます）" if agg != "values" else "")
    v = aggregate(vals, agg)
    if v is None:
        return None, "値がありません"
    scale = float(spec.get("scale") or 1.0)
    if isinstance(v, list):
        return [[c * scale for c in x] if isinstance(x, list) else x * scale for x in v], None
    return v * scale, None


def read_metrics(doc, specs):
    values, errors = {}, {}
    for spec in specs or []:
        try:
            v, err = read_metric(doc, spec)
        except Exception as e:
            v, err = None, str(e)
        values[spec["name"]] = v
        if err:
            errors[spec["name"]] = err
    return values, errors


def find_point_params(doc):
    """Point parameters without input wires (where 分析 can put the best shape's points):
    [{guid, nickname, count (points it holds now)}]."""
    from Grasshopper.Kernel.Parameters import Param_Point
    return [{"guid": str(o.InstanceGuid), "nickname": o.NickName, "count": o.PersistentData.DataCount}
            for o in doc.Objects
            if isinstance(o, Param_Point) and o.SourceCount == 0]


def set_points(doc, guid, pts):
    """Put [(x, y, z)] into a point parameter's own (internalised) data and solve; [] takes them out.
    The definition is changed (unlike the sliders): the user saves it, or not. Returns the number of points."""
    import Rhino.Geometry as rg
    from Grasshopper.Kernel.Types import GH_Point
    from Grasshopper.Kernel.Parameters import Param_Point
    obj = doc.FindObject(System.Guid(guid), True)
    if not isinstance(obj, Param_Point):
        raise GHError("Point のパラメータが見つかりません: %s" % guid)
    obj.PersistentData.Clear()
    for x, y, z in pts:
        obj.PersistentData.Append(GH_Point(rg.Point3d(x, y, z)))
    obj.ExpireSolution(True)
    return len(pts)
