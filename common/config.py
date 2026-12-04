"""Shared configuration / logging helpers (used by all three modules).

Must stay compatible with Rhino 8's embedded CPython 3.9.
"""
import copy
import datetime
import glob
import json
import logging
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.environ.get("GHDE_CONFIG", os.path.join(ROOT, "config.json"))
EXAMPLE_PATH = os.path.join(ROOT, "config.example.json")
try:  # one version number for the installer, the panel title and the web project list
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as _f:
        VERSION = _f.read().strip()
except OSError:
    VERSION = "dev"
# Rhino 8's own CPython: runs the web server when web.python is empty, so no separate Python install is needed
RHINO_PYTHON = os.path.join(os.path.expanduser("~"), ".rhinocode", "py39-rh8", "python.exe")
BACKUP_DIR = os.path.join(ROOT, "backup")
KEEP_CONFIG_BACKUPS = 20

# Fallbacks for keys added after the first release (older config.json files).
DEFAULTS = {
    "data_dir": "data",
    "project_name": "project",
    "log_dir": "logs",
    "web": {"host": "127.0.0.1", "port": 5000, "python": "py", "autostart": True},
    "capture": {"width": 800, "height": 600, "format": "png", "view": None,
                "display_mode": None, "margin": 0.9, "mesh": True, "mesh_max_faces": 80000, "context": True},
    "generation": {"count": 10, "mode": "random", "start": 1, "rng_seed": None,
                   "vary": None, "allow_duplicates": False, "restore_after": True},
    "analysis": {},  # the 分析 tab's choices (project, criterion, method, GH target)
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _changes(base, new):
    """Keys of `new` whose values differ from `base` (nested dicts compared key by key)."""
    out = {}
    for k, v in new.items():
        b = base.get(k)
        if isinstance(v, dict) and isinstance(b, dict):
            sub = _changes(b, v)
            if sub:
                out[k] = sub
        elif v != b:
            out[k] = v
    return out


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except ValueError as e:
        raise ValueError("%s を読み込めません（JSON の書式エラー）: %s" % (path, e))


def load_config(path=None, fallback=False):
    """Read config.json. With fallback=True a broken file is replaced by the newest readable
    backup (cfg["_config_error"] says so), so the settings panel can still open and repair it."""
    path = path or CONFIG_PATH
    if path == CONFIG_PATH and not os.path.exists(path) and os.path.exists(EXAMPLE_PATH):
        shutil.copyfile(EXAMPLE_PATH, path)  # first run of a fresh copy: config.json is not in git
    try:
        data, error = _read(path), None
    except ValueError as e:
        if not fallback:
            raise
        data, error = {}, str(e)
        for old in sorted(glob.glob(os.path.join(BACKUP_DIR, "config_*.json")), reverse=True):
            try:
                data = _read(old)
                error += "\n→ バックアップ %s の内容を表示しています" % os.path.basename(old)
                break
            except (OSError, ValueError):
                continue
    cfg = _merge(DEFAULTS, data)
    cfg["_root"] = ROOT
    if error:
        cfg["_config_error"] = error
    return cfg


def list_backups():
    """Backups of config.json, newest first: [(path, "2026-11-01 20:54:30")]."""
    out = []
    for p in sorted(glob.glob(os.path.join(BACKUP_DIR, "config_*.json")), reverse=True):
        m = re.match(r"config_(\d{4})(\d\d)(\d\d)_(\d\d)(\d\d)(\d\d)", os.path.basename(p))
        out.append((p, "%s-%s-%s %s:%s:%s" % m.groups() if m else os.path.basename(p)))
    return out


def restore_backup(backup_path, path=None):
    """Make a backup the current config.json; the current one is backed up first (so this can be undone)."""
    save_config(_read(backup_path), path)


def save_config(cfg, path=None, base=None):
    """Write config.json after copying the current file to backup/.

    base: the config the editor started from. Only keys changed since then are written over
    the current file, so edits made elsewhere in the meantime are kept."""
    path = path or CONFIG_PATH
    if base is not None:
        try:
            cfg = _merge(load_config(path), _changes(base, cfg))
        except (OSError, ValueError):
            pass  # missing or broken file: write cfg as is
    if os.path.exists(path):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        shutil.copy2(path, os.path.join(BACKUP_DIR, "config_%s.json" % stamp))
        for old in sorted(glob.glob(os.path.join(BACKUP_DIR, "config_*.json")))[:-KEEP_CONFIG_BACKUPS]:
            try:
                os.remove(old)
            except OSError:
                pass
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def python_exe(cfg):
    """Python for the web server / publisher: web.python, else Rhino 8's Python, else the py launcher."""
    p = str((cfg.get("web") or {}).get("python") or "").strip()
    if p:
        return p
    return RHINO_PYTHON if os.path.isfile(RHINO_PYTHON) else "py"


def resolve(cfg, rel):
    """Resolve a user path: absolute as is, ~ expanded, otherwise relative to the project root."""
    rel = os.path.expandvars(os.path.expanduser(rel))
    return rel if os.path.isabs(rel) else os.path.join(cfg["_root"], rel)


class AppendFileHandler(logging.Handler):
    """Opens the log file only while writing one record, so log folders are never
    locked (they can be moved or deleted while Rhino / the web server run).
    Rotates to <file>.1 when the file grows beyond max_bytes."""

    def __init__(self, path, max_bytes=2_000_000):
        super().__init__()
        self.path = path
        self.max_bytes = max_bytes

    def emit(self, record):
        try:
            msg = self.format(record)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            try:
                if os.path.getsize(self.path) > self.max_bytes:
                    os.replace(self.path, self.path + ".1")
            except OSError:
                pass
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            self.handleError(record)


def get_logger(name, cfg, filename):
    """App logger in the configured log_dir (bridge / panel / web)."""
    return get_file_logger(name, os.path.join(resolve(cfg, cfg.get("log_dir", "logs")), filename))


def get_file_logger(name, path):
    """File + console logger writing to `path`. Re-targets the file handler when the path changes."""
    logger = logging.getLogger(name)
    log_dir = os.path.dirname(path)
    if getattr(logger, "_ghde_path", None) == path and getattr(logger, "_ghde_append", False):
        return logger  # (older versions attached a file handler that kept the file open: replace it)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError as e:  # unusable log folder must not stop the app
        print("ログフォルダを使用できません (%s): %s" % (log_dir, e))
    fh = AppendFileHandler(path)
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    # Inside Rhino, stderr goes through Rhino's WriteError, which waits on the UI thread while
    # this handler's lock is held: a UI-thread log call at the same moment deadlocks Rhino.
    if "Rhino" not in sys.modules:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    logger.propagate = False
    logger._ghde_path = path
    logger._ghde_append = True
    return logger
