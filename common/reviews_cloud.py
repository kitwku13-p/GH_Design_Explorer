"""Live review sharing between the local web UI and the published site (Cloudflare D1).

The published site's worker (web_explorer/worker/_worker.js) stores visitors' comments and
ratings in a D1 database. The local web server talks to the same database through the
Cloudflare REST API with the publishing token, and keeps <project>/reviews.json in step:

  sync()          two-way merge (newer `updated` wins; deletions travel as tombstones)
  push_comment()  / push_rating()   write one local change straight away

Active for a project when it is published (publish.json "enabled" + "slug") and the site has a
database (site.json "d1"). No third-party imports.
"""
import json
import os
import urllib.error
import urllib.request

from common import publishing, reviews

API = "https://api.cloudflare.com/client/v4"
BINDING = "DB"
STATUS_TABLE = "CREATE TABLE IF NOT EXISTS status (id TEXT PRIMARY KEY, data TEXT NOT NULL, updated TEXT)"
STATUS_KEYS = ("status", "label", "project_name", "public_url", "done", "total", "ok", "failed", "started", "elapsed",
               "updated", "sec_per_model", "remaining", "eta", "eta_basis")  # no free text: messages can hold local paths
SCHEMA = [
    "CREATE TABLE IF NOT EXISTS comments (id TEXT PRIMARY KEY, slug TEXT NOT NULL, model TEXT NOT NULL, "
    "target TEXT NOT NULL, criterion TEXT, text TEXT NOT NULL, author TEXT, email TEXT, created TEXT, updated TEXT, "
    "resolved INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, edit_key TEXT)",
    "CREATE INDEX IF NOT EXISTS comments_slug ON comments (slug)",
    "CREATE TABLE IF NOT EXISTS ratings (slug TEXT NOT NULL, model TEXT NOT NULL, criterion TEXT NOT NULL, "
    "author TEXT NOT NULL, score INTEGER NOT NULL, updated TEXT, edit_key TEXT, PRIMARY KEY (slug, model, criterion, author))",
    STATUS_TABLE,
    # the worker's write limit per visitor (hashed address, kept for minutes)
    "CREATE TABLE IF NOT EXISTS hits (key TEXT NOT NULL, at INTEGER NOT NULL)",
    "CREATE INDEX IF NOT EXISTS hits_key ON hits (key, at)",
]


class CloudError(Exception):
    pass


class D1:
    def __init__(self, account_id, token, database_id, api=API, timeout=20):
        self.account, self.token, self.db = account_id.strip().lower(), token, database_id
        self.api, self.timeout = api.rstrip("/"), timeout

    def batch(self, statements):
        """statements: [(sql, params)]; returns one result-row list per statement."""
        body = {"batch": [{"sql": sql, "params": [_param(p) for p in params]} for sql, params in statements]}
        url = "%s/accounts/%s/d1/database/%s/query" % (self.api, self.account, self.db)
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                                              "User-Agent": "GH-Design-Explorer"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                doc = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                doc = json.loads(e.read().decode("utf-8"))
            except ValueError:
                doc = {}
            msg = "; ".join(str(x.get("message")) for x in doc.get("errors") or []) or "HTTP %d" % e.code
            if e.code in (401, 403):
                msg += "（API トークンに「D1 / 編集」の権限が必要です）"
            raise CloudError(msg)
        except (urllib.error.URLError, OSError) as e:
            raise CloudError("Cloudflare に接続できません: %s" % getattr(e, "reason", e))
        if not doc.get("success", False):
            raise CloudError("; ".join(str(x.get("message")) for x in doc.get("errors") or []) or "D1 の処理に失敗しました")
        return [res.get("results") or [] for res in doc.get("result") or []]

    def query(self, sql, params=()):
        return self.batch([(sql, params)])[0]


def _param(v):
    # the REST API documents string params; SQLite's column affinity turns "1" back into 1
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


# ------------------------------------------------------------------ which projects are live
def site_meta(cfg):
    try:
        with open(os.path.join(publishing.cache_root(cfg), "site.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def connect(cfg, project_dir, api=API):
    """(D1, slug) when this project's comments are shared live with its published page, else None."""
    s = publishing.settings(cfg)
    if not s["enabled"]:
        return None
    st = publishing.read_state(project_dir)
    db = (site_meta(cfg).get("d1") or {}).get("id")
    token = publishing.read_token()
    if not (st.get("enabled") and st.get("slug") and db and token):
        return None
    return D1(s["account_id"], token, db, api=api), st["slug"]


def push_status(cfg, run, api=API):
    """Share the progress of a run with the published site (status.html). False when publishing is off.

    Only STATUS_KEYS go up: no local paths or 127.0.0.1 links on the public site."""
    s = publishing.settings(cfg)
    db = (site_meta(cfg).get("d1") or {}).get("id")
    token = publishing.read_token()
    if not (s["enabled"] and db and token):
        return False
    data = json.dumps({k: run[k] for k in STATUS_KEYS if k in run}, ensure_ascii=False)
    D1(s["account_id"], token, db, api=api).batch([   # the table may predate this feature: create it on the way
        (STATUS_TABLE, []),
        ("INSERT INTO status (id, data, updated) VALUES ('run', ?, ?) "
         "ON CONFLICT (id) DO UPDATE SET data = excluded.data, updated = excluded.updated", [data, reviews.now()])])
    return True


# ------------------------------------------------------------------ rows <-> local records
def _comment_from_row(r):
    try:
        target = json.loads(r.get("target") or "{}") or {"kind": "model"}
    except ValueError:
        target = {"kind": "model"}
    return {"id": r["id"], "model": r["model"], "target": target, "criterion": r.get("criterion") or None,
            "text": r.get("text") or "", "author": r.get("author") or "匿名", "created": r.get("created"),
            "updated": r.get("updated"), "resolved": bool(int(r.get("resolved") or 0))}


def push_comment(d1, slug, c, deleted=False):
    d1.query(
        "INSERT INTO comments (id, slug, model, target, criterion, text, author, email, created, updated, resolved, deleted, edit_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, '') ON CONFLICT (id) DO UPDATE SET model = excluded.model, "
        "target = excluded.target, criterion = excluded.criterion, text = excluded.text, author = excluded.author, "
        "updated = excluded.updated, resolved = excluded.resolved, deleted = excluded.deleted "
        "WHERE comments.slug = excluded.slug",  # an id from another project's site is never written over
        [c["id"], slug, c["model"], json.dumps(c.get("target") or {"kind": "model"}, ensure_ascii=False),
         c.get("criterion"), c.get("text") or "", c.get("author") or "匿名", c.get("created") or reviews.now(),
         c.get("updated") or reviews.now(), 1 if c.get("resolved") else 0, 1 if deleted else 0])


def push_rating(d1, slug, r):
    """score 0 = cleared (kept as a tombstone so the clearing reaches the other side)."""
    d1.query(
        "INSERT INTO ratings (slug, model, criterion, author, score, updated) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (slug, model, criterion, author) DO UPDATE SET score = excluded.score, updated = excluded.updated "
        "WHERE COALESCE(ratings.edit_key, '') = ''",  # a visitor's rating is theirs to change (as in the worker)
        [slug, r["model"], r["criterion"], r["author"], int(r.get("score") or 0), r.get("updated") or reviews.now()])


def sync(project_dir, d1, slug):
    """Two-way merge of reviews.json and the site's database. Returns the merged local doc."""
    rows_c, rows_r = d1.batch([("SELECT * FROM comments WHERE slug = ?", [slug]),
                               ("SELECT * FROM ratings WHERE slug = ?", [slug])])
    pushes = []

    def merge(doc):
        local = {c["id"]: c for c in doc["comments"]}
        remote_ids = set()
        for row in rows_c:
            rid = row.get("id")
            remote_ids.add(rid)
            mine = local.get(rid)
            if int(row.get("deleted") or 0):
                if mine is not None and reviews.ts(row.get("updated")) >= reviews.ts(mine.get("updated")):
                    doc["comments"].remove(mine)
                elif mine is not None:                    # edited here after it was deleted there: keep, re-share
                    pushes.append(("c", mine))
                continue
            theirs = _comment_from_row(row)
            if mine is None:
                doc["comments"].append(theirs)
            elif reviews.ts(theirs["updated"]) > reviews.ts(mine.get("updated")):
                mine.update(theirs)
            elif reviews.ts(mine.get("updated")) > reviews.ts(theirs["updated"]) or                     any(mine.get(k) != theirs[k] for k in ("text", "resolved", "criterion", "target")):
                pushes.append(("c", mine))   # newer here, or a same-second edit: this side wins
        pushes.extend(("c", c) for c in doc["comments"] if c["id"] not in remote_ids)

        key = lambda r: (r.get("model"), r.get("criterion"), r.get("author"))  # noqa: E731
        local_r = {key(r): r for r in doc["ratings"]}
        seen = set()
        for row in rows_r:
            k = key(row)
            seen.add(k)
            mine = local_r.get(k)
            score = int(row.get("score") or 0)
            if mine is None:
                if score > 0:
                    doc["ratings"].append({"model": k[0], "criterion": k[1], "author": k[2], "score": score,
                                           "updated": row.get("updated")})
            elif reviews.ts(row.get("updated")) > reviews.ts(mine.get("updated")):
                if score > 0:
                    mine.update(score=score, updated=row.get("updated"))
                else:
                    doc["ratings"].remove(mine)
            elif reviews.ts(mine.get("updated")) > reviews.ts(row.get("updated")) or score != mine.get("score"):
                pushes.append(("r", mine))
        pushes.extend(("r", r) for k, r in local_r.items() if k not in seen)
        return doc

    doc = reviews.update(project_dir, merge)
    for kind, item in pushes:
        (push_comment if kind == "c" else push_rating)(d1, slug, item)
    return doc


def setup_schema(d1):
    d1.batch([(sql, []) for sql in SCHEMA])
    if not any(c.get("name") == "edit_key" for c in d1.query("PRAGMA table_info(ratings)")):
        d1.query("ALTER TABLE ratings ADD COLUMN edit_key TEXT")   # databases made before ratings had owners
