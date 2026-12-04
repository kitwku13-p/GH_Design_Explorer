"""Completion messages and webhook delivery (no Rhino dependency, testable in CPython).

Supported webhook kinds:
  discord  {"content": text}
  slack    {"text": text}
  ntfy     plain-text body to https://ntfy.sh/<topic> (or a self-hosted server); title/click via query
  json     {"title", "message", "project", "url", "ok", "failed", "planned", "status"}
"""
import json
import time
import urllib.parse
import urllib.request

KINDS = ("none", "discord", "slack", "ntfy", "json")
DEFAULTS = {"rhino_popup": True, "windows": True, "sound": True, "webhook_kind": "none", "webhook_url": ""}


def settings(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("notify") or {})
    return out


def _fmt_elapsed(sec):
    sec = int(sec or 0)
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


def run_status(base, t0, done, total, now=None):
    """Live status of a run: base + done / total, seconds per model, remaining seconds and ETA (epoch)."""
    now = now or time.time()
    st = dict(base, done=done, total=total, started=t0, elapsed=now - t0, updated=now)
    if done > 0:
        st["sec_per_model"] = (now - t0) / done   # average since the start, so one slow model does not swing it
        st["remaining"] = st["sec_per_model"] * max(total - done, 0)
        st["eta"] = now + st["remaining"]
    return st


def progress_text(st):
    """'12 / 50（24%）  8.3 秒/モデル  残り 6:38（14:32 完了予定）'"""
    done, total = st.get("done", 0), st.get("total", 0)
    out = "%d / %d（%d%%）" % (done, total, 100 * done // total if total else 0)
    if st.get("sec_per_model"):
        out += "  %.1f 秒/モデル" % st["sec_per_model"]
    if st.get("eta"):
        out += "  残り %s（%s 完了予定）" % (_fmt_elapsed(st["remaining"]), time.strftime("%H:%M", time.localtime(st["eta"])))
    if st.get("eta_basis"):
        out += "\n見積もり: " + st["eta_basis"]
    return out


def summary(result):
    """(title, message) for a finished run. result keys: project_name, ok, failed, planned,
    status (done/stopped/error), error, elapsed, url, folder."""
    status = result.get("status")
    if result.get("kind") in ("metrics", "meshes", "update"):
        what = result.get("label") or ("評価指標" if result["kind"] == "metrics" else "3Dメッシュ")
        verb = "の計算" if result["kind"] == "metrics" and what == "評価指標" else (
            "：" if result["kind"] == "update" else "の作成")
        head = {"done": what + verb + "完了", "stopped": what + verb + "を停止しました",
                "error": what + verb + "エラー"}.get(status, what + verb + "終了")
    else:
        head = {"done": "生成完了", "stopped": "生成を停止しました", "error": "生成エラー"}.get(status, "生成終了")
    title = "GH Design Explorer: %s" % head
    lines = ["プロジェクト: %s" % (result.get("project_name") or "-")]
    if status == "error":
        lines.append("エラー: %s" % (result.get("error") or "不明"))
    else:
        lines.append("成功 %d / 失敗 %d（予定 %d）  所要 %s" % (
            result.get("ok", 0), result.get("failed", 0), result.get("planned", 0),
            _fmt_elapsed(result.get("elapsed"))))
    if result.get("url"):
        lines.append(result["url"])
    return title, "\n".join(lines)


def build_request(kind, url, title, message, result=None):
    """Return (url, body bytes, headers) for a webhook kind."""
    if kind not in KINDS or kind == "none":
        raise ValueError("未対応の通知先: %s" % kind)
    url = (url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Webhook の URL は http:// または https:// で始めてください")
    headers = {"User-Agent": "GH-Design-Explorer"}
    if kind == "ntfy":
        q = {"title": title}
        if result and result.get("url"):
            q["click"] = result["url"]
        sep = "&" if "?" in url else "?"
        return (url + sep + urllib.parse.urlencode(q), message.encode("utf-8"),
                dict(headers, **{"Content-Type": "text/plain; charset=utf-8"}))
    if kind == "discord":
        body = {"content": "**%s**\n%s" % (title, message)}
    elif kind == "slack":
        body = {"text": "*%s*\n%s" % (title, message)}
    else:
        r = result or {}
        body = {"title": title, "message": message, "project": r.get("project_name"), "url": r.get("url"),
                "folder": r.get("folder"), "ok": r.get("ok"), "failed": r.get("failed"),
                "planned": r.get("planned"), "status": r.get("status")}
    return url, json.dumps(body, ensure_ascii=False).encode("utf-8"), \
        dict(headers, **{"Content-Type": "application/json; charset=utf-8"})


def send_webhook(kind, url, title, message, result=None, timeout=10):
    """POST the notification; raises on network / HTTP errors."""
    target, data, headers = build_request(kind, url, title, message, result)
    req = urllib.request.Request(target, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status >= 300:
            raise IOError("HTTP %d" % r.status)
        return r.status
