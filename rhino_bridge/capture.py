"""Rhino Capture - viewport framing and offscreen capture of the GH preview.

Uses Rhino.Display.ViewCapture (instance API), which renders the display
pipeline including Grasshopper preview conduits, so nothing is baked.
The capture view's projection is saved as a ViewportInfo and restored
afterwards (RhinoViewport.PopViewProjection returned False and restored
nothing in testing, so it is not used). Must run on the Rhino UI thread.
"""
import os

import System
import Rhino
from Rhino.Geometry import Point3d, Vector3d


class CaptureError(Exception):
    pass


class _RhinoFilter(Rhino.Display.DisplayConduit):
    """While enabled, the viewports draw only the Rhino objects in `keep` (the GH preview is not affected).
    Nothing in the document changes, so nothing stays hidden if Rhino stops mid-capture."""
    keep = None

    def ObjectCulling(self, e):
        e.CullObject = not self.keep.Contains(e.RhinoObject.Id)


_rhino_filter = None  # one instance for the session: a conduit collected while enabled can crash Rhino


def show_rhino_only(ids):
    """Draw only these Rhino objects (ids: list of id strings, [] = none); None draws them all again."""
    global _rhino_filter
    if ids is None:
        if _rhino_filter is not None:
            _rhino_filter.Enabled = False
        return
    if _rhino_filter is None:
        _rhino_filter = _RhinoFilter()
    keep = System.Collections.Generic.HashSet[System.Guid]()
    for i in ids:
        keep.Add(System.Guid(i))
    _rhino_filter.keep = keep
    _rhino_filter.Enabled = True


def get_view(doc, name=None):
    if name:
        v = doc.Views.Find(name, False)
        if v is None:
            raise CaptureError("ビュー '%s' が見つかりません" % name)
        return v
    v = doc.Views.ActiveView
    if v is None:
        raise CaptureError("アクティブビューがありません")
    return v


def frame_viewport(vp, vdef, bbox, margin=0.9):
    """Set the viewport camera from a view definition.

    vdef keys:
      mode       "fit" (default): look along `direction`, zoom to the GH preview
                 "fixed": use the stored `location` / `target` camera as is
                 (parallel fixed views are still zoomed to the preview)
      direction  [x,y,z] view direction (fit)
      location, target  [x,y,z] (fixed)
      up         [x,y,z]
      projection "parallel" (default) | "perspective"
      lens       35mm lens length for perspective (default 50)
    """
    if not bbox.IsValid:
        raise CaptureError("GH プレビューの範囲が取得できません (プレビュー対象なし)")
    perspective = vdef.get("projection", "parallel") == "perspective"
    if perspective:
        vp.ChangeToPerspectiveProjection(True, float(vdef.get("lens", 50)))
    else:
        vp.ChangeToParallelProjection(True)
    up = Vector3d(*vdef.get("up", [0, 0, 1]))
    if vdef.get("mode", "fit") == "fixed":
        vp.SetCameraLocations(Point3d(*vdef["target"]), Point3d(*vdef["location"]))
        vp.CameraUp = up
        if perspective:
            return
    else:
        d = Vector3d(*vdef["direction"])
        if not d.Unitize():
            raise CaptureError("不正な視線方向: %s" % vdef["direction"])
        c = bbox.Center
        dist = max(bbox.Diagonal.Length, 1.0) * 2.0
        vp.SetCameraLocations(c, c - d * dist)
        vp.CameraUp = up
    vp.ZoomBoundingBox(bbox)
    if margin and margin != 1.0:
        vp.Magnify(float(margin), False)


def view_def_from_viewport(vp, label, fixed=False):
    """Make a view definition from a live viewport (used by the settings panel)."""
    d = vp.CameraDirection
    d.Unitize()
    u = vp.CameraUp
    vdef = {"label": label, "mode": "fixed" if fixed else "fit",
            "projection": "parallel" if vp.IsParallelProjection else "perspective",
            "up": [u.X, u.Y, u.Z], "direction": [d.X, d.Y, d.Z]}
    if not vp.IsParallelProjection:
        vdef["lens"] = round(vp.Camera35mmLensLength, 2)
    if fixed:
        loc, tgt = vp.CameraLocation, vp.CameraTarget
        vdef["location"] = [loc.X, loc.Y, loc.Z]
        vdef["target"] = [tgt.X, tgt.Y, tgt.Z]
    return vdef


def display_mode_names():
    return [m.EnglishName for m in Rhino.Display.DisplayModeDescription.GetDisplayModes()]


def _find_display_mode(name):
    if not name:
        return None
    for m in Rhino.Display.DisplayModeDescription.GetDisplayModes():
        if m.EnglishName.lower() == name.lower():
            return m
    raise CaptureError("表示モード '%s' が見つかりません" % name)


def _capture_padded(view, width, height):
    """Capture at the viewport's aspect ratio, then letterbox into width x height.

    Capturing at a different aspect than the on-screen viewport crops the
    framing (verified), so we keep the aspect and pad instead.
    """
    size = view.ActiveViewport.Size
    vw, vh = max(size.Width, 1), max(size.Height, 1)
    cw, ch = width, int(round(width * vh / float(vw)))
    if ch > height:
        cw, ch = int(round(height * vw / float(vh))), height
    vc = Rhino.Display.ViewCapture()
    vc.Width = cw
    vc.Height = ch
    vc.DrawGrid = False
    vc.DrawAxes = False
    vc.DrawGridAxes = False
    vc.ScaleScreenItems = False
    shot = vc.CaptureToBitmap(view)
    if shot is None:
        raise CaptureError("ViewCapture が画像を返しませんでした")
    if (cw, ch) == (width, height):
        return shot
    canvas = System.Drawing.Bitmap(width, height)
    g = System.Drawing.Graphics.FromImage(canvas)
    try:
        g.Clear(shot.GetPixel(0, 0))
        g.DrawImage(shot, (width - cw) // 2, (height - ch) // 2, cw, ch)
    finally:
        g.Dispose()
        shot.Dispose()
    return canvas


IMAGE_FORMATS = {"png": "Png", "jpg": "Jpeg"}


def capture_views(doc, bbox, view_defs, names, out_dir, width=800, height=600,
                  view_name=None, display_mode=None, margin=0.9, fmt="png", gh_doc=None):
    """Capture each named view to <out_dir>/<name>.<fmt>.

    A view def with "show": [GH instance guids] previews only those objects
    (needs gh_doc) and is framed to them; the Hidden flags are restored after.
    A view def's "display_mode" overrides display_mode for that view.
    A view def with "rhino_show": [Rhino object ids] draws only those Rhino objects ([]: none), e.g. without
    the site that hides a roof seen from below. Without it every visible Rhino object is drawn.

    Returns (files: {name: path}, errors: {name: message}). A failure on one
    view does not stop the others.
    """
    if fmt not in IMAGE_FORMATS:
        raise CaptureError("未対応の画像形式: %s" % fmt)
    image_format = getattr(System.Drawing.Imaging.ImageFormat, IMAGE_FORMATS[fmt])
    os.makedirs(out_dir, exist_ok=True)
    view = get_view(doc, view_name)
    vp = view.ActiveViewport
    mode = _find_display_mode(display_mode)
    old_mode = vp.DisplayMode
    files, errors = {}, {}
    saved = Rhino.DocObjects.ViewportInfo(vp)
    saved_loc, saved_target = vp.CameraLocation, vp.CameraTarget
    try:
        for name in names:
            try:
                if name not in view_defs:
                    raise CaptureError("未定義の視点: %s" % name)
                vdef, restore = view_defs[name], None
                vp.DisplayMode = _find_display_mode(vdef.get("display_mode")) or mode or old_mode
                try:
                    vbox = bbox
                    if vdef.get("show") and gh_doc is not None:
                        from gh_engine import gh_params
                        restore = gh_params.show_only(gh_doc, vdef["show"])
                        vbox = gh_params.preview_bbox(gh_doc)
                        if not vbox.IsValid:
                            raise CaptureError("この視点で表示する GH コンポーネントが見つからないか、形状がありません")
                    frame_viewport(vp, vdef, vbox, margin)
                    show_rhino_only(vdef.get("rhino_show"))
                    bmp = _capture_padded(view, width, height)
                finally:
                    show_rhino_only(None)
                    if restore:
                        restore()
                path = os.path.join(out_dir, name + "." + fmt)
                tmp = path + ".tmp"
                try:
                    bmp.Save(tmp, image_format)
                finally:
                    bmp.Dispose()
                os.replace(tmp, path)
                files[name] = path
            except Exception as e:  # keep going with the remaining views
                errors[name] = str(e)
    finally:
        vp.DisplayMode = old_mode
        vp.SetViewProjection(saved, True)
        vp.SetCameraLocations(saved_target, saved_loc)
        view.Redraw()
    return files, errors


def set_view(doc, bbox, vdef, view_name=None, margin=0.9, display_mode=None):
    """Change the (active or named) viewport to the given view (and its display mode) and keep it."""
    view = get_view(doc, view_name)
    if view_name:
        doc.Views.ActiveView = view
    mode = _find_display_mode(vdef.get("display_mode") or display_mode)
    if mode is not None:
        view.ActiveViewport.DisplayMode = mode
    frame_viewport(view.ActiveViewport, vdef, bbox, margin)
    view.Redraw()
    return view.ActiveViewport.Name


def bbox_to_list(bbox):
    if not bbox.IsValid:
        return None
    return [[bbox.Min.X, bbox.Min.Y, bbox.Min.Z], [bbox.Max.X, bbox.Max.Y, bbox.Max.Z]]


def bbox_from_list(lst):
    return Rhino.Geometry.BoundingBox(Point3d(*lst[0]), Point3d(*lst[1]))
