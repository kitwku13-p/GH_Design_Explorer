"""Completion notifications inside Rhino: command line, popup window, Windows
notification, sound and (optionally) a webhook to an external app.

Call notify_finished() from any thread; UI work is marshalled to the UI thread
and the webhook is sent on a background thread. A failing channel never
affects the others.
"""
import os
import threading
import webbrowser

import System
import Rhino
import Eto.Drawing as ed
import Eto.Forms as ef

from common import notifications
from rhino_bridge import _state


def _ui(fn):
    Rhino.RhinoApp.InvokeOnUiThread(System.Action(fn))


def _safe(log, what, fn):
    try:
        fn()
    except Exception as e:
        if log:
            log.error("通知 (%s) に失敗: %s", what, e)


# ------------------------------------------------------------------ channels
def _sound(ok):
    import winsound
    winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)


def _windows_toast(title, message, url):
    """Windows notification (balloon -> shown as a toast on Windows 10/11). Click opens the URL."""
    import clr
    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
    import System.Windows.Forms as wf
    import System.Drawing as sd

    old = getattr(_state, "tray_icon", None)
    if old is not None:
        try:
            old.Visible = False
            old.Dispose()
        except Exception:
            pass
    icon = wf.NotifyIcon()
    icon.Icon = sd.SystemIcons.Information
    icon.Text = "GH Design Explorer"
    icon.Visible = True
    if url:
        icon.BalloonTipClicked += lambda s, e: webbrowser.open(url)
    icon.ShowBalloonTip(10000, title, message[:250], wf.ToolTipIcon.Info)
    _state.tray_icon = icon  # keep alive; removed when the next notification is shown

    def hide():
        try:
            icon.Visible = False
            icon.Dispose()
            if getattr(_state, "tray_icon", None) is icon:
                _state.tray_icon = None
        except Exception:
            pass
    t = threading.Timer(30.0, lambda: _ui(hide))
    t.daemon = True
    t.start()


def _popup(title, message, result):
    old = getattr(_state, "notice", None)
    if old is not None:
        try:
            old.Close()
        except Exception:
            pass
    f = ef.Form()
    f.Title = title
    f.Topmost = True
    f.Resizable = False
    f.Owner = Rhino.UI.RhinoEtoApp.MainWindow
    head = ef.Label()
    head.Text = title.replace("GH Design Explorer: ", "")
    head.Font = ed.Font(ed.SystemFont.Bold, 14)
    head.TextColor = {"error": ed.Colors.Firebrick, "stopped": ed.Color.FromArgb(214, 120, 0)}.get(
        result.get("status"), ed.Color.FromArgb(46, 158, 91))
    body = ef.Label()
    # the URL is reachable through the button; keep the popup text short
    body.Text = "\n".join(l for l in message.splitlines() if not l.startswith("http"))
    body.Wrap = ef.WrapMode.Word
    body.Width = 420

    def button(text, fn):
        b = ef.Button()
        b.Text = text
        b.Width = 28 + sum(15 if ord(ch) > 0xFF else 8 for ch in text)  # Eto does not grow buttons for CJK text
        b.Click += lambda s, e: fn()
        return b

    buttons = ef.StackLayout()
    buttons.Orientation = ef.Orientation.Horizontal
    buttons.Spacing = 8
    if result.get("url"):
        buttons.Items.Add(ef.StackLayoutItem(button("コンタクトシートを開く", lambda: webbrowser.open(result["url"]))))
    if result.get("folder") and os.path.isdir(result["folder"]):
        buttons.Items.Add(ef.StackLayoutItem(button("フォルダを開く", lambda: os.startfile(result["folder"]))))
    buttons.Items.Add(ef.StackLayoutItem(button("閉じる", f.Close)))
    layout = ef.StackLayout()
    layout.Padding = ed.Padding(16)
    layout.Spacing = 10
    for c in (head, body, buttons):
        layout.Items.Add(ef.StackLayoutItem(c))
    f.Content = layout
    f.Closed += lambda s, e: setattr(_state, "notice", None) if getattr(_state, "notice", None) is f else None
    _state.notice = f
    f.Show()
    try:
        area = ef.Screen.PrimaryScreen.WorkingArea
        f.Location = ed.Point(int(area.Right - f.Width - 24), int(area.Bottom - f.Height - 24))
    except Exception:
        pass


# ------------------------------------------------------------------ entry points
def notify_finished(cfg, result, log=None):
    """result: project_name, folder, url, ok, failed, planned, status, error, elapsed."""
    opts = notifications.settings(cfg)
    title, message = notifications.summary(result)
    ok = result.get("status") == "done" and not result.get("failed")

    def on_ui():
        _safe(log, "コマンドライン", lambda: Rhino.RhinoApp.WriteLine("[GHDE] %s / %s" % (title, message.replace("\n", " / "))))
        if opts["rhino_popup"]:
            _safe(log, "ポップアップ", lambda: _popup(title, message, result))
        if opts["windows"]:
            _safe(log, "Windows 通知", lambda: _windows_toast(title, message, result.get("url")))
        if opts["sound"]:
            _safe(log, "サウンド", lambda: _sound(ok))
    _ui(on_ui)

    if opts["webhook_kind"] != "none" and opts["webhook_url"]:
        def send():
            try:
                notifications.send_webhook(opts["webhook_kind"], opts["webhook_url"], title, message, result)
                if log:
                    log.info("Webhook 通知を送信しました (%s)", opts["webhook_kind"])
            except Exception as e:
                if log:
                    log.error("Webhook 通知に失敗 (%s): %s", opts["webhook_kind"], e)
        threading.Thread(target=send, name="ghde-webhook", daemon=True).start()
    return title, message


def send_test(cfg, log=None):
    """Panel's test button: same channels with a sample result."""
    from common import projects
    sample = {"project_name": "%s（テスト通知）" % cfg.get("project_name", "project"), "status": "done",
              "ok": 3, "failed": 0, "planned": 3, "elapsed": 21, "url": projects.web_base_url(cfg) + "/",
              "folder": projects.output_root(cfg)}
    return notify_finished(cfg, sample, log)
