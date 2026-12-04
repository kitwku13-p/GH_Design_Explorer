"""Project folders: one folder per generation run.

  <data_dir>/<project_name>_<YYYYMMDD_HHMMSS>/
      images/<model id>/<view>.<png|jpg>, params.json
      logs/generate.log, failed.jsonl
      index.jsonl
      project.json                 settings used for the run + result
      コンタクトシート.url          opens this project in the web explorer
      コンタクトシートを開く.bat    starts the web explorer if needed, then opens it
"""
import datetime
import json
import os
import re
import stat
import time
import urllib.parse

from common import reviews
from common.config import RHINO_PYTHON, ROOT, python_exe, resolve

IMAGES = "images"
LOGS = "logs"
LEGACY_ID = "_"          # <data_dir>/models (layout before project folders)
TRIAL_ID = "_trial"      # the panel's 試し撮り: one model to see the web pages before a run; replaced each time
URL_FILE = "コンタクトシート.url"
BAT_FILE = "コンタクトシートを開く.bat"


def safe_name(name):
    """Make a user-given project name usable as a Windows folder name."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    name = name.strip(" .")
    return name[:80] or "project"


def output_root(cfg):
    return resolve(cfg, cfg.get("data_dir", "data"))


def create_trial(cfg):
    """The trial project folder, emptied: the previous 試し撮り is thrown away."""
    import shutil
    path = os.path.join(output_root(cfg), TRIAL_ID)
    def writable_retry(func, p, exc):  # OneDrive marks folders read-only, and Windows then refuses to remove them
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if os.path.isdir(path):
        try:
            shutil.rmtree(path, onerror=writable_retry)
        except OSError as e:
            raise ProjectError("前回の試し撮りを消せません（画像やフォルダを開いていないか確認してください）: %s" % e)
    os.makedirs(os.path.join(path, IMAGES))
    os.makedirs(os.path.join(path, LOGS))
    return path


def create_project(cfg, now=None):
    """Create and return a new, unique project folder (with images/ and logs/)."""
    stamp = (now or datetime.datetime.now()).strftime("%Y%m%d_%H%M%S")
    base = os.path.join(output_root(cfg), "%s_%s" % (safe_name(cfg.get("project_name")), stamp))
    path, i = base, 2
    while os.path.exists(path):
        path, i = "%s_%d" % (base, i), i + 1
    os.makedirs(os.path.join(path, IMAGES))
    os.makedirs(os.path.join(path, LOGS))
    return path


def web_base_url(cfg):
    w = cfg["web"]
    host = w.get("host") or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    return "http://%s:%d" % (host, int(w.get("port", 5000)))


def project_url(cfg, project_dir):
    return "%s/p/%s/" % (web_base_url(cfg), urllib.parse.quote(os.path.basename(project_dir)))


def write_shortcuts(cfg, project_dir):
    """Put the browser URL (.url) and a launcher (.bat) into the project folder."""
    url = project_url(cfg, project_dir)
    with open(os.path.join(project_dir, URL_FILE), "w", encoding="utf-8", newline="\r\n") as f:
        f.write("[InternetShortcut]\nURL=%s\n" % url)
    py = python_exe(cfg)
    if py == RHINO_PYTHON:  # same file, but independent of the user folder's name
        py = r"%USERPROFILE%\.rhinocode\py39-rh8\python.exe"
    app = os.path.join(ROOT, "web_explorer", "app.py")
    # %~dp0.. = the output folder that contains this project (no non-ASCII paths in the file).
    # chcp 65001: the file is UTF-8, and the install folder sits under the (maybe non-ASCII) user folder.
    # "%" in the quoted URL must be doubled, or cmd treats "%E5%" etc. as variables.
    with open(os.path.join(project_dir, BAT_FILE), "w", encoding="utf-8", newline="\r\n") as f:
        f.write('@echo off\nchcp 65001 >nul\nset PYTHONIOENCODING=utf-8\n'
                '"%s" -X utf8 "%s" --data-dir "%%~dp0.." --open "%s"\n' % (py, app, url.replace("%", "%%")))
    return url


def write_project_json(project_dir, info):
    path = os.path.join(project_dir, "project.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def read_project_json(project_dir):
    try:
        with open(os.path.join(project_dir, "project.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def models_dir(root, project_id):
    """Directory that holds <model id>/ folders for a project id, or None if invalid."""
    if project_id == LEGACY_ID:
        d = os.path.join(root, "models")
        return d if os.path.isdir(d) else None
    if project_id != os.path.basename(project_id) or project_id in ("", ".", ".."):
        return None
    d = os.path.join(root, project_id, IMAGES)
    return d if os.path.isdir(d) else None


def list_projects(root):
    """Projects under the output folder, newest first."""
    out = []
    if not os.path.isdir(root):
        return out
    for name in os.listdir(root):
        d = os.path.join(root, name)
        if name == TRIAL_ID or not os.path.isdir(os.path.join(d, IMAGES)):
            continue
        info = read_project_json(d)
        models = [m for m in os.listdir(os.path.join(d, IMAGES))
                  if os.path.isfile(os.path.join(d, IMAGES, m, "params.json"))]
        out.append({"id": name, "name": info.get("project_name", name), "created": info.get("created"),
                    "status": info.get("status"), "count": len(models), "first": min(models) if models else None,
                    "memo": info.get("memo", ""), "folder": d, "mtime": os.path.getmtime(d),
                    "values_only": bool(info.get("values_only"))})
    out.sort(key=lambda p: (p["created"] or "", p["mtime"]), reverse=True)
    legacy = os.path.join(root, "models")
    if os.path.isdir(legacy):
        n = len([m for m in os.listdir(legacy) if os.path.isfile(os.path.join(legacy, m, "params.json"))])
        if n:
            out.append({"id": LEGACY_ID, "name": "(フォルダ直下の旧形式データ)", "created": None,
                        "status": None, "count": n, "first": None, "memo": "", "folder": root, "mtime": 0,
                        "legacy": True})
    return out


def summary(pdir):
    """What the project list's summary pane shows: what was made, how, and its reviews.

    The local list asks /api/p/<id>/summary; the published list has it embedded (publish.py).
    """
    info = read_project_json(pdir)
    mdir = os.path.join(pdir, IMAGES)
    doc = reviews.load(pdir)  # the local copy: a click must not wait for the shared (cloud) comments
    people = {x.get("author") for x in doc["comments"] + doc["ratings"]} - {None, ""}
    return {
        "name": info.get("project_name", os.path.basename(pdir)), "memo": info.get("memo", ""),
        "status": info.get("status"), "created": info.get("created"), "finished": info.get("finished"),
        "count": len([m for m in os.listdir(mdir) if os.path.isfile(os.path.join(mdir, m, "params.json"))]),
        "failed": info.get("failed") or 0, "planned": info.get("planned"),
        "mode": (info.get("generation") or {}).get("mode"), "added": len(info.get("added") or []),
        "gh_document": info.get("gh_document") or "",
        "params": [{k: s.get(k) for k in ("name", "min", "max", "values")} for s in info.get("seed_params") or []],
        "metrics": [m.get("name") for m in info.get("metrics") or [] if isinstance(m, dict)],
        "views": [(v or {}).get("label") or k for k, v in (info.get("views") or {}).items()],
        "mesh": bool((info.get("capture") or {}).get("mesh")),
        "comments": len(doc["comments"]), "open_comments": sum(not c.get("resolved") for c in doc["comments"]),
        "ratings": len(doc["ratings"]), "reviewers": len(people),
    }


# ---------------------------------------------------------------- management
class ProjectError(Exception):
    pass


ACTIVE_SECONDS = 180  # a "running" project written to within this time counts as active


def project_dir(root, project_id):
    """Folder of a (non-legacy) project id, validated; raises ProjectError."""
    if project_id == LEGACY_ID or models_dir(root, project_id) is None:
        raise ProjectError("プロジェクトが見つかりません: %s" % project_id)
    return os.path.join(root, project_id)


def recently_active(pdir):
    """Heuristic used when Rhino cannot be asked: status running + files written recently."""
    if read_project_json(pdir).get("status") != "running":
        return False
    newest = 0.0
    for rel in ("project.json", "index.jsonl", os.path.join(LOGS, "generate.log")):
        try:
            newest = max(newest, os.path.getmtime(os.path.join(pdir, rel)))
        except OSError:
            pass
    return time.time() - newest < ACTIVE_SECONDS


def set_memo(root, project_id, memo):
    pdir = project_dir(root, project_id)
    info = read_project_json(pdir)
    info["memo"] = (memo or "").strip()[:2000]
    write_project_json(pdir, info)
    return info["memo"]


_STAMP = re.compile(r"_(\d{8}_\d{6}(?:_\d+)?)$")


def rename_project(cfg, root, project_id, new_name, rename_folder=True):
    """Change the display name; optionally rename the folder to <new name>_<original date time>.

    Returns the (possibly new) project id. The .url / .bat shortcuts are rewritten.
    """
    pdir = project_dir(root, project_id)
    new_name = (new_name or "").strip()[:80]
    if not new_name:
        raise ProjectError("名前を入力してください")
    info = read_project_json(pdir)
    info["project_name"] = new_name
    new_id = project_id
    if rename_folder:
        m = _STAMP.search(project_id)
        stamp = m.group(1) if m else datetime.datetime.fromtimestamp(os.path.getmtime(pdir)).strftime("%Y%m%d_%H%M%S")
        new_id = "%s_%s" % (safe_name(new_name), stamp)
        if new_id != project_id:
            target = os.path.join(root, new_id)
            if os.path.exists(target):
                raise ProjectError("同じ名前のフォルダが既にあります: %s" % new_id)
            try:
                os.rename(pdir, target)
            except OSError as e:
                raise ProjectError("フォルダ名を変更できません（エクスプローラー等で開いていないか確認してください）: %s" % e)
            pdir = target
    info["folder"] = pdir
    info["url"] = write_shortcuts(cfg, pdir)
    write_project_json(pdir, info)
    return new_id


def follow(path):
    """A project folder remembered by path (Rhino's last run), after a rename on the web: the folder name changes,
    its <date time> suffix does not. Returns the current folder, or None if it is gone or ambiguous."""
    if not path or os.path.isdir(path):
        return path or None
    m, parent = _STAMP.search(os.path.basename(path)), os.path.dirname(path)
    if not m or not os.path.isdir(parent):
        return None
    hits = [d for d in os.listdir(parent)
            if d.endswith("_" + m.group(1)) and os.path.isdir(os.path.join(parent, d, IMAGES))]
    return os.path.join(parent, hits[0]) if len(hits) == 1 else None


def move_to_recycle_bin(path):
    """Send a folder to the Windows Recycle Bin (never deletes permanently without asking)."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI, FOF_WANTNUKEWARNING = \
        3, 0x4, 0x10, 0x40, 0x400, 0x4000
    path = os.path.abspath(path)
    op = SHFILEOPSTRUCTW(None, FO_DELETE, path + "\0", None,  # pFrom must be double-null terminated
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING,
                         False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted or os.path.exists(path):
        raise ProjectError("ごみ箱へ移動できません（ファイルが使用中の可能性があります。code %s）" % rc)


def ensure_not_in_use(pdir):
    """Fail early (and change nothing) if a file in the folder is open in another program.

    A folder rename is refused by Windows while files inside are open, whereas the
    Recycle Bin could otherwise move part of the folder and then stop.
    """
    probe = pdir + ".ghde_check"
    try:
        os.rename(pdir, probe)
    except OSError:
        raise ProjectError("フォルダ内のファイルが他のアプリで開かれているため削除できません。"
                           "画像ビューアやエクスプローラーのプレビュー等を閉じてから再度お試しください")
    os.rename(probe, pdir)


def delete_project(root, project_id, recycle=None):
    """Move a project folder to the Recycle Bin."""
    pdir = project_dir(root, project_id)
    ensure_not_in_use(pdir)
    (recycle or move_to_recycle_bin)(pdir)
