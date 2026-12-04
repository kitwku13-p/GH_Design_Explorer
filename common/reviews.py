"""Design reviews: comments (on a model, an image or a pin in an image) and 1-5 ratings per criterion.

Stored per project in <project>/reviews.json:

  {"version": 1,
   "criteria": [{"id", "label", "group", "description", "enabled"}],
   "comments": [{"id", "model", "target", "criterion", "text", "author", "created", "updated", "resolved"}],
   "ratings":  [{"model", "criterion", "author", "score", "updated"}]}

target: {"kind": "model"} | {"kind": "image", "view": v} | {"kind": "pin", "view": v, "x": 0..1, "y": 0..1}
(pin position as a fraction of the image width / height, so it survives any display size).

The criteria list is open-ended: the default set enables 意匠性 and carries disabled
templates for structure, environment, cost, regulations and constructability; projects
can switch them on, rename them or add their own. Shared (read-only) pages cannot write
here; their reviewers export a JSON file that merge() takes in (deduplicated by id).
No third-party imports (used by the web server and the tests).
"""
import copy
import datetime
import hashlib
import json
import os
import re
import threading
import uuid

FILE = "reviews.json"
VERSION = 1
MAX_TEXT = 4000
MAX_NAME = 60
DEFAULT_CRITERIA = [
    {"id": "design", "label": "意匠性", "group": "意匠", "enabled": True,
     "description": "形態・空間・周辺との関係など、案の意匠的な魅力"},
    {"id": "structure", "label": "構造", "group": "構造", "enabled": False,
     "description": "架構の合理性、たわみ・応力の余裕"},
    {"id": "environment", "label": "環境", "group": "環境", "enabled": False,
     "description": "日射・通風・雨水・熱環境"},
    {"id": "cost", "label": "経済性", "group": "経済性", "enabled": False,
     "description": "材料量・工事費・維持費"},
    {"id": "regulation", "label": "法規", "group": "法規", "enabled": False,
     "description": "高さ・斜線・建蔽率・避難など"},
    {"id": "construction", "label": "施工性", "group": "施工性", "enabled": False,
     "description": "型枠・部材の繰り返し・施工手順"},
]
_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
_LOCK = threading.Lock()


class ReviewError(ValueError):
    pass


def now():
    """Local time with its UTC offset (comparable with the UTC times written by the published site)."""
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def ts(value):
    """Epoch seconds of a stored time ("...+09:00", "...Z" or naive = local time); 0 if unreadable."""
    try:
        d = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if d.tzinfo is None:
        d = d.astimezone()
    return d.timestamp()


def empty():
    return {"version": VERSION, "criteria": copy.deepcopy(DEFAULT_CRITERIA), "comments": [], "ratings": []}


def load(project_dir):
    try:
        with open(os.path.join(project_dir, FILE), "r", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return empty()
    out = empty()
    if isinstance(doc.get("criteria"), list) and doc["criteria"]:
        out["criteria"] = doc["criteria"]
    out["comments"] = [c for c in doc.get("comments") or [] if isinstance(c, dict)]
    out["ratings"] = [r for r in doc.get("ratings") or [] if isinstance(r, dict)]
    return out


def save(project_dir, doc):
    path = os.path.join(project_dir, FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _update(project_dir, fn):
    """Load, change and save under one lock (the web server handles requests on several threads)."""
    with _LOCK:
        doc = load(project_dir)
        result = fn(doc)
        save(project_dir, doc)
        return result


update = _update


# ------------------------------------------------------------------ validation
def _text(v, limit, what, required=False):
    v = (v or "").strip() if isinstance(v, str) else ""
    if required and not v:
        raise ReviewError("%sを入力してください" % what)
    if len(v) > limit:
        raise ReviewError("%sが長すぎます（%d 文字まで）" % (what, limit))
    return v


def _target(t):
    t = t if isinstance(t, dict) else {"kind": "model"}
    kind = t.get("kind")
    if kind == "model":
        return {"kind": "model"}
    view = _text(t.get("view"), 80, "画像")
    if not view:
        raise ReviewError("画像（視点）が指定されていません")
    if kind == "image":
        return {"kind": "image", "view": view}
    if kind == "pin":
        try:
            x, y = float(t.get("x")), float(t.get("y"))
        except (TypeError, ValueError):
            raise ReviewError("ピンの位置が不正です")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ReviewError("ピンの位置が画像の外です")
        return {"kind": "pin", "view": view, "x": round(x, 4), "y": round(y, 4)}
    raise ReviewError("コメントの対象が不正です")


def _criterion(doc, cid, allow_none=True):
    if cid in (None, ""):
        if allow_none:
            return None
        raise ReviewError("評価軸を選んでください")
    if not any(c["id"] == cid for c in doc["criteria"]):
        raise ReviewError("評価軸がありません: %s" % cid)
    return cid


def _model(m):
    m = _text(m, 80, "案")
    if not m or m != os.path.basename(m):
        raise ReviewError("案が指定されていません")
    return m


def clean_criteria(items):
    """Validate an edited criteria list (order kept; ids unique; at least one)."""
    if not isinstance(items, list) or not items:
        raise ReviewError("評価軸が 1 つもありません")
    out, seen = [], set()
    for c in items:
        if not isinstance(c, dict):
            raise ReviewError("評価軸の形式が不正です")
        cid = (c.get("id") or "").strip()
        if not _ID.match(cid):
            raise ReviewError("評価軸の ID は英字で始まる半角英数字・ハイフン・下線にしてください: %r" % cid)
        if cid in seen:
            raise ReviewError("評価軸の ID が重複しています: %s" % cid)
        seen.add(cid)
        out.append({"id": cid, "label": _text(c.get("label"), MAX_NAME, "評価軸の名前", required=True),
                    "group": _text(c.get("group"), MAX_NAME, "分類"),
                    "description": _text(c.get("description"), 300, "説明"),
                    "enabled": bool(c.get("enabled", True))})
    return out


# ------------------------------------------------------------------ operations
def put_comment(project_dir, data):
    """Create (no id) or edit (id) a comment; data["delete"] removes it. Returns the comment (or None)."""
    def fn(doc):
        cid = data.get("id")
        if cid:
            cur = next((c for c in doc["comments"] if c.get("id") == cid), None)
            if cur is None:
                raise ReviewError("コメントが見つかりません（他の人が削除した可能性があります）")
            if data.get("delete"):
                doc["comments"].remove(cur)
                return None
            if "text" in data:
                cur["text"] = _text(data["text"], MAX_TEXT, "コメント", required=True)
            if "criterion" in data:
                cur["criterion"] = _criterion(doc, data["criterion"])
            if "resolved" in data:
                cur["resolved"] = bool(data["resolved"])
            cur["updated"] = now()
            return cur
        c = {"id": uuid.uuid4().hex, "model": _model(data.get("model")), "target": _target(data.get("target")),
             "criterion": _criterion(doc, data.get("criterion")),
             "text": _text(data.get("text"), MAX_TEXT, "コメント", required=True),
             "author": _text(data.get("author"), MAX_NAME, "名前") or "匿名",
             "created": now(), "updated": now(), "resolved": False}
        doc["comments"].append(c)
        return c
    return _update(project_dir, fn)


def put_rating(project_dir, data):
    """Set (score 1-5) or clear (score null/0) one reviewer's rating of a model on a criterion."""
    def fn(doc):
        model = _model(data.get("model"))
        crit = _criterion(doc, data.get("criterion"), allow_none=False)
        author = _text(data.get("author"), MAX_NAME, "名前") or "匿名"
        score = data.get("score")
        doc["ratings"] = [r for r in doc["ratings"]
                          if not (r.get("model") == model and r.get("criterion") == crit and r.get("author") == author)]
        if score in (None, 0, "0", ""):
            return None
        try:
            score = int(score)
        except (TypeError, ValueError):
            raise ReviewError("評価は 1〜5 で指定してください")
        if not 1 <= score <= 5:
            raise ReviewError("評価は 1〜5 で指定してください")
        r = {"model": model, "criterion": crit, "author": author, "score": score, "updated": now()}
        doc["ratings"].append(r)
        return r
    return _update(project_dir, fn)


def put_criteria(project_dir, items):
    clean = clean_criteria(items)

    def fn(doc):
        doc["criteria"] = clean
        return clean
    return _update(project_dir, fn)


def merge(project_dir, payload):
    """Take in a review file exported from a shared page. Returns counts {comments, ratings, skipped}.
    Only adds: a file names its author freely, so it never changes a comment or rating that is already here."""
    if not isinstance(payload, dict) or not isinstance(payload.get("comments", []), list) \
            or not isinstance(payload.get("ratings", []), list):
        raise ReviewError("レビューファイルの形式が不正です")

    def fn(doc):
        known = {c["id"]: c for c in doc["comments"] if c.get("id")}
        crit_ids = {c["id"] for c in doc["criteria"]}
        added = rated = skipped = 0
        stamp_now = now()
        def clamp(v):   # check what is stored; unreadable or future times (they would win every merge) become now
            s = str(v or "")[:32]
            return s if 0 < ts(s) <= ts(stamp_now) else stamp_now
        for raw in payload.get("comments") or []:
            try:
                rid = str(raw.get("id", ""))
                if rid in known:  # e.g. our own export taken back in
                    continue
                # a file's id is never used as is: it could be a comment on the published site that is not here
                # (not synced yet, or deleted there), which the next sync would then overwrite. A hash keeps the
                # same file from adding twice and cannot be steered onto an existing id.
                c = {"id": "imp-" + hashlib.sha256(rid.encode("utf-8")).hexdigest()[:32]
                     if re.match(r"^[A-Za-z0-9_-]{8,64}$", rid) else uuid.uuid4().hex,
                     "model": _model(raw.get("model")), "target": _target(raw.get("target")),
                     "criterion": raw.get("criterion") if raw.get("criterion") in crit_ids else None,
                     "text": _text(raw.get("text"), MAX_TEXT, "コメント", required=True),
                     "author": _text(raw.get("author"), MAX_NAME, "名前") or "匿名",
                     "created": clamp(raw.get("created")), "updated": clamp(raw.get("updated")),
                     "resolved": bool(raw.get("resolved"))}
            except (ReviewError, KeyError, TypeError):
                skipped += 1
                continue
            if c["id"] not in known:  # the same file again (or a known id) changes nothing
                doc["comments"].append(c)
                known[c["id"]] = c
                added += 1
        index = {(r.get("model"), r.get("criterion"), r.get("author")): r for r in doc["ratings"]}
        for raw in payload.get("ratings") or []:
            try:
                key = (_model(raw.get("model")), raw.get("criterion"), _text(raw.get("author"), MAX_NAME, "名前") or "匿名")
                score = int(raw.get("score"))
                if key[1] not in crit_ids or not 1 <= score <= 5:
                    raise ReviewError("rating")
            except (ReviewError, TypeError, ValueError):
                skipped += 1
                continue
            if key not in index:
                r = {"model": key[0], "criterion": key[1], "author": key[2], "score": score,
                     "updated": clamp(raw.get("updated"))}
                doc["ratings"].append(r)
                index[key] = r
                rated += 1
        return {"comments": added, "ratings": rated, "skipped": skipped}
    return _update(project_dir, fn)


def summary(doc):
    """{model: {"comments": n_open, "comments_all": n, "ratings": {criterion: {"avg", "n"}}}}"""
    out = {}
    for c in doc["comments"]:
        s = out.setdefault(c["model"], {"comments": 0, "comments_all": 0, "ratings": {}})
        s["comments_all"] += 1
        if not c.get("resolved"):
            s["comments"] += 1
    groups = {}
    for r in doc["ratings"]:
        groups.setdefault((r["model"], r["criterion"]), []).append(r["score"])
    for (m, crit), scores in groups.items():
        s = out.setdefault(m, {"comments": 0, "comments_all": 0, "ratings": {}})
        s["ratings"][crit] = {"avg": round(sum(scores) / len(scores), 2), "n": len(scores)}
    return out


def review_metrics(doc, models=()):
    """Map metrics from reviews: "★<label>" = average rating (rated models only),
    "💬コメント数" and "💬<label>" = number of comments (every model in `models`, 0 if none).
    Nothing until the project has a comment or a rating (no empty axes on the map)."""
    if not doc["comments"] and not doc["ratings"]:
        return {}
    out = {m: {} for m in models}
    labels = {c["id"]: c["label"] for c in doc["criteria"] if c.get("enabled")}
    for m, vals in rating_metrics(doc).items():
        out.setdefault(m, {}).update(vals)
    for m in set(out) | {c["model"] for c in doc["comments"]}:
        mine = [c for c in doc["comments"] if c["model"] == m]
        vals = out.setdefault(m, {})
        vals["💬コメント数"] = len(mine)
        for cid, label in labels.items():
            vals["💬" + label] = sum(1 for c in mine if c.get("criterion") == cid)
    return out


def metric_label(name):
    if name.startswith("★"):
        return "評価の平均（1〜5）"
    if name.startswith("💬"):
        return "コメントの件数" + ("（全評価軸）" if name == "💬コメント数" else "（この評価軸）")
    return ""


def rating_metrics(doc):
    """Average ratings as map metrics: {model: {"★<label>": avg}} for enabled criteria."""
    labels = {c["id"]: "★" + c["label"] for c in doc["criteria"] if c.get("enabled")}
    out = {}
    for m, s in summary(doc).items():
        for crit, v in s["ratings"].items():
            if crit in labels:
                out.setdefault(m, {})[labels[crit]] = v["avg"]
    return out
