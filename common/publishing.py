"""Web publishing (Cloudflare Pages) - settings, per-project state and starting the publisher.

Shared by Rhino (panel, runner) and the web server, so no third-party imports
here; the upload itself runs in a separate system-Python process
(web_explorer/publish.py), never on Rhino's threads.

  config.json  "publish": {"enabled", "account_id", "pages_project", "auto_new"}
  token        %LOCALAPPDATA%/GH_Design_Explorer/cloudflare_token.txt (or env CLOUDFLARE_API_TOKEN);
               kept out of config.json so it never lands in backups / project folders
  <project>/publish.json   {"enabled", "slug", "status", "error", "url", "published", ...}
  site         https://<pages_project>.pages.dev/            list of published projects
               https://<pages_project>.pages.dev/<slug>/     one project (read-only pages)
"""
import datetime
import json
import os
import re
import subprocess
import sys

from common import projects
from common.config import python_exe

ROOT =os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLISHER = os.path.join(ROOT, "web_explorer", "publish.py")
DEFAULTS = {"enabled": False, "account_id": "", "pages_project": "", "auto_new": True}
STATE_FILE = "publish.json"
TOKEN_ENV = "CLOUDFLARE_API_TOKEN"
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?$")  # Cloudflare Pages project names
ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")


def settings(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("publish") or {})
    return out


def app_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "GH_Design_Explorer")


def token_path():
    return os.path.join(app_dir(), "cloudflare_token.txt")


def read_token():
    tok = os.environ.get(TOKEN_ENV, "").strip()
    if tok:
        return tok
    try:
        with open(token_path(), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def save_token(token):
    """Store the API token (empty: remove it)."""
    token = (token or "").strip()
    path = token_path()
    if not token:
        if os.path.exists(path):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(token)


def problems(cfg, token=None):
    """What is missing before publishing can work (empty list = ready)."""
    s = settings(cfg)
    out = []
    if not ACCOUNT_RE.match(s["account_id"].strip().lower()):
        out.append("アカウント ID（32 桁の英数字）を入力してください")
    if not NAME_RE.match(s["pages_project"].strip()):
        out.append("サイト名は半角の小文字・数字・ハイフン（58 文字まで、先頭と末尾は英数字）にしてください")
    if not (read_token() if token is None else token):
        out.append("API トークンが保存されていません")
    return out


def cache_root(cfg):
    """Local copy of the whole site (outside the synced output folder)."""
    return os.path.join(app_dir(), "publish", settings(cfg)["pages_project"].strip() or "_")


def site_url(cfg):
    """Production URL: the address Cloudflare reported (subdomain may differ from the name), else the default."""
    try:
        with open(os.path.join(cache_root(cfg), "site.json"), "r", encoding="utf-8") as f:
            url = json.load(f).get("url")
        if url:
            return url
    except (OSError, ValueError):
        pass
    name = settings(cfg)["pages_project"].strip()
    return "https://%s.pages.dev/" % name if name else ""


def read_state(project_dir):
    try:
        with open(os.path.join(project_dir, STATE_FILE), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_state(project_dir, **changes):
    st = read_state(project_dir)
    st.update(changes)
    path = os.path.join(project_dir, STATE_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return st


_STAMP = re.compile(r"(\d{8})_(\d{6})")


def make_slug(project_dir, name=None):
    """URL path for a project: ascii part of its name + creation stamp, e.g. roof-a-20261026-155900."""
    folder = os.path.basename(os.path.normpath(project_dir))
    base = re.sub(r"[^a-z0-9]+", "-", (name or folder).lower()).strip("-")
    m = _STAMP.search(folder)
    stamp = "%s-%s" % m.groups() if m else datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = re.sub(r"-?\d{8}-\d{6}$", "", base)[:40].strip("-") or "project"
    return "%s-%s" % (base, stamp)


def project_url(cfg, project_dir):
    slug = read_state(project_dir).get("slug")
    return site_url(cfg) + slug + "/" if slug and site_url(cfg) else ""


def spawn(cfg, rebuild=(), enable=(), disable=(), python=None):
    """Start the publisher in the background (returns the Popen). Never blocks."""
    args = [python or python_exe(cfg), "-X", "utf8", PUBLISHER]
    for flag, dirs in (("--enable", enable), ("--disable", disable)):
        for d in dirs:
            args += [flag, d]
    args += list(rebuild)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    # no stdout/stderr files (they would stay locked); the publisher writes publish.log itself
    return subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)


def after_run(cfg, project_dir, kind, status, log=None):
    """Runner hook: publish a new project (auto_new) or refresh an already published one."""
    s = settings(cfg)
    if not s["enabled"] or status == "error" or problems(cfg):
        return None
    if projects.read_project_json(project_dir).get("values_only"):  # no images: nothing to show on the site
        return None
    try:
        if read_state(project_dir).get("enabled"):
            proc = spawn(cfg, rebuild=[project_dir])
        elif kind == "generate" and s["auto_new"]:
            proc = spawn(cfg, enable=[project_dir])
        else:
            return None
        if log:
            log.info("Web 公開を開始しました: %s", project_dir)
        return proc
    except Exception as e:  # publishing never breaks a finished run
        if log:
            log.error("Web 公開を開始できません: %s", e)
        return None
