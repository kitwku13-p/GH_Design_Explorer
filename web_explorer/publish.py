"""Publish projects as a read-only website on Cloudflare Pages (Direct Upload).

Runs as its own process (started by common/publishing.spawn from Rhino or the
web server) or from the command line:

  py web_explorer/publish.py [--enable DIR]... [--disable DIR]... [DIR]...   DIR: rebuild + upload
  py web_explorer/publish.py --check                                          test the settings

The site is assembled in %LOCALAPPDATA%/GH_Design_Explorer/publish/<site>/
(index.html = list of published projects, <slug>/ = export_static web mode of
each project) and uploaded with the same protocol as Cloudflare's wrangler
(`pages deploy`): only files whose hash Cloudflare does not have yet are sent.
Asset key = blake3(base64(content) + extension)[:32] (wrangler/deploy-helpers hashFile).

One publisher at a time: a second request while one runs is queued (.pending)
and picked up by the running one.
"""
import argparse
import base64
import datetime
import json
import mimetypes
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import common  # noqa: E402,F401  (puts the bundled lib folder on sys.path before jinja2)

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

from common import notifications, projects, publishing, reviews_cloud  # noqa: E402
from common.config import VERSION, get_logger, load_config  # noqa: E402
from web_explorer import export_static  # noqa: E402

API = "https://api.cloudflare.com/client/v4"
BRANCH = "main"
MAX_ASSET_SIZE = 25 * 1024 * 1024        # Cloudflare Pages limits (wrangler src/pages/constants.ts)
MAX_ASSET_COUNT = 20000
MAX_BUCKET_SIZE = 40 * 1024 * 1024
MAX_BUCKET_FILES = 1000
LOCK_STALE = 3600
SITE_FILES = ("site.json", "hashes.json", ".lock", ".pending")  # bookkeeping, not uploaded
SITE_ASSETS = "assets"  # style / script of the site's own list page (slugs always end in a date, never this)
HEADERS = "/*\n  X-Robots-Tag: noindex\n"   # keep the site out of search engines
MIME = {".glb": "model/gltf-binary", ".js": "application/javascript", ".css": "text/css",
        ".html": "text/html", ".json": "application/json", ".txt": "text/plain", ".png": "image/png",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "worker", "_worker.js")   # shared comments API (Pages advanced mode)
COMPATIBILITY_DATE = "2024-09-23"
def page_code():
    """The app version the published pages are built with (VERSION). Raising it on a release rebuilds every
    published page; edits during development do not reach the site until then."""
    return VERSION


def outdated(cfg):
    """True when published pages were built by an older app version (refresh them with publish(cfg))."""
    if not publishing.settings(cfg)["enabled"] or publishing.problems(cfg):
        return False
    meta = Site(cfg).meta
    return bool(meta["projects"]) and meta.get("code") != page_code()


class PublishError(Exception):
    pass


# ------------------------------------------------------------------ Cloudflare API
class CloudflareError(PublishError):
    def __init__(self, message, status=None, codes=()):
        PublishError.__init__(self, message)
        self.status = status
        self.codes = tuple(codes)


def asset_hash(path):
    """Cloudflare Pages asset key (same as wrangler's hashFile)."""
    from blake3 import blake3
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read())
    ext = os.path.splitext(path)[1][1:].encode("utf-8")
    return blake3(b64 + ext).hexdigest()[:32]


def _multipart(fields):
    """fields: [(name, value str|bytes, filename or None[, content type])] -> (body, content type)."""
    boundary = "----ghde" + uuid.uuid4().hex
    out = []
    for field in fields:
        name, value, filename = field[:3]
        ctype = field[3] if len(field) > 3 else None
        disp = 'form-data; name="%s"' % name + ('; filename="%s"' % filename if filename else "")
        head = "--%s\r\nContent-Disposition: %s\r\n" % (boundary, disp) + ("Content-Type: %s\r\n" % ctype if ctype else "")
        out.append((head + "\r\n").encode("utf-8"))
        out.append((value if isinstance(value, bytes) else value.encode("utf-8")) + b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(out), "multipart/form-data; boundary=" + boundary


class Pages:
    def __init__(self, account_id, token, project, api=API, timeout=120):
        self.account, self.token, self.project = account_id.strip().lower(), token, project.strip()
        self.api, self.timeout = api.rstrip("/"), timeout
        self.jwt = None

    def _req(self, method, path, body=None, auth=None, ctype="application/json"):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode("utf-8")
        headers = {"Authorization": "Bearer " + (auth or self.token), "User-Agent": "GH-Design-Explorer"}
        if data is not None:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.api + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, OSError) as e:
            raise CloudflareError("Cloudflare に接続できません: %s" % getattr(e, "reason", e))
        try:
            doc = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            doc = {}
        if status >= 300 or doc.get("success") is False:
            errs = doc.get("errors") or []
            msg = "; ".join("%s (%s)" % (e.get("message"), e.get("code")) for e in errs) or "HTTP %d" % status
            raise CloudflareError(msg, status, [e.get("code") for e in errs])
        return doc.get("result")

    def _acct(self, rest=""):
        return "/accounts/%s/pages/projects%s" % (self.account, rest)

    def ensure_project(self):
        """The Pages project (created with production branch "main" if missing)."""
        try:
            return self._req("GET", self._acct("/" + self.project))
        except CloudflareError as e:
            if e.status != 404:
                raise
        return self._req("POST", self._acct(), {"name": self.project, "production_branch": BRANCH})

    def _jwt(self, refresh=False):
        if refresh or not self.jwt:
            self.jwt = self._req("GET", self._acct("/%s/upload-token" % self.project))["jwt"]
        return self.jwt

    def _assets(self, path, body):
        """Asset endpoints use the upload JWT; refreshed once if it expired."""
        try:
            return self._req("POST", path, body, auth=self._jwt())
        except CloudflareError as e:
            if e.status not in (401, 403):
                raise
            return self._req("POST", path, body, auth=self._jwt(refresh=True))

    def upload(self, files, progress=None):
        """files: {hash: local path}. Sends the ones Cloudflare does not have. Returns the count sent."""
        missing = set(self._assets("/pages/assets/check-missing", {"hashes": list(files)}) or [])
        todo = sorted(missing, key=lambda h: -os.path.getsize(files[h]))
        buckets = []  # first-fit by encoded size, like wrangler
        for h in todo:
            size = (os.path.getsize(files[h]) + 2) // 3 * 4
            for b in buckets:
                if b["size"] + size <= MAX_BUCKET_SIZE and len(b["files"]) < MAX_BUCKET_FILES:
                    b["files"].append(h)
                    b["size"] += size
                    break
            else:
                buckets.append({"files": [h], "size": size})
        sent = 0
        for b in buckets:
            payload = []
            for h in b["files"]:
                p = files[h]
                with open(p, "rb") as f:
                    payload.append({"key": h, "value": base64.b64encode(f.read()).decode("ascii"),
                                    "metadata": {"contentType": content_type(p)}, "base64": True})
            for attempt in range(3):
                try:
                    self._assets("/pages/assets/upload", payload)
                    break
                except CloudflareError as e:
                    if attempt == 2 or (e.status and e.status < 500):
                        raise
                    time.sleep(2 * (attempt + 1))
            sent += len(b["files"])
            if progress:
                progress(sent, len(todo))
        try:
            self._assets("/pages/assets/upsert-hashes", {"hashes": list(files)})
        except CloudflareError:
            pass  # wrangler also only warns: the deployment still works
        return sent

    def deploy(self, manifest, worker=None):
        """worker: source of an advanced-mode _worker.js (one ES module), sent like wrangler's _worker.bundle."""
        fields = [("manifest", json.dumps(manifest), None), ("branch", BRANCH, None), ("_headers", HEADERS, "_headers")]
        if worker:
            inner, inner_type = _multipart([("metadata", json.dumps({"main_module": "_worker.js"}), None),
                                            ("_worker.js", worker, "_worker.js", "application/javascript+module")])
            fields.append(("_worker.bundle", inner, "_worker.bundle", inner_type))
        body, ctype = _multipart(fields)
        return self._req("POST", self._acct("/%s/deployments" % self.project), body, ctype=ctype)

    # ---- shared comments: a D1 database bound to the site
    def ensure_d1(self, name):
        """The D1 database `name` (created if missing). Returns its id."""
        found = self._req("GET", "/accounts/%s/d1/database?name=%s" % (self.account, urllib.parse.quote(name))) or []
        for db in found:
            if db.get("name") == name:
                return db.get("uuid") or db.get("id")
        db = self._req("POST", "/accounts/%s/d1/database" % self.account, {"name": name})
        return db.get("uuid") or db.get("id")

    def bind_d1(self, database_id, binding=reviews_cloud.BINDING):
        """Bind the database to production deployments (no-op when already bound)."""
        proj = self._req("GET", self._acct("/" + self.project)) or {}
        prod = (proj.get("deployment_configs") or {}).get("production") or {}
        if ((prod.get("d1_databases") or {}).get(binding) or {}).get("id") == database_id:
            return False
        self._req("PATCH", self._acct("/" + self.project), {"deployment_configs": {"production": {
            "d1_databases": {binding: {"id": database_id}},
            "compatibility_date": prod.get("compatibility_date") or COMPATIBILITY_DATE}}})
        return True

    def wait(self, deployment, timeout=180, poll=3):
        """Wait until the deployment is live; returns its final record."""
        end = time.time() + timeout
        d = deployment
        while True:
            stage = d.get("latest_stage") or {}
            if stage.get("status") == "failure":
                raise PublishError("Cloudflare のデプロイが失敗しました（%s）" % stage.get("name"))
            if stage.get("name") == "deploy" and stage.get("status") == "success":
                return d
            if time.time() > end:
                return d  # uploaded; Cloudflare finishes on its own
            time.sleep(poll)
            d = self._req("GET", self._acct("/%s/deployments/%s" % (self.project, d["id"])))


def content_type(path):
    ext = os.path.splitext(path)[1].lower()
    return MIME.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


# ------------------------------------------------------------------ local site
class Site:
    def __init__(self, cfg):
        self.cfg = cfg
        self.root = publishing.cache_root(cfg)
        os.makedirs(self.root, exist_ok=True)
        self.meta = self._load("site.json", {"projects": {}})
        self.meta.setdefault("projects", {})

    def _load(self, name, default):
        try:
            with open(os.path.join(self.root, name), "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _save(self, name, data):
        path = os.path.join(self.root, name)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)

    def save(self):
        self._save("site.json", self.meta)

    def build_project(self, project_dir, live=False):
        info = projects.read_project_json(project_dir)
        st = publishing.read_state(project_dir)
        slug = base = st.get("slug") or publishing.make_slug(project_dir, info.get("project_name"))
        i = 2
        while self.meta["projects"].get(slug, {}).get("dir", project_dir) != project_dir:  # same name + second
            slug, i = "%s-%d" % (base, i), i + 1
        dst = os.path.join(self.root, slug)
        tmp = dst + ".building"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            stats = export_static.build(self.cfg, project_dir, tmp, mode="web",
                                        live_api="/api/reviews/%s" % slug if live else None)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        shutil.rmtree(dst, ignore_errors=True)
        os.rename(tmp, dst)
        first = None
        with open(os.path.join(dst, "data", "points.js"), "r", encoding="utf-8") as f:
            pts = json.loads(f.read()[len("window.GHDE_POINTS = "):].rstrip().rstrip(";"))["points"]
        for p in pts:
            if p["images"]:
                first = list(p["images"].values())[0]
                break
        self.meta["projects"][slug] = {"dir": project_dir, "name": info.get("project_name") or slug,
                                       "created": info.get("created"), "memo": info.get("memo", ""),
                                       "models": stats["models"], "meshes": stats["meshes"],
                                       "thumb": slug + "/" + first if first else None,
                                       "updated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                                       # the list's summary pane; the GH file by name only (no local folders online)
                                       "summary": dict(projects.summary(project_dir),
                                                       gh_document=os.path.basename(info.get("gh_document") or ""))}
        return slug, stats

    def remove(self, slug):
        self.meta["projects"].pop(slug, None)
        shutil.rmtree(os.path.join(self.root, slug), ignore_errors=True)

    def prune(self):
        """Drop projects that were deleted or unpublished locally. Returns their slugs."""
        gone = [s for s, p in self.meta["projects"].items()
                if not os.path.isdir(os.path.join(p["dir"], projects.IMAGES))
                or not publishing.read_state(p["dir"]).get("enabled")]
        for s in gone:
            self.remove(s)
        for name in os.listdir(self.root):  # leftovers of interrupted builds / unknown folders
            d = os.path.join(self.root, name)
            if os.path.isdir(d) and name not in self.meta["projects"] and name != SITE_ASSETS:
                shutil.rmtree(d, ignore_errors=True)
        return gone

    def write_index(self):
        env = Environment(loader=FileSystemLoader(os.path.join(HERE, "templates", "share")),
                          autoescape=select_autoescape(["html"]))
        # the list page looks and filters / sorts like the local project list (projects.js is safe without
        # the local list's delete / rename parts: they are simply absent from site.html)
        assets = os.path.join(self.root, SITE_ASSETS)
        os.makedirs(assets, exist_ok=True)
        for name in ("style.css", "projects.js", "splitter.js"):
            shutil.copy2(os.path.join(HERE, "static", name), os.path.join(assets, name))
        env.globals["asset"] = export_static.versioned(self.root)  # after the copy: the URLs carry these files' hashes
        items = sorted(self.meta["projects"].items(), key=lambda kv: kv[1].get("created") or "", reverse=True)
        # what a click on a card shows (projects.js reads it instead of the local /api/p/<id>/summary)
        summaries = {s: dict(p.get("summary") or {"name": p["name"], "count": p["models"]}, id=s, updated=p["updated"],
                             pick=os.path.basename(p["dir"]), links={"sheet": s + "/", "map": s + "/map.html",
                                                                     "comments": s + "/comments.html"})
                     for s, p in items}
        html = env.get_template("site.html").render(
            projects=[dict(p, slug=s) for s, p in items], summaries=summaries,
            updated=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
        with open(os.path.join(self.root, "index.html"), "w", encoding="utf-8", newline="\n") as f:
            f.write(html)
        with open(os.path.join(self.root, "status.html"), "w", encoding="utf-8", newline="\n") as f:
            f.write(env.get_template("status.html").render())

    def files(self):
        """{"/path": local path} of everything to upload."""
        out = {}
        for d, dirs, fs in os.walk(self.root):
            dirs[:] = [x for x in dirs if not x.endswith(".building")]
            for f in fs:
                if d == self.root and (f in SITE_FILES or f.endswith(".tmp")):
                    continue
                full = os.path.join(d, f)
                out["/" + os.path.relpath(full, self.root).replace(os.sep, "/")] = full
        return out

    def hashes(self, files):
        """Asset keys, re-hashing only files that changed since the last run."""
        cache = self._load("hashes.json", {})
        out, fresh = {}, {}
        for key, path in files.items():
            stt = os.stat(path)
            sig = [stt.st_size, stt.st_mtime_ns]
            c = cache.get(key)
            h = c[2] if c and c[:2] == sig else asset_hash(path)
            out[key] = h
            fresh[key] = sig + [h]
        self._save("hashes.json", fresh)
        return out


# ------------------------------------------------------------------ lock / queue
def _lock(root):
    path = os.path.join(root, ".lock")
    try:
        if time.time() - os.path.getmtime(path) > LOCK_STALE:
            os.remove(path)  # a crashed publisher
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return path


def _queue(root, req):
    path = os.path.join(root, ".pending")
    try:
        with open(path, "r", encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    for k in ("rebuild", "enable", "disable"):
        old[k] = sorted(set(old.get(k, [])) | set(req.get(k, [])))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(old, f, ensure_ascii=False)


def _take_queue(root):
    path = os.path.join(root, ".pending")
    try:
        with open(path, "r", encoding="utf-8") as f:
            req = json.load(f)
        os.remove(path)
        return req
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ publish
def check(cfg, client=None, details=False):
    """Settings + token + Cloudflare access. Returns the production URL
    (details=True: (url, whether anything has been deployed yet))."""
    probs = publishing.problems(cfg)
    if probs:
        raise PublishError(" / ".join(probs))
    s = publishing.settings(cfg)
    client = client or Pages(s["account_id"], publishing.read_token(), s["pages_project"])
    try:
        proj = client.ensure_project()
    except CloudflareError as e:
        if e.status in (401, 403):
            raise PublishError("API トークンが無効か、Cloudflare Pages の編集権限がありません（%s）" % e)
        raise
    url = "https://%s/" % proj["subdomain"] if proj and proj.get("subdomain") else publishing.site_url(cfg)
    return (url, bool(proj and proj.get("latest_deployment"))) if details else url


def _norm(paths):
    return [os.path.abspath(p) for p in paths or []]


def publish(cfg, rebuild=(), enable=(), disable=(), client=None, log=None):
    """Update the local site and upload it. Returns a result dict (status: done / queued / error)."""
    log = log or get_logger("ghde.publish", cfg, "publish.log")
    req = {"rebuild": _norm(rebuild), "enable": _norm(enable), "disable": _norm(disable)}
    for d in req["enable"]:
        publishing.write_state(d, enabled=True)
    for d in req["disable"]:
        publishing.write_state(d, enabled=False, status="unpublished", url="")
    site_root = publishing.cache_root(cfg)
    os.makedirs(site_root, exist_ok=True)
    lock = _lock(site_root)
    if lock is None:
        _queue(site_root, req)
        for d in req["rebuild"] + req["enable"]:
            publishing.write_state(d, status="queued")
        log.info("公開処理が実行中のため予約しました: %s", req)
        return {"status": "queued"}
    try:
        result = None
        while req is not None:
            result = _publish_once(cfg, req, client, log)
            req = _take_queue(site_root)
        return result
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def _publish_once(cfg, req, client, log):
    t0 = time.time()
    stage = "準備"  # named in the error message, so a failure says where it stopped
    targets = []
    for d in req["rebuild"] + req["enable"]:
        if d not in targets and publishing.read_state(d).get("enabled"):
            targets.append(d)
    try:
        url = check(cfg, client)
        s = publishing.settings(cfg)
        client = client or Pages(s["account_id"], publishing.read_token(), s["pages_project"])
        site = Site(cfg)
        site.meta["url"] = url
        removed = site.prune()
        known = {p["dir"] for p in site.meta["projects"].values()}
        for d in list(targets):
            if not os.path.isdir(os.path.join(d, projects.IMAGES)):
                targets.remove(d)
        # enabled projects missing from the local site (e.g. a new cache folder) are built too
        for p in projects.list_projects(projects.output_root(cfg)):
            if p.get("legacy") or p["folder"] in targets or p["folder"] in known:
                continue
            if publishing.read_state(p["folder"]).get("enabled"):
                targets.append(p["folder"])
        # shared comments (D1 + site worker); publishing still works without them
        live, live_error = setup_live(cfg, client, site, log)
        code = page_code()
        # pages built before sharing was on carry no API address, pages built by an older app version look old:
        # rebuild them all
        if (live and not site.meta.get("live")) or site.meta.get("code") != code:
            for p in site.meta["projects"].values():
                if p["dir"] not in targets and publishing.read_state(p["dir"]).get("enabled"):
                    targets.append(p["dir"])
        site.meta["live"] = bool(live)
        site.meta["live_error"] = live_error
        stage = "ページ作成"
        built = {}
        for d in targets:
            publishing.write_state(d, status="building", error="")
            try:
                slug, stats = site.build_project(d, live=bool(live))
                built[d] = (slug, stats)
                publishing.write_state(d, slug=slug)
            except Exception as e:
                log.error("公開用ページを作れません %s: %s", d, e)
                publishing.write_state(d, status="error", error="ページの作成に失敗: %s" % e)
        fresh = len(built) == len(targets)  # every page from this code (else tried again next time)
        site.write_index()
        site.save()
        files = site.files()
        if len(files) > MAX_ASSET_COUNT:
            raise PublishError("ファイル数が Cloudflare Pages の上限（%d）を超えます: %d" % (MAX_ASSET_COUNT, len(files)))
        big = [k for k, p in files.items() if os.path.getsize(p) > MAX_ASSET_SIZE]
        if big:
            raise PublishError("25 MiB を超えるファイルは公開できません（3D の最大面数を下げてください）: %s" % big[0])
        stage = "アップロード"
        for d in built:
            publishing.write_state(d, status="uploading")
        hashes = site.hashes(files)
        sent = client.upload({h: files[k] for k, h in hashes.items()},
                             progress=lambda n, t: log.info("アップロード %d / %d", n, t))
        with open(WORKER, "r", encoding="utf-8") as f:
            worker = f.read() if live else None
        stage = "デプロイ"
        dep = client.wait(client.deploy(hashes, worker=worker))
        if fresh:  # only once the new pages are live: a failed upload is retried at the next server start
            site.meta["code"] = code
            site.save()
        stage = "コメント同期"
        if live:   # local reviews (also those made before sharing was on) go up to the site
            d1 = reviews_cloud.D1(client.account, client.token, live, api=client.api)
            for d, (slug, _) in built.items():
                try:
                    reviews_cloud.sync(d, d1, slug)
                except (reviews_cloud.CloudError, OSError) as e:
                    log.error("コメントを公開サイトへ送れません %s: %s", d, e)
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for d, (slug, stats) in built.items():
            publishing.write_state(d, status="published", error="", url=url + slug + "/", published=now,
                                   models=stats["models"], meshes=stats["meshes"])
        total = sum(os.path.getsize(p) for p in files.values())
        log.info("公開しました: %s（%d ファイル中 %d を送信、%.1f MB、%.0f 秒、deployment %s）",
                 url, len(files), sent, total / 1e6, time.time() - t0, dep.get("id"))
        if live_error:
            log.warning("コメントの共有は無効です: %s", live_error)
        result = {"status": "done", "url": url, "projects": [built[d][0] for d in built], "removed": removed,
                  "live": bool(live), "live_error": live_error,
                  "files": len(files), "sent": sent, "bytes": total, "elapsed": time.time() - t0}
    except Exception as e:
        msg = "%s: %s" % (stage, str(e) or repr(e))
        log.exception("公開に失敗しました（%s）", stage)
        for d in targets:
            publishing.write_state(d, status="error", error=msg)
        result = {"status": "error", "error": msg, "projects": [], "elapsed": time.time() - t0}
    _notify(cfg, result, targets, log)
    return result


def setup_live(cfg, client, site, log):
    """Database for shared comments: (database id, None) or (None, reason). Never raises."""
    name = "ghde-reviews-" + publishing.settings(cfg)["pages_project"].strip()
    try:
        db = client.ensure_d1(name)
        reviews_cloud.setup_schema(reviews_cloud.D1(client.account, client.token, db, api=client.api))
        if client.bind_d1(db):
            log.info("D1 データベース %s をサイトに接続しました", name)
        site.meta["d1"] = {"id": db, "name": name}
        return db, None
    except (CloudflareError, reviews_cloud.CloudError) as e:
        status = getattr(e, "status", None)
        reason = str(e)
        if status in (401, 403) or "D1" in reason and "権限" in reason:
            reason = "API トークンに「アカウント / D1 / 編集」の権限がありません（Cloudflare でトークンに追加してください）"
        site.meta.pop("d1", None)
        return None, reason


def _notify(cfg, result, targets, log):
    """Webhook (the same channel as the generation notices), only for runs that published something."""
    opts = notifications.settings(cfg)
    if opts["webhook_kind"] == "none" or not opts["webhook_url"] or not targets:
        return
    names = [projects.read_project_json(d).get("project_name") or os.path.basename(d) for d in targets]
    if result["status"] == "done":
        title = "GH Design Explorer: Web 公開完了"
        first = publishing.read_state(targets[0]).get("url") or result["url"]
        message = "プロジェクト: %s\n%s" % ("、".join(names), first)
        url = first
    else:
        title = "GH Design Explorer: Web 公開エラー"
        message = "プロジェクト: %s\nエラー: %s" % ("、".join(names), result.get("error"))
        url = None
    try:
        notifications.send_webhook(opts["webhook_kind"], opts["webhook_url"], title, message,
                                   {"project_name": "、".join(names), "url": url, "status": result["status"]})
    except Exception as e:
        log.error("Webhook 通知に失敗: %s", e)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Publish projects to Cloudflare Pages")
    ap.add_argument("dirs", nargs="*", help="project folders to rebuild and upload")
    ap.add_argument("--enable", action="append", default=[], help="publish this project folder")
    ap.add_argument("--disable", action="append", default=[], help="stop publishing this project folder")
    ap.add_argument("--check", action="store_true", help="only test the settings / token")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.check:
        try:
            url, deployed = check(cfg, details=True)
            print("OK:", url if deployed else url + " （まだ何も公開していないため、開くとエラー 522 になります。"
                  "コンタクトシートの［Web 公開］でプロジェクトを公開してください）")
            return 0
        except PublishError as e:
            print("ERROR:", e)
            return 1
    r = publish(cfg, rebuild=a.dirs, enable=a.enable, disable=a.disable)
    if r["status"] == "done":
        print("公開しました: %s（%d ファイル中 %d を送信）" % (r["url"], r["files"], r["sent"]))
    elif r["status"] == "queued":
        print("別の公開処理が実行中のため予約しました")
    else:
        print("ERROR:", r["error"])
    return 0 if r["status"] != "error" else 1


if __name__ == "__main__":
    sys.exit(main())
