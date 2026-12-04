"""GH Design Explorer - settings & run panel (Eto, modeless) shown inside Rhino.

Everything the user can set is stored in config.json (backed up before each
save): project name, varied parameters, generation options, views, output
folder, image settings and the web server. Each "生成開始" creates a new
project folder <output folder>/<project name>_<date time>/ holding images/,
logs/ and the browser URL. Generation runs on a background thread through the
in-process bridge, so Rhino stays usable between models.
"""
import json
import os
import re
import socket
import subprocess
import threading
import time
import webbrowser

import System
import Rhino
import Eto.Drawing as ed
import Eto.Forms as ef
import Grasshopper

from common import notifications, projects, publishing, reviews
from common.config import (ROOT, VERSION, get_logger, list_backups, load_config, python_exe, resolve,
                           restore_backup, save_config)
from gh_engine import generate, gh_params
from rhino_bridge import _state, capture, notify, runner, server

PRESETS = [
    ("ISO (南東)", "iso", {"label": "ISO", "direction": [-1, 1, -1], "up": [0, 0, 1]}),
    ("ISO (南西)", "iso_sw", {"label": "ISO-SW", "direction": [1, 1, -1], "up": [0, 0, 1]}),
    ("ISO (北東)", "iso_ne", {"label": "ISO-NE", "direction": [-1, -1, -1], "up": [0, 0, 1]}),
    ("ISO (北西)", "iso_nw", {"label": "ISO-NW", "direction": [1, -1, -1], "up": [0, 0, 1]}),
    ("TOP", "top", {"label": "TOP", "direction": [0, 0, -1], "up": [0, 1, 0]}),
    ("BOTTOM", "bottom", {"label": "BOTTOM", "direction": [0, 0, 1], "up": [0, 1, 0]}),
    ("FRONT", "front", {"label": "FRONT", "direction": [0, 1, 0], "up": [0, 0, 1]}),
    ("BACK", "back", {"label": "BACK", "direction": [0, -1, 0], "up": [0, 0, 1]}),
    ("RIGHT", "right", {"label": "RIGHT", "direction": [-1, 0, 0], "up": [0, 0, 1]}),
    ("LEFT", "left", {"label": "LEFT", "direction": [1, 0, 0], "up": [0, 0, 1]}),
    ("透視 (南東・50mm)", "persp", {"label": "PERSP", "direction": [-1, 1, -0.6], "up": [0, 0, 1],
                                  "projection": "perspective", "lens": 50}),
]
ACTIVE_VIEW = "(アクティブビュー)"
CURRENT_MODE = "(現在の表示モード)"
SHARED_MODE = "(設定タブの表示モード)"
ACTIVE_CANVAS = "(アクティブなキャンバス)"
DEFAULT_TARGET = "GHDE形状"  # the 分析 tab's GH point parameter, chosen first when present


# ------------------------------------------------------------ small Eto helpers
def lbl(text, bold=False):
    c = ef.Label()
    c.Text = text
    c.VerticalAlignment = ef.VerticalAlignment.Center
    if bold:
        c.Font = ed.SystemFonts.Bold()
    return c


# widest text in a form's field column: label column + this + padding stay within the panel's minimum width
TEXT_W = 440


def wrapped(c, width=TEXT_W, path=False):
    """Give a label a width so it wraps: inside a Scrollable an unsized label never wraps, it widens the
    tab into a sideways scroll. A path has no spaces, so it may break anywhere."""
    c.Wrap = ef.WrapMode.Character if path else ef.WrapMode.Word
    c.Width = width
    return c


MODES = ["random", "sequential", "lhs", "grid"]
NEW_PROJECT = "(新しいプロジェクト)"
STOPPING = "停止要求中…（今の案の処理が終わると止まります）\n"


def hint(text, path=False, width=None):
    """Secondary note next to a field: dimmer than the field label it explains. With path / width it wraps
    (a note on its own row); without, it stays one line (a short note beside a field)."""
    c = lbl(text)
    c.TextColor = ed.SystemColors.DisabledText
    return wrapped(c, width or TEXT_W, path) if path or width else c


def clip_lbl(text, px=330):
    """One-line label cut to about px wide ("…"), the whole text as its tooltip: a long slider / output
    description no longer widens the list into a horizontal scroll.
    shortcut: width estimated from the characters (not measured), widen px if the column has more room"""
    used, out = 0, ""
    for ch in text:
        used += 13 if ord(ch) > 0xFF else 7
        if used > px:
            out = out.rstrip() + "…"
            break
        out += ch
    c = lbl(out or text)
    c.ToolTip = text
    return c


def top(c):
    """Label beside a multi-line block: aligned with its first line."""
    c.VerticalAlignment = ef.VerticalAlignment.Top
    return c


def tb(text="", width=None, readonly=False):
    c = ef.TextBox()
    c.Text = "" if text is None else str(text)
    c.ReadOnly = readonly
    if width:
        c.Width = width
    return c


def num(value, lo, hi, dec=0, width=90):
    c = ef.NumericStepper()
    c.DecimalPlaces = dec
    c.MinValue = lo
    c.MaxValue = hi
    c.Value = min(max(float(value), lo), hi)
    c.Width = width
    return c


def chk(text="", checked=False):
    c = ef.CheckBox()
    c.Text = text
    c.Checked = bool(checked)
    return c


def text_width(text):
    """Rough button width: full-width (CJK) characters are about twice as wide as ASCII."""
    return 24 + sum(15 if ord(ch) > 0xFF else 8 for ch in text)


def btn(text, handler, width=None):
    c = ef.Button()
    c.Text = text
    c.Click += handler
    c.Width = width or text_width(text)  # Eto does not grow buttons for wide (CJK) text
    return c


def dd(items, selected=0, width=None):
    c = ef.DropDown()
    for it in items:
        c.Items.Add(it)
    c.SelectedIndex = selected if 0 <= selected < len(items) else 0
    if width:
        c.Width = width
    return c


def sel_text(c):
    i = c.SelectedIndex
    return c.Items[i].Text if 0 <= i < c.Items.Count else None


def table(rows, padding=10, scale_last_col=False, filler=True):
    t = ef.TableLayout()
    t.Spacing = ed.Size(6, 6)
    t.Padding = ed.Padding(padding)
    for r in rows:
        tr = ef.TableRow()
        for i, c in enumerate(r):
            tr.Cells.Add(ef.TableCell(c, scale_last_col and i == len(r) - 1))
        t.Rows.Add(tr)
    if filler:
        f = ef.TableRow()
        f.ScaleHeight = True
        t.Rows.Add(f)
    return t


def scroll(content):
    """A long settings tab scrolls instead of cutting off its last rows on a small window."""
    s = ef.Scrollable()
    s.ExpandContentWidth = True
    s.Content = content
    return s


def hstack(*controls):
    s = ef.StackLayout()
    s.Orientation = ef.Orientation.Horizontal
    s.Spacing = 6
    s.VerticalContentAlignment = ef.VerticalAlignment.Center
    for c in controls:
        s.Items.Add(ef.StackLayoutItem(c))
    return s


def ui_call(fn):
    Rhino.RhinoApp.InvokeOnUiThread(System.Action(fn))


def _slug(text, taken):
    base = re.sub(r"[^0-9a-zA-Z_]+", "_", text).strip("_").lower() or "view"
    name, i = base, 2
    while name in taken:
        name, i = "%s_%d" % (base, i), i + 1
    return name


def stop_web_process(proc):
    """Stop the web server incl. the python.exe child that the py.exe launcher starts."""
    if proc is None or proc.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), timeout=10)
    except Exception:
        proc.kill()
    try:
        proc.wait(5)
    except Exception:
        pass


def ensure_web_server(cfg):
    """Start the web server in the background (no browser) unless one is listening.

    Returns "running" (ours, already up), "external" (port used by another
    process; that server is used as is) or "started". Raises on failure to spawn.
    """
    w = cfg["web"]
    host = "127.0.0.1" if w["host"] in ("0.0.0.0", "::") else w["host"]
    proc = getattr(_state, "web_proc", None)
    ours = proc is not None and proc.poll() is None
    if ours and getattr(_state, "web_addr", None) == (w["host"], int(w["port"])):
        return "running"
    if ours:  # host/port changed
        stop_web_process(proc)
        _state.web_proc = None
    if _port_open(host, w["port"]):
        return "external"
    # no stdout/stderr file: a redirected file stays locked while the server runs.
    # The server writes its own log (web.log) line by line.
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    _state.web_proc = subprocess.Popen(
        [python_exe(cfg), "-X", "utf8", os.path.join(ROOT, "web_explorer", "app.py")],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    _state.web_addr = (w["host"], int(w["port"]))
    return "started"


def wait_web_ready(cfg, timeout=10.0):
    """True once the web server accepts connections (False if it exits or times out)."""
    w = cfg["web"]
    host = "127.0.0.1" if w["host"] in ("0.0.0.0", "::") else w["host"]
    end = time.time() + timeout
    while time.time() < end:
        if _port_open(host, w["port"]):
            return True
        proc = getattr(_state, "web_proc", None)
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.25)
    return False


def _port_open(host, port):
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------ the panel
class ExplorerPanel:
    def __init__(self):
        self.cfg = load_config(fallback=True)
        self.log = get_logger("ghde.panel", self.cfg, "panel.log")
        self.param_rows = []      # dicts: guid, check, name, min, max, slider
        self.metric_rows = []     # dicts: key, check, name, agg, scale, out
        self.views = []           # dicts: key, enabled, def
        self.form = ef.Form()
        self.form.Title = "GH Design Explorer v%s" % VERSION
        self.form.ClientSize = ed.Size(760, 540)
        self.form.MinimumSize = ed.Size(640, 420)
        self.form.Resizable = True
        self.form.Owner = Rhino.UI.RhinoEtoApp.MainWindow
        self.form.Closed += self._on_closed

        self.status = lbl("")
        tabs = self.tabs = ef.TabControl()
        # in the order a run is set up (what varies -> what is measured -> what is captured), with the
        # set-once settings (出力 / 通知 / Web 公開) together in the last tab.
        # The list tabs (パラメータ / 評価指標 / 3D) scroll their own lists; the form tabs scroll whole.
        for title, content in (("生成", scroll(self._build_generate())), ("パラメータ", self._build_params()),
                               ("評価指標", self._build_metrics()), ("視点", self._build_views()),
                               ("3D", self._build_3d()), ("分析", scroll(self._build_analysis())),
                               ("設定", self._build_settings())):
            page = ef.TabPage()
            page.Text = title
            page.Content = content
            tabs.Pages.Add(page)
        tabs.SelectedIndexChanged += lambda s, e: self._refresh_update() if tabs.SelectedIndex == 0 else None
        self.btn_save = btn("設定を保存 *", self._on_save)  # sized for the mark it gets with unsaved edits
        bottom = table([[hstack(self.btn_save, btn("Web を起動 / 開く", self._on_web),
                                btn("プロジェクト一覧", self._on_projects), btn("出力フォルダを開く", self._on_open_folder))],
                        [self.status]],
                       padding=8, filler=False)
        root = ef.TableLayout()
        r1 = ef.TableRow(ef.TableCell(tabs, True))
        r1.ScaleHeight = True
        root.Rows.Add(r1)
        root.Rows.Add(ef.TableRow(ef.TableCell(bottom, True)))
        self.form.Content = root
        self.form.Closing += self._on_closing
        self._clean = self._snapshot()
        # "設定を保存 *" while there are unsaved edits (the same test as the question on closing)
        self._dirty_timer = ef.UITimer()
        self._dirty_timer.Interval = 1.0
        self._dirty_timer.Elapsed += self._update_dirty
        self._update_dirty(None, None)
        self._dirty_timer.Start()
        runner.add_listener(self._on_run_event)
        self._refresh_running_state()
        if self.cfg.get("_config_error"):
            self.log.error(self.cfg["_config_error"])
            self._say("config.json が壊れているためバックアップの設定を表示しています。［設定を保存］で修復されます（詳細は panel.log）", True)

    def show(self):
        # keep the whole window (incl. the bottom buttons) on the screen
        area = ef.Screen.PrimaryScreen.WorkingArea
        h = min(self.form.ClientSize.Height, int(area.Height) - 80)
        self.form.ClientSize = ed.Size(self.form.ClientSize.Width, h)
        self.form.Location = ed.Point(int(area.X) + 40, int(area.Y) + 30)
        self.form.Show()

    # ---------------------------------------------------------- tab: 生成
    def _build_generate(self):
        g = self.cfg["generation"]
        self.project_name = tb(self.cfg.get("project_name", "project"), width=240)
        self.project_preview = hint("", path=True)
        self.project_name.TextChanged += self._update_project_preview
        self.add_to = dd([NEW_PROJECT], 0, width=320)  # not saved: a fresh panel always starts a new project
        self._build_update()
        self._fill_add_to()
        self.add_to.SelectedIndexChanged += lambda s, e: self._update_mode()
        docs = [ACTIVE_CANVAS] + self._open_gh_files()
        cur = self.cfg.get("gh_document")
        self.gh_doc = dd(docs, docs.index(cur) if cur in docs else 0, width=320)
        if cur and cur not in docs:
            self.gh_doc.Items.Add(cur)
            self.gh_doc.SelectedIndex = len(docs)
        self.count = num(g.get("count", 10), 1, 100000, 0)
        modes = MODES
        self.mode = dd(["random (ランダム)", "sequential (連番)", "lhs (範囲をむらなく)", "grid (値の一覧)"],
                       modes.index(g["mode"]) if g.get("mode") in modes else 0, width=200)
        self.start = num(g.get("start", 1), -1000000, 1000000, 0)
        self.rng = tb("" if g.get("rng_seed") is None else g.get("rng_seed"), width=90)
        self.allow_dup = chk("同じパラメータの組も生成する", g.get("allow_duplicates"))
        self.restore_after = chk("終了後にパラメータを生成前の値に戻す", g.get("restore_after", True))
        self.mesh_on = chk("3D モデルを保存する（1 モデルあたり約 1〜3 MB 増えます）",
                           self.cfg["capture"].get("mesh", True))
        self.mesh_on.CheckedChanged += self._update_mesh_options
        self.values_only = chk("値だけ生成する（撮影・3D なし。評価指標の値だけを記録し、Web に出さず公開もしない）",
                               g.get("values_only"))
        self.values_only.ToolTip = ("分析用に大量の案を作るとき。評価指標に要る部分だけ GH を計算するので速く済みます。"
                                    "既存のプロジェクトへの追加では、そのプロジェクトの作り方に従います")
        self.values_only.CheckedChanged += lambda s, e: self._update_values_only()
        self.estimate_lbl = hint("過去の生成データから、今の設定での所要時間を見積もります", width=TEXT_W - 100)
        self.progress = ef.ProgressBar()
        self.progress.MinValue, self.progress.MaxValue = 0, 1
        self.gen_status = wrapped(lbl("待機中"))
        self.btn_start = btn("生成開始", self._on_start, width=110)
        self.btn_start.Font = ed.SystemFonts.Bold()  # the one action this panel exists for
        self.btn_stop = btn("停止", self._on_stop, width=80)
        self.btn_trial = btn("試し撮り（1 案）", self._on_trial)
        self.btn_trial.ToolTip = ("今のスライダーの値で 1 案だけ撮影・計算して、Web での見え方をブラウザで開きます。"
                                  "プロジェクト一覧や公開には出ず、次の試し撮りで置き換わります")
        # a cell stretches its control to the window edge: hstack keeps each field as wide as it was made
        self.name_lbl = lbl("プロジェクト名")
        self.name_row = hstack(self.project_name)
        page = table([
            [lbl("作成先", True), hstack(self.add_to, hint("（既存のプロジェクトを選ぶと、そこに追加します）"))],
            [self.update_lbl, self.update_box],
            [self.name_lbl, self.name_row],
            [lbl(""), self.project_preview],
            [lbl("対象 GH 定義"), hstack(self.gh_doc)],
            [lbl("生成個数"), hstack(self.count, hint("（grid では値の一覧の組み合わせの数）"))],
            [lbl("所要時間"), hstack(btn("見積もる", self._on_estimate), self.estimate_lbl)],
            [lbl("モード"), hstack(self.mode)],
            [lbl("連番の開始値"), hstack(self.start, hint("（整数パラメータ。小数は範囲を等分）"))],
            [lbl("乱数シード"), hstack(self.rng, hint("（空欄 = 毎回ランダム / 数値 = 再現可能）"))],
            [lbl(""), self.allow_dup],
            [lbl(""), self.restore_after],
            [lbl("3D"), self.mesh_on],
            [lbl(""), hint("ブラウザで画像と並べて 3D を表示できます（何を含めるかは［3D］タブ）", width=TEXT_W)],
            [lbl("値だけ"), self.values_only],
            [lbl(""), hstack(self.btn_start, self.btn_stop)],
            [lbl(""), hstack(self.btn_trial, hint("生成の前に、今の設定で Web にどう出るかを 1 案で確かめます"))],
            [lbl("進捗"), self.progress],
            [lbl(""), self.gen_status],
        ], scale_last_col=True)
        self._update_mode()
        return page

    # ------------------------------------------------- 生成: 既存のプロジェクトに追加
    def _build_update(self):
        """What to add to the project chosen in 作成先: its rows show only then."""
        self.update_lbl = top(lbl("追加するもの", True))
        self.u_status = hint("")
        self.u_add = chk("案を追加する（下の生成個数・モードで。案ごとに今の設定で撮影・計算）")
        self.u_retry = chk("失敗した案を作り直す")
        self.u_metrics = chk("評価指標を計算して追加する")
        self.u_metric_box = ef.Panel()
        self.u_views = chk("視点を撮影して追加する（撮影済みの視点は撮り直して置き換え）")
        self.u_view_box = ef.Panel()
        self.u_mesh = chk("3D モデルを作る")
        self.u_mesh_how = dd(["3D の無い案だけ", "全案を作り直す（含める形状を変えたとき）"], 0, width=300)
        self.u_context = chk("敷地コンテキスト（3D の周りの敷地）を作り直す")
        self.u_estimate = hint("", width=TEXT_W - 120)
        self.u_metric_chks, self.u_view_chks = [], []
        self.update_box = table([
            [hstack(self.u_status, btn("状況を更新", lambda s, e: self._refresh_update()))],
            [self.u_add], [self.u_retry],
            [self.u_metrics], [self.u_metric_box],
            [self.u_views], [self.u_view_box],
            [hstack(self.u_mesh, self.u_mesh_how)], [self.u_context],
            [hstack(btn("GH の計算時間を見積もる", self._on_update_estimate), self.u_estimate)],
            [hint("既存の案は保存したスライダーの値で 1 案ずつ GH を再計算し、選んだ指標・撮影・3D をまとめて行います（1 案数秒）")],
        ], padding=0, filler=False)

    def _update_mode(self):
        """New project or 既存のプロジェクトに追加: show the rows that apply."""
        into = self._add_to_dir() is not None
        for c in (self.update_lbl, self.update_box):
            c.Visible = into
        for c in (self.name_lbl, self.name_row, self.project_preview):
            c.Visible = not into
        self.btn_start.Text = "追加を開始" if into else "生成開始"
        self._update_values_only()
        if into:
            self._refresh_update()

    def _update_values_only(self):
        """値だけ生成: for a new project only (an existing one keeps its own way); no 3D then."""
        into = self._add_to_dir() is not None
        self.values_only.Enabled = not into
        self.mesh_on.Enabled = into or not self.values_only.Checked

    @staticmethod
    def _chk_list(items):
        """[(key, text, checked)] -> ([(key, CheckBox)], a control listing them indented)."""
        rows = [(k, chk(t, c)) for k, t, c in items]
        box = table([[hstack(lbl("    "), c)] for _, c in rows] or [[hint("    （ありません）")]], padding=0, filler=False)
        return rows, box

    def _refresh_update(self):
        """What the chosen project lacks, with the metrics and views now set in the panel (saved or not)."""
        pdir = self._add_to_dir()
        if pdir is None:
            return
        try:
            names = [m["name"] for m in self._collect_metrics()]
        except Exception:
            names = [m["name"] for m in self.cfg.get("metrics") or []]
        try:
            st = generate.project_status(pdir, names, [v["key"] for v in self.views])
        except Exception as ex:
            self.u_status.Text = "プロジェクトを読めません: %s" % ex
            return
        n = st["models"]
        same = getattr(self, "_u_project", None) == pdir  # keep the checks made for this project
        self._u_project = pdir
        prev = dict((k, c.Checked) for k, c in self.u_metric_chks + self.u_view_chks) if same else {}
        self.u_metric_chks, self.u_metric_box.Content = self._chk_list(
            [(m, "%s（%s）" % (m, "値のない案 %d / %d" % (k, n) if k else "計算済み・計算し直す"), prev.get(m, bool(k)))
             for m, k in st["metrics"].items()])
        views = []
        for v in self.views:
            k = st["views"][v["key"]]
            views.append((v["key"], "%s（%s）" % (v["def"].get("label", v["key"]),
                                                 "未撮影 %d / %d" % (k, n) if k else "撮影済み・撮り直す"),
                          prev.get(v["key"], bool(k) and v["enabled"])))
        self.u_view_chks, self.u_view_box.Content = self._chk_list(views)
        failed = st["failed"]
        self.u_retry.Text = "失敗した案を作り直す（%s）" % ("%d 案" % failed if failed is not None else "パラメータの設定が違うため不可")
        self.u_retry.Enabled = bool(failed)
        if not failed:
            self.u_retry.Checked = False
        self.u_mesh.Text = "3D モデルを作る（3D の無い案 %d / %d）" % (st["meshes"], n)
        self.u_status.Text = "%d 案" % n

    def _on_update_estimate(self, s, e):
        """How much of the GH definition the checked items need: the share of the parts' times in GH's last solve,
        applied to the project's own solve time when it was generated (the parts' times add up per solve only)."""
        pdir = self._add_to_dir()
        self.u_estimate.Text = ""
        try:
            cfg, u = self._collect(), self._collect_update()
            specs = [m for m in cfg["metrics"] if m["name"] in u["metrics"]]
            keep, preview = generate.scope_keep(cfg, specs, u["views"], u["meshes"])
            _, st = gh_params.solve_scope(self._gh_doc(), keep, preview, dry=True)
        except Exception as ex:
            return self._say("見積もれません: %s" % ex, True)
        if not (specs or u["views"] or u["meshes"]):
            self.u_estimate.Text = "既存の案の再計算はありません"
            return
        if not st["total_ms"]:
            self.u_estimate.Text = "GH の計算時間が記録されていません。GH で一度計算（F5）してから押してください"
            return
        ps = generate.project_status(pdir, [], []) if pdir else {"models": 0, "solve_sec": None}
        share = st["kept_ms"] / float(st["total_ms"])
        full = ps["solve_sec"] or st["total_ms"] / 1000.0
        self.u_estimate.Text = ("GH の計算 1 案 %.1f 秒 → 約 %.1f 秒（%d%%。部品 %d 個中 %d 個を止めます）\n"
                                "既存 %d 案で約 %s（撮影・3D の時間は別）" % (
                                    full, full * share, round(100 * share), st["objects"], st["locked"],
                                    ps["models"], self._fmt_duration(full * share * ps["models"])))

    def _collect_update(self):
        """runner.start_update's keyword arguments from the 追加するもの rows."""
        metrics = [k for k, c in self.u_metric_chks if c.Checked] if self.u_metrics.Checked else []
        views = [k for k, c in self.u_view_chks if c.Checked] if self.u_views.Checked else []
        if self.u_metrics.Checked and not metrics:
            raise ValueError("計算する評価指標にチェックを入れてください")
        if self.u_views.Checked and not views:
            raise ValueError("撮影する視点にチェックを入れてください")
        return {"metrics": metrics, "views": views,
                "meshes": ("all" if self.u_mesh_how.SelectedIndex == 1 else "missing") if self.u_mesh.Checked else False,
                "context": bool(self.u_context.Checked), "retry": bool(self.u_retry.Checked),
                "add": bool(self.u_add.Checked)}

    def _fill_add_to(self):
        """追加先: a new project, or one of the projects in the output folder (newest first)."""
        keep = self._add_to_dir()
        try:
            found = [p for p in projects.list_projects(projects.output_root(self.cfg)) if not p.get("legacy")]
        except Exception:
            found = []
        self._add_to_dirs = [None] + [p["folder"] for p in found]
        self.add_to.Items.Clear()
        self.add_to.Items.Add(NEW_PROJECT)
        for p in found:
            self.add_to.Items.Add("%s（%d 案）" % (p["id"], p["count"]))
        self.add_to.SelectedIndex = self._add_to_dirs.index(keep) if keep in self._add_to_dirs else 0

    def _add_to_dir(self):
        i = self.add_to.SelectedIndex
        dirs = getattr(self, "_add_to_dirs", [None])
        return dirs[i] if 0 <= i < len(dirs) else None

    def _on_estimate(self, s, e):
        """Time of a run with the settings on screen, from earlier projects of the same GH file."""
        try:
            cfg = self._collect()
            doc = self._gh_doc()
            sliders = {x["guid"]: x for x in gh_params.list_sliders(doc)}
            missing = [p["name"] for p in cfg["seed_params"] if p["guid"] not in sliders]
            if missing:
                raise ValueError("スライダーが定義内に見つかりません: %s" % missing)
            plans, _ = generate.make_plans(cfg, generate.options_from_config(cfg), sliders)
            fp, path = gh_params.fingerprint(doc), doc.FilePath
        except Exception as ex:
            return self._say("見積もれません: %s" % ex, True)
        self.estimate_lbl.Text = "計算中…"

        def work():  # reads every earlier params.json: off the UI thread
            try:
                r = generate.estimate_plans(cfg, plans, path, fp)
                if r:
                    sec = r[0].remaining(0)
                    text = "約 %s（%d モデル × 平均 %.1f 秒。今始めると %s ごろ完了）\n見積もり: %s" % (
                        self._fmt_duration(sec), len(plans), sec / max(len(plans), 1),
                        time.strftime("%H:%M", time.localtime(time.time() + sec)), r[1].basis())
                    if cfg["generation"].get("values_only"):
                        text += "\n値だけ生成は評価指標に要る部分だけ計算するので、これよりかなり短くなります"
                else:
                    text = "この GH ファイルの生成データがまだありません（一度生成すると見積もれます）"
            except Exception as ex:
                text = "見積もれません: %s" % ex
            Rhino.RhinoApp.InvokeOnUiThread(System.Action(lambda: setattr(self.estimate_lbl, "Text", text)))
        threading.Thread(target=work, name="ghde-estimate", daemon=True).start()

    @staticmethod
    def _fmt_duration(sec):
        m = int(round(sec / 60.0))
        return "%d 時間 %d 分" % (m // 60, m % 60) if m >= 60 else "%d 分" % max(m, 1)

    def _open_gh_files(self):
        out = []
        server_ = Grasshopper.Instances.DocumentServer
        if server_ is not None:
            for d in server_:
                if d.FilePath:
                    out.append(os.path.basename(d.FilePath))
        return out

    # ------------------------------------------------------ tab: パラメータ
    def _build_params(self):
        self.param_table_holder = ef.Scrollable()
        self.param_table_holder.ExpandContentWidth = True
        head = table([[hstack(btn("一覧を更新", self._on_reload_params),
                              btn("GH で選択中のスライダーにチェック", self._on_check_selected),
                              btn("名前を GH に合わせる", self._on_param_gh_names))],
                      [hint("チェックしたスライダーを自動生成で変化させます。範囲は空欄ならスライダーの範囲。")],
                      [hint("「値の一覧」と「組」は grid モード用：値の一覧（例 25,50,100 や 1-10）の組み合わせをすべて作ります。"
                            "同じ組の記号を入れたパラメータは、値を順に対にして変えます。")]],
                     padding=6, filler=False)
        self._fill_param_rows()
        root = ef.TableLayout()
        root.Rows.Add(ef.TableRow(ef.TableCell(head, True)))
        r = ef.TableRow(ef.TableCell(self.param_table_holder, True))
        r.ScaleHeight = True
        root.Rows.Add(r)
        return root

    def _gh_doc(self):
        name = sel_text(self.gh_doc) if hasattr(self, "gh_doc") else None
        return gh_params.find_document(None if name in (None, ACTIVE_CANVAS) else name)

    def _fill_param_rows(self):
        prev = {r["guid"]: r for r in self.param_rows}
        configured = {p["guid"]: p for p in self.cfg["seed_params"]}
        try:
            sliders = gh_params.list_sliders(self._gh_doc())
        except Exception as e:
            self.param_table_holder.Content = table([[lbl("スライダーを取得できません: %s" % e)]])
            return
        sliders.sort(key=lambda s: (s["guid"] not in configured, s["y"], s["x"]))
        taken = set()
        rows = [[lbl("変化", True), lbl("名前", True), lbl("最小", True), lbl("最大", True), lbl("値の一覧", True),
                 lbl("組", True), lbl("スライダー情報", True)]]
        self.param_rows = []
        for s in sliders:
            p = configured.get(s["guid"], {})
            old = prev.get(s["guid"])
            dec = 0 if generate.is_integer_slider(s) else min(int(s["decimals"]), 6)
            default_name = p.get("name") or self._gh_name(self._slider_gh_name(s), taken)
            taken.add(default_name)
            row = {
                "guid": s["guid"], "slider": s,
                "check": chk("", old["check"].Checked if old else bool(p)),
                "name": tb(old["name"].Text if old else default_name, width=180),
                "min": num(old["min"].Value if old else (p.get("min") if p.get("min") is not None else s["min"]),
                           s["min"], s["max"], dec),
                "max": num(old["max"].Value if old else (p.get("max") if p.get("max") is not None else s["max"]),
                           s["min"], s["max"], dec),
                "values": tb(old["values"].Text if old else p.get("values"), width=200),
                "group": tb(old["group"].Text if old else p.get("group"), width=40),
            }
            targets = ", ".join(s.get("targets") or []) or "(接続なし)"
            info = "値 %s  [%s – %s] %s  → %s" % (self._fmt(s["value"]), self._fmt(s["min"]), self._fmt(s["max"]),
                                                  s["type"], targets)
            self.param_rows.append(row)
            rows.append([row["check"], row["name"], row["min"], row["max"], row["values"], row["group"],
                         clip_lbl(info, 300)])
        self.param_table_holder.Content = table(rows, scale_last_col=True)

    @staticmethod
    def _fmt(v):
        return ("%d" % v) if float(v).is_integer() else ("%.3f" % v).rstrip("0")

    @staticmethod
    def _gh_name(base, taken):
        """The name shown on the GH canvas, made unique with _2, _3 ..."""
        base = (base or "").strip() or "Param"
        name, i = base, 2
        while name in taken:
            name, i = "%s_%d" % (base, i), i + 1
        return name

    @staticmethod
    def _slider_gh_name(s):
        """Slider nickname; an unnamed slider takes the input it feeds ("Populate Geometry.Seed")."""
        return s["nickname"] if s["nickname"] not in ("", "Number Slider") else (s.get("targets") or ["Slider"])[0]

    @staticmethod
    def _output_gh_name(o):
        """Component nickname (or name) + output, as on the canvas: "RoofRain.MaxStorage", "屋根体積[m3]"."""
        return (o["nickname"] or o["object"]) + ("." + o["output"] if o["output"] else "")

    def _on_param_gh_names(self, s, e):
        taken = set()
        for r in self.param_rows:
            r["name"].Text = self._gh_name(self._slider_gh_name(r["slider"]), taken)
            taken.add(r["name"].Text)
        self._say("名前を GH のスライダー名にしました（「設定を保存」で確定）")

    def _on_metric_gh_names(self, s, e):
        self.metric_filter.Text = ""  # every row on screen, so none keeps an old name
        self._fill_metric_rows()
        taken = set()
        for r in self.metric_rows:
            r["name"].Text = self._gh_name(self._output_gh_name(r["out"]), taken)
            taken.add(r["name"].Text)
        self._say("名前を GH のコンポーネント名にしました（「設定を保存」で確定）")

    def _on_reload_params(self, s, e):
        self._fill_param_rows()

    def _on_check_selected(self, s, e):
        try:
            sel = set(gh_params.selected_slider_guids(self._gh_doc()))
        except Exception as ex:
            return self._say("選択を取得できません: %s" % ex, True)
        if not sel:
            return self._say("GH キャンバスでスライダーを選択してください", True)
        n = 0
        for r in self.param_rows:
            if r["guid"] in sel:
                r["check"].Checked = True
                n += 1
        self._say("%d 個のスライダーにチェックしました" % n)

    # ------------------------------------------------------------ tab: 評価指標
    AGG_LABELS = [("first", "最初の値"), ("sum", "合計"), ("mean", "平均"), ("min", "最小"), ("max", "最大"),
                  ("count", "個数"), ("last", "最後の値"), ("values", "値の列（CSV）")]

    def _build_metrics(self):
        self.metric_holder = ef.Scrollable()
        self.metric_holder.ExpandContentWidth = True
        self.metric_filter = tb("", width=200)
        self.metric_filter.PlaceholderText = "絞り込み（名前・出力名）"
        self.metric_filter.TextChanged += lambda s, e: self._fill_metric_rows()
        head = table([[hstack(btn("一覧を更新", lambda s, e: self._fill_metric_rows(reload=True)),
                              btn("GH で選択中のオブジェクトにチェック", self._on_metric_selected),
                              btn("名前を GH に合わせる", self._on_metric_gh_names),
                              self.metric_filter)],
                      [hint("チェックした出力を生成時に記録し、ブラウザの「マップ」で散布図の軸に使います（2つ以上）")],
                      [hint("あとから GH に足した指標を既存の案で計算するには、［生成］タブの作成先で既存のプロジェクトを選びます")]],
                     padding=6, filler=False)
        self._metric_outputs = None
        self._fill_metric_rows(reload=True)
        root = ef.TableLayout()
        root.Rows.Add(ef.TableRow(ef.TableCell(head, True)))
        r = ef.TableRow(ef.TableCell(self.metric_holder, True))
        r.ScaleHeight = True
        root.Rows.Add(r)
        return root

    @staticmethod
    def _metric_key(guid, output):
        return "%s|%s" % (guid, output)

    def _store_metric_state(self):
        """Edits of the rows on screen into _metric_state; rows hidden by the filter keep theirs."""
        state = {r["key"]: {"check": r["check"].Checked, "name": r["name"].Text, "agg": r["agg"].SelectedIndex,
                            "scale": r["scale"].Text} for r in self.metric_rows}
        self._metric_state = dict(getattr(self, "_metric_state", {}), **state)

    def _fill_metric_rows(self, reload=False):
        if reload or self._metric_outputs is None:
            try:
                self._metric_outputs = gh_params.list_numeric_outputs(self._gh_doc())
            except Exception as e:
                self.metric_holder.Content = table([[lbl("出力を取得できません: %s" % e)]])
                return
        configured = {self._metric_key(m["guid"], m.get("output", "")): m for m in self.cfg.get("metrics") or []}
        self._store_metric_state()
        term = (self.metric_filter.Text or "").strip().lower()
        outs = sorted(self._metric_outputs, key=lambda o: (
            self._metric_key(o["guid"], o["output"]) not in configured and not
            self._metric_state.get(self._metric_key(o["guid"], o["output"]), {}).get("check"),
            o["nickname"] in ("", o["object"]), o["y"], o["x"]))
        rows = [[lbl("使う", True), lbl("名前", True), lbl("まとめ方", True), lbl("倍率", True), lbl("出力（現在の値）", True)]]
        self.metric_rows = []
        taken = set()
        for o in outs:
            key = self._metric_key(o["guid"], o["output"])
            label = "%s%s%s" % (o["nickname"] or o["object"], " (%s)" % o["object"] if o["nickname"] not in ("", o["object"]) else "",
                                "." + o["output"] if o["output"] else "")
            if term and term not in label.lower():
                continue
            conf = configured.get(key, {})
            st = self._metric_state.get(key)
            default_name = conf.get("name") or self._gh_name(self._output_gh_name(o), taken)
            taken.add(default_name)
            aggs = [a for a, _ in self.AGG_LABELS]
            agg_default = conf.get("agg") or ("values" if o.get("points") else "first" if o["count"] == 1 else "sum")
            row = {"key": key, "out": o,
                   "check": chk("", st["check"] if st else bool(conf)),
                   "name": tb(st["name"] if st else default_name, width=180),
                   "agg": dd([l for _, l in self.AGG_LABELS], st["agg"] if st else aggs.index(agg_default), width=100),
                   "scale": tb(st["scale"] if st else str(conf.get("scale", 1)), width=70)}
            info = ("%s   点 %d 個（値の列で記録）  最初の z %s" % (label, o["count"], self._fmt_num(o["first"])) if o.get("points") else
                    "%s   %d 個  最初 %s / 合計 %s" % (label, o["count"], self._fmt_num(o["first"]), self._fmt_num(o["sum"])))
            self.metric_rows.append(row)
            rows.append([row["check"], row["name"], row["agg"], row["scale"], clip_lbl(info, 300)])
        self.metric_holder.Content = table(rows, scale_last_col=True)

    @staticmethod
    def _fmt_num(v):
        return ("%.4g" % v) if abs(v) >= 1e6 or (v and abs(v) < 1e-3) else ("%.3f" % v).rstrip("0").rstrip(".")

    def _on_metric_selected(self, s, e):
        try:
            sel = set(gh_params.selected_object_guids(self._gh_doc()))
        except Exception as ex:
            return self._say("選択を取得できません: %s" % ex, True)
        n = 0
        for r in self.metric_rows:
            if r["out"]["guid"] in sel:
                r["check"].Checked = True
                n += 1
        self._say("%d 個の出力にチェックしました" % n if n else "GH キャンバスで数値を出力するコンポーネントを選択してください", not n)

    def _collect_metrics(self):
        # rows hidden by the filter keep their stored state; the rows are not rebuilt (this also runs every
        # second for the unsaved-changes mark, and must not take the focus from a field being typed in)
        self._store_metric_state()
        rows = {self._metric_key(o["guid"], o["output"]): o for o in self._metric_outputs or []}
        specs, names = [], set()
        aggs = [a for a, _ in self.AGG_LABELS]
        for key, st in self._metric_state.items():
            if not st.get("check") or key not in rows:
                continue
            name = (st.get("name") or "").strip()
            if not name:
                raise ValueError("評価指標の名前が空です")
            if name in names:
                raise ValueError("評価指標の名前が重複しています: %s" % name)
            names.add(name)
            try:
                scale = float(st.get("scale") or 1)
            except ValueError:
                raise ValueError("%s: 倍率は数値で入力してください（例: 1, 0.001, 1e-6）" % name)
            o = rows[key]
            specs.append({"name": name, "guid": o["guid"], "output": o["output"], "index": o["index"],
                          "agg": aggs[st.get("agg", 0)], "scale": scale,
                          "label": self._output_gh_name(o)})
        return specs

    # ------------------------------------------------------------ tab: 視点
    def _build_views(self):
        order = self.cfg["view_order"]
        keys = list(order) + [k for k in self.cfg["views"] if k not in order]
        self.views = [{"key": k, "enabled": k in order, "def": dict(self.cfg["views"][k])} for k in keys]
        # a real check box per view (the ☑ glyphs of the former ListBox looked clickable but were text)
        self.view_list = ef.GridView()
        self.view_list.Height = 260
        for cell, title, editable in ((ef.CheckBoxCell(0), "撮影", True), (ef.TextBoxCell(1), "視点", False),
                                      (ef.TextBoxCell(2), "写す GH", False)):
            col = ef.GridColumn()
            col.DataCell, col.HeaderText, col.Editable = cell, title, editable
            self.view_list.Columns.Add(col)
        self.view_list.SelectionChanged += self._on_view_selected
        self.view_list.CellEdited += self._on_view_checked
        self.preset = dd([p[0] for p in PRESETS], 0, width=170)
        self.v_enabled = chk("撮影する")
        self.v_rhino = hint("", width=260)
        self.v_label = tb(width=140)
        self.v_proj = dd(["平行投影", "透視投影"], 0, width=110)
        self.v_lens = num(50, 5, 1000, 1)
        self._view_modes = [SHARED_MODE] + capture.display_mode_names()
        self.v_mode = dd(self._view_modes, 0, width=200)
        self.v_info = hint("")
        self.v_show = hint("", width=260)
        for c in (self.v_enabled,):
            c.CheckedChanged += self._on_view_edit
        self.v_label.TextChanged += self._on_view_edit
        self.v_proj.SelectedIndexChanged += self._on_view_edit
        self.v_lens.ValueChanged += self._on_view_edit
        self.v_mode.SelectedIndexChanged += self._on_view_edit
        self._refresh_view_list(0)
        left = table([
            [self.view_list],
            [hstack(btn("↑", self._on_view_up, 40), btn("↓", self._on_view_down, 40), btn("削除", self._on_view_del))],
        ], padding=0, scale_last_col=True, filler=False)
        fields = table([
            [lbl(""), self.v_enabled],
            [lbl("ラベル"), self.v_label],
            [lbl("投影"), self.v_proj],
            [lbl("レンズ (mm)"), self.v_lens],
            [lbl("表示モード"), hstack(self.v_mode)],
            [lbl(""), self.v_info],
            [lbl("表示する GH"), self.v_show],
            [lbl(""), hstack(btn("GH で選択中のものだけ", self._on_view_show_selected),
                             btn("すべて", self._on_view_show_all))],
            [lbl(""), hstack(btn("GH で選んで確認", self._on_view_show_pick))],
            [lbl("表示する Rhino"), self.v_rhino],
            [lbl(""), hstack(btn("Rhino で選択中のものだけ", self._on_view_rhino_selected),
                             btn("すべて", lambda s, e: self._set_view_rhino(None)),
                             btn("なし", lambda s, e: self._set_view_rhino([])))],
            [lbl(""), hstack(btn("Rhino で選んで確認", self._on_view_rhino_pick))],
        ], padding=0, scale_last_col=True, filler=False)
        right = table([
            [lbl("追加", True)],
            [hstack(self.preset, btn("プリセットを追加", self._on_add_preset))],
            [btn("現在のビューの向きで追加", self._on_add_current, 220)],
            [hint("向きだけ使い、モデルに自動でフィット")],
            [btn("現在のカメラを固定で追加", self._on_add_fixed, 220)],
            [hint("位置・注視点・レンズをそのまま使用")],
            [lbl("選択中の視点", True)],
            [fields],
            [hstack(btn("この視点で Rhino をプレビュー", self._on_view_preview))],
        ], padding=0)
        return table([[left, right]], scale_last_col=True)

    def _view_text(self, v):
        d = v["def"]
        kind = "固定カメラ" if d.get("mode") == "fixed" else "自動フィット"
        proj = "透視 %smm" % d.get("lens", 50) if d.get("projection") == "perspective" else "平行"
        mode = " / %s" % d["display_mode"] if d.get("display_mode") else ""
        if d.get("rhino_show") is not None:
            mode += " / Rhino %d 個" % len(d["rhino_show"]) if d["rhino_show"] else " / Rhino なし"
        return "%s   [%s]  %s / %s%s" % (d.get("label", v["key"]), v["key"], kind, proj, mode)

    def _refresh_view_list(self, select=None):
        self._updating = True
        try:
            self.view_list.DataStore = [ef.GridItem(v["enabled"], self._view_text(v), self._show_short(v))
                                        for v in self.views]
            if select is not None and self.views:
                self.view_list.SelectRow(max(0, min(select, len(self.views) - 1)))
        finally:
            self._updating = False
        self._on_view_selected(None, None)

    def _sel_view(self):
        i = self.view_list.SelectedRow
        return (i, self.views[i]) if 0 <= i < len(self.views) else (-1, None)

    def _on_view_selected(self, s, e):
        i, v = self._sel_view()
        self._updating = True
        try:
            if v is None:
                self.v_info.Text = "視点がありません"
                return
            d = v["def"]
            self.v_enabled.Checked = v["enabled"]
            self.v_label.Text = d.get("label", v["key"])
            self.v_proj.SelectedIndex = 1 if d.get("projection") == "perspective" else 0
            self.v_lens.Value = float(d.get("lens", 50))
            if d.get("display_mode") and d["display_mode"] not in self._view_modes:  # e.g. a mode since deleted
                self._view_modes.append(d["display_mode"])
                self.v_mode.Items.Add(d["display_mode"])
            self.v_mode.SelectedIndex = self._view_modes.index(d["display_mode"]) if d.get("display_mode") else 0
            self.v_show.Text = self._show_text(d.get("show"))
            self.v_rhino.Text = self._rhino_text(d.get("rhino_show"))
            if d.get("mode") == "fixed":
                self.v_info.Text = "固定カメラ: 位置 %s" % ", ".join("%.0f" % x for x in d["location"])
            else:
                self.v_info.Text = "視線方向 (%s)" % ", ".join("%.2f" % x for x in d["direction"])
        finally:
            self._updating = False

    def _on_view_edit(self, s, e):
        if getattr(self, "_updating", False):
            return
        i, v = self._sel_view()
        if v is None:
            return
        v["enabled"] = bool(self.v_enabled.Checked)
        v["def"]["label"] = self.v_label.Text.strip() or v["key"]
        v["def"]["projection"] = "perspective" if self.v_proj.SelectedIndex == 1 else "parallel"
        v["def"]["lens"] = float(self.v_lens.Value)
        mode = sel_text(self.v_mode)
        if mode == SHARED_MODE:
            v["def"].pop("display_mode", None)
        else:
            v["def"]["display_mode"] = mode
        self._update_view_row(i, v)  # the row only: a full refresh would reset the label being typed

    def _update_view_row(self, i, v):
        row = list(self.view_list.DataStore)[i]
        row.Values[0], row.Values[1], row.Values[2] = v["enabled"], self._view_text(v), self._show_short(v)
        self.view_list.ReloadData(i)

    def _show_objects(self, guids):
        """[(guid, GH object or None)] of a view's 表示する GH (None: deleted from the definition)."""
        import System
        gd = self._gh_doc()
        return [(g, gd.FindObject(System.Guid(g), True)) for g in guids or []]

    @staticmethod
    def _gh_label(o):
        if o is None:
            return "（見つかりません：GH から削除された？）"
        return o.Name if o.NickName in ("", o.Name) else "%s（%s）" % (o.NickName, o.Name)

    def _show_text(self, guids):
        """The 表示する GH box: one component per line, nickname and kind."""
        if not guids:
            return "すべて（GH の表示のまま）"
        try:
            return "\n".join(self._gh_label(o) for _, o in self._show_objects(guids))
        except Exception:
            return "%d 個（GH 定義を読めません）" % len(guids)

    def _show_short(self, v):
        """The 写す GH column of the view list."""
        guids = v["def"].get("show")
        if not guids:
            return "すべて"
        try:
            names = [(o.NickName or o.Name) if o is not None else "？" for _, o in self._show_objects(guids)]
        except Exception:
            return "%d 個" % len(guids)
        return ", ".join(names[:3]) + (" ほか %d 個" % (len(names) - 3) if len(names) > 3 else "")

    def _on_view_show_pick(self, s, e):
        """Select the view's components on the GH canvas, so it is plain which ones they are."""
        i, v = self._sel_view()
        if v is None:
            return
        guids = v["def"].get("show")
        if not guids:
            return self._say("この視点は GH の表示のまま写します（選ぶコンポーネントはありません）")
        try:
            found = [o for _, o in self._show_objects(guids) if o is not None]
            gd = self._gh_doc()
            for o in gd.Objects:
                o.Attributes.Selected = False
            for o in found:
                o.Attributes.Selected = True
            canvas = Grasshopper.Instances.ActiveCanvas
            if canvas is not None:
                canvas.Refresh()
        except Exception as ex:
            return self._say("GH で選択できません: %s" % ex, True)
        missing = len(guids) - len(found)
        self._say("GH キャンバスで %d 個を選択しました%s" % (len(found), "（%d 個は見つかりません）" % missing if missing else ""),
                  bool(missing))

    def _on_view_show_selected(self, s, e):
        i, v = self._sel_view()
        if v is None:
            return
        try:
            sel = gh_params.selected_object_guids(self._gh_doc())
        except Exception as ex:
            return self._say("選択を取得できません: %s" % ex, True)
        if not sel:
            return self._say("GH キャンバスでこの視点に表示するコンポーネントを選択してください", True)
        v["def"]["show"] = sel
        self.v_show.Text = self._show_text(sel)
        self._update_view_row(i, v)
        self._say("この視点では選択中の %d 個だけを表示します（保存で確定）" % len(sel))

    def _on_view_show_all(self, s, e):
        i, v = self._sel_view()
        if v is not None:
            v["def"].pop("show", None)
            self.v_show.Text = self._show_text(None)
            self._update_view_row(i, v)

    @staticmethod
    def _rhino_text(ids):
        """The 表示する Rhino box."""
        if ids is None:
            return "すべて（Rhino の表示のまま）"
        if not ids:
            return "なし（GH のプレビューだけ）"
        doc = Rhino.RhinoDoc.ActiveDoc
        found = sum(1 for i in ids if doc is not None and doc.Objects.FindId(System.Guid(i)) is not None)
        return "選んだ %d 個だけ%s" % (len(ids), "（%d 個は見つかりません）" % (len(ids) - found) if found < len(ids) else "")

    def _set_view_rhino(self, ids):
        i, v = self._sel_view()
        if v is None:
            return
        if ids is None:
            v["def"].pop("rhino_show", None)
        else:
            v["def"]["rhino_show"] = ids
        self.v_rhino.Text = self._rhino_text(ids)
        self._update_view_row(i, v)

    def _on_view_rhino_selected(self, s, e):
        ids = [str(o.Id) for o in Rhino.RhinoDoc.ActiveDoc.Objects.GetSelectedObjects(False, False)]
        if not ids:
            return self._say("Rhino でこの視点に表示するオブジェクトを選択してください", True)
        self._set_view_rhino(ids)
        self._say("この視点では Rhino の選択中の %d 個だけを表示します（保存で確定）" % len(ids))

    def _on_view_rhino_pick(self, s, e):
        """Select the view's Rhino objects in Rhino, so it is plain which ones they are."""
        i, v = self._sel_view()
        if v is None:
            return
        ids = v["def"].get("rhino_show")
        if not ids:
            return self._say("この視点は Rhino の%sを写します（選ぶオブジェクトはありません）"
                             % ("表示のまま" if ids is None else "オブジェクトを何も"))
        doc = Rhino.RhinoDoc.ActiveDoc
        doc.Objects.UnselectAll()
        found = sum(1 for i_ in ids if doc.Objects.Select(System.Guid(i_)))
        doc.Views.Redraw()
        missing = len(ids) - found
        self._say("Rhino で %d 個を選択しました%s" % (found, "（%d 個は見つかりません）" % missing if missing else ""),
                  bool(missing))

    def _on_view_checked(self, s, e):
        """Check box in the list: switch that view on/off (it need not be the selected one)."""
        if 0 <= e.Row < len(self.views):
            self.views[e.Row]["enabled"] = bool(e.Item.Values[0])
            self._on_view_selected(None, None)  # the 撮影する box follows when it is the selected view

    def _add_view(self, key_hint, vdef):
        key = _slug(key_hint, {v["key"] for v in self.views})
        vdef.setdefault("mode", "fit")
        vdef.setdefault("projection", "parallel")
        self.views.append({"key": key, "enabled": True, "def": vdef})
        self._refresh_view_list(len(self.views) - 1)
        self._say("視点 '%s' を追加しました（保存で確定）" % vdef.get("label", key))

    def _on_add_preset(self, s, e):
        title, key, vdef = PRESETS[self.preset.SelectedIndex]
        self._add_view(key, dict(vdef))

    def _current_vp(self):
        view = Rhino.RhinoDoc.ActiveDoc.Views.ActiveView
        if view is None:
            raise RuntimeError("アクティブビューがありません")
        return view.ActiveViewport

    def _on_add_current(self, s, e):
        vp = self._current_vp()
        self._add_view("view_" + vp.Name, capture.view_def_from_viewport(vp, vp.Name.upper()))

    def _on_add_fixed(self, s, e):
        vp = self._current_vp()
        self._add_view("cam_" + vp.Name, capture.view_def_from_viewport(vp, "CAM-" + vp.Name.upper(), fixed=True))

    def _on_view_del(self, s, e):
        i, v = self._sel_view()
        if v is not None:
            del self.views[i]
            self._refresh_view_list(i)

    def _move_view(self, delta):
        i, v = self._sel_view()
        j = i + delta
        if v is not None and 0 <= j < len(self.views):
            self.views[i], self.views[j] = self.views[j], self.views[i]
            self._refresh_view_list(j)

    def _on_view_up(self, s, e):
        self._move_view(-1)

    def _on_view_down(self, s, e):
        self._move_view(1)

    def _on_view_preview(self, s, e):
        i, v = self._sel_view()
        if v is None:
            return
        if self._generating():
            return self._say("生成中はプレビューできません", True)
        try:
            gd = self._gh_doc()
            if v["def"].get("show"):  # frame to this view's components, like the capture does
                restore = gh_params.show_only(gd, v["def"]["show"])
                try:
                    bb = gh_params.preview_bbox(gd)
                finally:
                    restore()
            else:
                bb = gh_params.preview_bbox(gd)
            disp = sel_text(self.disp)
            name = capture.set_view(Rhino.RhinoDoc.ActiveDoc, bb, v["def"], self._capture_view_name(),
                                    float(self.margin.Value), None if disp == CURRENT_MODE else disp)
            self._say("%s を %s に表示しました" % (v["def"].get("label"), name))
        except Exception as ex:
            self._say("プレビュー失敗: %s" % ex, True)

    # ------------------------------------------------------------ tab: 設定
    # ---------------------------------------------------------- tab: 分析
    def _build_analysis(self):
        """評価の同期 → 学習・分析 → GH の Point パラメータに最大化した形を入れる (analysis/workflow.py)."""
        a = self.cfg.get("analysis") or {}
        self._an_saved, self._an_busy, self._an_report, self._an_written = a, False, None, set()
        self._an_projects, self._an_shape_dirs, self._an_targets = [], [None], []
        self._an_labels = []
        self._an_weights = []  # (spec, label, NumericStepper): ★ criteria "custom1", metrics "metric:<name>"
        # every weight set on screen, kept while the list is rebuilt (an emptied project list empties the rows)
        saved = a.get("weights") or ({a["criterion"]: 1} if a.get("criterion") else {})
        self._an_w_state = {k: float(v) for k, v in saved.items()}
        self.an_project = dd([], width=360)
        self.an_project.SelectedIndexChanged += lambda s, e: self._fill_an_extra()
        self.an_extra_chks, self._an_extra_saved = [], set(a.get("extra") or [])  # projects analysed together
        self.an_extra_box = ef.Scrollable()
        self.an_extra_box.Size = ed.Size(360, 90)
        self.an_shapes = dd([], width=360)
        self.an_values = dd([], width=200)
        self.an_weights_holder = ef.Panel()
        self.an_method = dd(["スペクトル（速い・numpy のみ）", "VAE（値だけの案が要る・数分・torch）"],
                            1 if a.get("method") == "vae" else 0, width=360)
        self.an_target = dd([], width=200)
        self.an_run = btn("同期 → 学習 → GH に読み込む", self._on_an_run)
        self.an_result = hint("", width=TEXT_W)
        rows = [[lbl("評価のあるプロジェクト"), self.an_project],
                [top(lbl("一緒に分析する")), self.an_extra_box],
                [lbl(""), hint("チェックしたプロジェクトの案もまとめて学習します（同じ点の値が要ります）。★評価は項目名が同じものを合わせ、"
                               "レポートは上のプロジェクトに保存します", width=TEXT_W)],
                [lbl("形の学習に足す案"), self.an_shapes],
                [lbl(""), hint("値だけ生成したプロジェクト（VAE のときだけ使う）")],
                [lbl("点の値"), self.an_values],
                [top(lbl("目標と重み")), self.an_weights_holder],
                [lbl(""), hint("重みを付けた項目を 1 つの目標にまとめて最大化します。0 は使わない、マイナスは小さいほどよい。"
                               "2 つ以上のときは、各項目を標準化してから重みを掛けて合計します", width=TEXT_W)],
                [lbl("方法"), self.an_method],
                [lbl("GH の受け取り先"), hstack(self.an_target, btn("一覧を更新", lambda s, e: self._fill_an_lists()))],
                [lbl(""), hint("GH に Point のパラメータを置き（入力はつながない）、屋根の作り方へつないでください。"
                               "最大化した形の点が、その中に入ります。公開しているプロジェクトは、先に公開サイトの★評価を取り込みます",
                               width=TEXT_W)],
                [lbl(""), hstack(self.an_run, btn("レポートを開く", self._on_an_report),
                                 btn("GH の点を外す", self._on_an_clear))],
                [lbl(""), self.an_result]]
        self._fill_an_lists()
        return table(rows, scale_last_col=True)

    @staticmethod
    def _an_pick(c, items):
        i = c.SelectedIndex
        return items[i] if 0 <= i < len(items) else None

    @staticmethod
    def _an_fill(c, labels, keys, keep):
        c.Items.Clear()
        for t in labels:
            c.Items.Add(t)
        c.SelectedIndex = keys.index(keep) if keep in keys else (0 if labels else -1)

    def _fill_an_lists(self):
        """Projects (rated / values-only) and the GH document's point parameters, keeping what is chosen."""
        a = self._an_saved
        keep_p = self._an_pick(self.an_project, self._an_projects) or a.get("project")
        keep_s = self._an_pick(self.an_shapes, self._an_shape_dirs) or a.get("shapes")
        keep_t = sel_text(self.an_target) or a.get("target") or DEFAULT_TARGET
        try:
            found = [p for p in projects.list_projects(projects.output_root(self.cfg)) if not p.get("legacy")]
        except Exception:
            found = []
        rated = [p for p in found if not p["values_only"]]
        shapes = [p for p in found if p["values_only"]]
        self._an_projects = [p["folder"] for p in rated]
        self._an_shape_dirs = [None] + [p["folder"] for p in shapes]
        self._an_labels = ["%s（%d 案）" % (p["id"], p["count"]) for p in rated]
        self._an_fill(self.an_project, self._an_labels, self._an_projects, keep_p)
        self._an_fill(self.an_shapes, ["(使わない)"] + ["%s（%d 案）" % (p["id"], p["count"]) for p in shapes],
                      self._an_shape_dirs, keep_s)
        try:
            self._an_targets = gh_params.find_point_params(self._gh_doc())
        except Exception:
            self._an_targets = []
        names = [t["nickname"] or "(名前なし)" for t in self._an_targets]
        self._an_fill(self.an_target, names, names, keep_t)
        self._fill_an_extra()

    def _fill_an_extra(self):
        """Check boxes for the other rated projects, keeping what was ticked."""
        for d, c in self.an_extra_chks:
            (self._an_extra_saved.add if c.Checked else self._an_extra_saved.discard)(d)
        main = self._an_pick(self.an_project, self._an_projects)
        items = [(d, t, d in self._an_extra_saved) for d, t in zip(self._an_projects, self._an_labels) if d != main]
        self.an_extra_chks, self.an_extra_box.Content = self._chk_list(items)
        for _, c in self.an_extra_chks:
            c.CheckedChanged += lambda s, e: self._fill_an_details()
        self._fill_an_details()

    def _an_dirs(self):
        """The chosen project and those ticked to be analysed with it."""
        main = self._an_pick(self.an_project, self._an_projects)
        return [main] + [d for d, c in self.an_extra_chks if c.Checked and d != main] if main else []

    def _fill_an_details(self):
        """点の値 / 目標と重み of the chosen projects: their models' value lists, their enabled ★ criteria (by label)
        and every numeric evaluation metric their models recorded."""
        a = self._an_saved
        dirs = self._an_dirs()
        values, crits, metrics, seen = [], [], {}, {}  # crits: (spec, label); metrics: {name: projects having it}
        for n, pdir in enumerate(dirs):
            images = os.path.join(pdir, projects.IMAGES)
            names = []
            try:
                for mid in sorted(os.listdir(images))[:20]:
                    try:
                        with open(os.path.join(images, mid, "params.json"), encoding="utf-8") as f:
                            rec = json.load(f)
                    except (OSError, ValueError):
                        continue
                    if n == 0:  # the others must have the same value list
                        values = values or sorted(rec.get("value_files") or {})
                    names += [k for k, v in (rec.get("metrics") or {}).items() if k not in names
                              and isinstance(v, (int, float)) and not isinstance(v, bool)]
            except OSError:
                pass
            for k in names:
                metrics[k] = metrics.get(k, 0) + 1
            for c in reviews.load(pdir)["criteria"]:
                label = c.get("label") or c["id"]
                if c.get("enabled", True) and label not in seen:
                    # the same id may name something else in another project: then by label
                    spec = c["id"] if c["id"] not in seen.values() else "star:%s" % label
                    seen[label] = spec
                    crits.append((spec, label))
        keep_v = sel_text(self.an_values) or a.get("values")
        self._an_fill(self.an_values, values, values, keep_v)
        # weights: as last set (on screen or saved; older settings: one criterion), else the first ★ at 1
        self._an_w_state.update({spec: float(w.Value) for spec, _, w in self._an_weights})
        keep_w = self._an_w_state
        items = [(spec, "★ %s" % label) for spec, label in crits]
        items += [("metric:" + m, "指標 %s" % m + ("（%d / %d プロジェクトに値）" % (k, len(dirs)) if len(dirs) > 1 else ""))
                  for m, k in metrics.items()]
        if not any(keep_w.get(spec) for spec, _ in items) and crits:
            keep_w = dict(keep_w, **{crits[0][0]: 1.0})
        self._an_weights = [(spec, label, num(keep_w.get(spec, 0), -100, 100, dec=2, width=80))
                            for spec, label in items]
        rows = [[w, lbl(label)] for _, label, w in self._an_weights] or [[hint("評価項目も数値の評価指標もありません")]]
        self.an_weights_holder.Content = table(rows, padding=0, filler=False)

    def _an_objective(self):
        """"custom1=1,metric:面積=-0.5" for analysis/workflow.py --objective (weights 0 left out)."""
        parts = []
        for spec, label, w in self._an_weights:
            if float(w.Value):
                if "," in spec:
                    raise ValueError("名前にカンマのある評価指標は使えません: %s" % label)
                parts.append("%s=%g" % (spec, float(w.Value)))
        return ",".join(parts)

    def _collect_analysis(self):
        return {"python": (self.cfg.get("analysis") or {}).get("python"),
                "project": self._an_pick(self.an_project, self._an_projects),
                "extra": self._an_dirs()[1:],
                "shapes": self._an_pick(self.an_shapes, self._an_shape_dirs),
                "values": sel_text(self.an_values),
                "weights": {spec: float(w.Value) for spec, _, w in self._an_weights if float(w.Value)},
                "method": "vae" if self.an_method.SelectedIndex == 1 else "spectrum",
                "target": sel_text(self.an_target)}

    def _an_python(self):
        """Not python_exe(): Rhino's own Python (its fallback) has no numpy / torch. config.json analysis.python."""
        return str((self.cfg.get("analysis") or {}).get("python") or "py").strip()

    def _an_target_guid(self):
        t = self._an_pick(self.an_target, self._an_targets)
        return t["guid"] if t else None

    def _on_an_run(self, s, e):
        a = self._collect_analysis()
        if runner.is_running():
            return self._say("生成中は分析できません", True)
        try:
            objective = self._an_objective()
        except ValueError as ex:
            return self._say(str(ex), True)
        if not a["project"] or not objective:
            return self._say("評価のあるプロジェクトを選び、目標にする項目に 0 以外の重みを付けてください", True)
        t = self._an_pick(self.an_target, self._an_targets)
        if not t:
            return self._say("GH に受け取り用の Point パラメータがありません（置いてから［一覧を更新］）", True)
        if t["count"] and t["guid"] not in self._an_written:  # the user's own points: lost when replaced
            r = ef.MessageBox.Show(self.form, "GH の「%s」には点が %d 個入っています。分析の結果で置き換えますか？\n"
                                   "（元の点は GH を保存しなければ、開き直すと戻ります）" % (t["nickname"], t["count"]),
                                   "GH Design Explorer", ef.MessageBoxButtons.YesNo, ef.MessageBoxType.Warning)
            if r != ef.DialogResult.Yes:
                return
        exe = self._an_python()
        cmd = [exe, "-X", "utf8", os.path.join(ROOT, "analysis", "workflow.py"), a["project"]] + a["extra"] + [
               "--objective", objective, "--method", a["method"]]
        if a["values"]:
            cmd += ["--values", a["values"]]
        if a["method"] == "vae" and a["shapes"]:
            cmd += ["--shapes", a["shapes"]]
        self._an_busy = True
        self.an_run.Enabled = False
        self.an_result.Text = "評価を同期して分析しています…" + ("（VAE は数分かかります）" if a["method"] == "vae" else "")
        self.log.info("analysis: %s", cmd)

        def work():
            try:
                r = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=3600,
                                   env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
                out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
                err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
                try:
                    res = json.loads(out[-1])
                except (IndexError, ValueError):  # no JSON line: Python itself failed (no numpy, wrong path)
                    tail = err[-1] if err else "応答がありません"
                    if "numpy" in tail:
                        tail += "（%s -m pip install -r analysis/requirements.txt）" % exe
                    res = {"ok": False, "error": tail}
            except Exception as ex:
                res = {"ok": False, "error": "分析を実行できません (%s): %s" % (exe, ex)}
            ui_call(lambda: self._an_done(res))
        threading.Thread(target=work, name="ghde-analysis", daemon=True).start()

    def _an_done(self, res):
        self._an_busy = False
        self.an_run.Enabled = not runner.is_running()
        self.log.info("analysis result: %s", res)
        synced = {"synced": "公開サイトの評価を取り込みました", "not published": "公開していないため取り込みなし"}.get(
            res.get("synced") or "", "公開サイトの評価を取り込めませんでした（ローカルの評価で分析）")
        if not res.get("ok"):
            self.an_result.Text = "%s\n分析できません: %s" % (synced, res.get("error"))
            return self._say("分析できません: %s" % res.get("error"), True)
        self._an_report = res["report"]
        sm = res["summary"]
        pred = "%.2f" % sm["predicted"] + ("±%.2f" % sm["sd"] if sm.get("sd") is not None else "")
        text = "%s\n%s（%d 案）: 交差検証 R² %.2f ／ 順位相関 %.2f ／ p=%.3f ／ 最大化した形の予測 %s" % (
            synced, sm["label"], sm["n"], sm["r2"], sm["spearman"], sm["p"], pred)
        try:
            with open(res["best_csv"], encoding="utf-8") as f:  # x,y,z with a header (analysis/workflow.read_points)
                pts = [tuple(float(v) for v in line.split(",")) for line in f.read().splitlines()[1:] if line.strip()]
            guid = self._an_target_guid()
            n = gh_params.set_points(self._gh_doc(), guid, pts)
            self._an_written.add(guid)
            Rhino.RhinoDoc.ActiveDoc.Views.Redraw()
            text += "\nGH の「%s」に %d 点を入れました" % (sel_text(self.an_target), n)
            self._say("分析して GH に読み込みました")
        except Exception as ex:
            text += "\nGH に読み込めません: %s" % ex
            self._say("GH に読み込めません: %s" % ex, True)
        self.an_result.Text = text

    def _on_an_report(self, s, e):
        a = self._collect_analysis()
        path = self._an_report
        if not path and a["project"] and a["values"]:
            path = os.path.join(a["project"], "analysis", a["values"],
                                "vae.html" if a["method"] == "vae" else "report.html")
        if not path or not os.path.isfile(path):
            return self._say("レポートがまだありません（先に分析してください）", True)
        os.startfile(path)

    def _on_an_clear(self, s, e):
        guid = self._an_target_guid()
        if not guid:
            return self._say("GH の受け取り先がありません", True)
        t = self._an_pick(self.an_target, self._an_targets)
        if guid not in self._an_written:
            r = ef.MessageBox.Show(self.form, "GH の「%s」の点を全部外します。よろしいですか？" % t["nickname"],
                                   "GH Design Explorer", ef.MessageBoxButtons.YesNo, ef.MessageBoxType.Warning)
            if r != ef.DialogResult.Yes:
                return
        try:
            gh_params.set_points(self._gh_doc(), guid, [])
            self._say("GH の「%s」の点を外しました" % sel_text(self.an_target))
        except Exception as ex:
            self._say("外せません: %s" % ex, True)

    def _build_settings(self):
        """出力 / 通知 / Web 公開: set once and rarely touched, so one scrolling tab with a heading per part."""
        root = ef.TableLayout()
        for title, content in (("出力", self._build_output()), ("通知", self._build_notify()),
                               ("Web 公開", self._build_publish())):
            head = lbl(title, True)
            head.Font = ed.SystemFonts.Bold(head.Font.Size + 2)
            root.Rows.Add(ef.TableRow(ef.TableCell(table([[head]], padding=10, filler=False), True)))
            root.Rows.Add(ef.TableRow(ef.TableCell(content, True)))
        filler = ef.TableRow()
        filler.ScaleHeight = True
        root.Rows.Add(filler)
        return scroll(root)

    # ------------------------------------------------------------ 設定: 出力
    def _build_output(self):
        c, w = self.cfg["capture"], self.cfg["web"]
        self.data_dir = tb(self.cfg.get("data_dir", "data"), width=300)
        self.log_dir = tb(self.cfg.get("log_dir", "logs"), width=300)
        self.img_w = num(c.get("width", 800), 64, 8192, 0)
        self.img_h = num(c.get("height", 600), 64, 8192, 0)
        self.img_fmt = dd(["png", "jpg"], 1 if c.get("format") == "jpg" else 0, width=90)
        modes = [CURRENT_MODE] + capture.display_mode_names()
        self.disp = dd(modes, modes.index(c["display_mode"]) if c.get("display_mode") in modes else 0, width=200)
        views = [ACTIVE_VIEW] + [v.ActiveViewport.Name for v in Rhino.RhinoDoc.ActiveDoc.Views.GetViewList(True, False)]
        self.cap_view = dd(views, views.index(c["view"]) if c.get("view") in views else 0, width=200)
        self.margin = num(c.get("margin", 0.9), 0.3, 1.5, 2)
        self.web_host = tb(w.get("host", "127.0.0.1"), width=140)
        self.web_port = num(w.get("port", 5000), 1024, 65535, 0)
        self.python = tb(w.get("python", "py"), width=300)
        self.python.PlaceholderText = "空欄 = Rhino 8 付属の Python"
        self.web_autostart = chk("パネルを開いたときに Web サーバも起動する", w.get("autostart", True))
        self.bridge_port = num(self.cfg["bridge"].get("port", 8710), 1024, 65535, 0)
        self.backups = list_backups()
        self.backup_sel = dd([label for _, label in self.backups] or ["（バックアップはまだありません）"], 0, width=200)
        self.backup_sel.Enabled = bool(self.backups)
        self.url = lbl("")
        self.web_host.TextChanged += self._update_url
        self.web_port.ValueChanged += self._update_url
        self.data_dir.TextChanged += self._update_project_preview
        self._update_url(None, None)
        self._update_project_preview(None, None)
        return table([
            [lbl("出力先フォルダ"), hstack(self.data_dir, btn("参照…", self._browse(self.data_dir)))],
            [lbl(""), hint("生成のたびにこの中へ <プロジェクト名>_<日時> フォルダを作り、\n"
                          "images（画像・パラメータ）/ logs（生成ログ）/ コンタクトシート.url を入れます")],
            [lbl("アプリのログ"), hstack(self.log_dir, btn("参照…", self._browse(self.log_dir)))],
            [lbl(""), hint("Bridge・パネル・Web サーバのログ。相対パスはプログラムフォルダ基準: %s" % ROOT, path=True)],
            [lbl("画像", True), lbl("")],
            [lbl("サイズ (px)"), hstack(self.img_w, lbl("×"), self.img_h)],
            [lbl("形式"), hstack(self.img_fmt)],
            [lbl("表示モード"), hstack(self.disp)],
            [lbl("撮影に使うビュー"), hstack(self.cap_view)],
            [lbl("余白 (倍率)"), hstack(self.margin, hint("1.0 = ぴったり / 小さいほど余白が大きい"))],
            [lbl("Web", True), lbl("")],
            [lbl("ホスト / ポート"), hstack(self.web_host, self.web_port)],
            [lbl("Python 実行ファイル"), hstack(self.python)],
            [lbl(""), self.web_autostart],
            [lbl("URL"), self.url],
            [lbl("Rhino 連携ポート"), hstack(self.bridge_port)],
            [lbl(""), hint("ブラウザと Rhino をつなぐポート。ほかのアプリと重なるときだけ変えます")],
            [lbl("設定のバックアップ", True), lbl("")],
            [lbl("保存した日時"), hstack(self.backup_sel, btn("この設定に戻す", self._on_restore_backup))],
            [lbl(""), hint("［設定を保存］のたびに、それまでの設定を 20 回分残しています。\n戻す前の設定もバックアップされます")],
        ], scale_last_col=True)

    def _update_mesh_options(self, s, e):
        if hasattr(self, "mesh_faces"):  # 3D tab built after the generate tab
            on = bool(self.mesh_on.Checked)
            for c in (self.mesh_faces, self.context_on, self.mesh_all, self.src_holder):
                c.Enabled = on
            self.src_holder.Enabled = on and not self.mesh_all.Checked

    # ------------------------------------------------------------ tab: 3D
    def _build_3d(self):
        c = self.cfg["capture"]
        self.mesh_faces = num(c.get("mesh_max_faces", 80000), 1000, 2000000, 0, width=110)
        self.context_on = chk("敷地（モデル周辺の Rhino オブジェクト）もプロジェクトごとに保存する", c.get("context", True))
        self.mesh_all = chk("GH でプレビュー表示中の形状すべて（チェックを外すと下の一覧から選択）",
                            not c.get("mesh_sources"))
        self.mesh_all.CheckedChanged += self._update_mesh_options
        self.src_holder = ef.Scrollable()
        self.src_holder.ExpandContentWidth = True
        self.src_rows = []
        self._fill_sources()
        head = table([
            [lbl("3D モデルを保存するかどうかは「生成」タブで選びます。", True)],
            [hstack(lbl("最大面数"), self.mesh_faces, hint("三角形の合計の上限（8 万で約 1〜3 MB）"))],
            [self.context_on],
            [lbl("3D に含める形状", True)],
            [self.mesh_all],
            [hstack(btn("一覧を更新", lambda s, e: self._fill_sources()),
                    btn("GH で選択中のオブジェクトにチェック", self._on_source_selected))],
        ], padding=8, filler=False)
        root = ef.TableLayout()
        root.Rows.Add(ef.TableRow(ef.TableCell(head, True)))
        r = ef.TableRow(ef.TableCell(self.src_holder, True))
        r.ScaleHeight = True
        root.Rows.Add(r)
        self._update_mesh_options(None, None)
        return root

    def _fill_sources(self):
        from rhino_bridge import meshing
        prev = {(r["src"]["guid"], r["src"]["io"], r["src"]["param"]): r for r in self.src_rows}
        chosen = {(m["guid"], m.get("io", "out"), m.get("param", "")): m for m in self.cfg["capture"].get("mesh_sources") or []}
        try:
            srcs = meshing.list_geometry_sources(self._gh_doc())
        except Exception as e:
            self.src_holder.Content = table([[lbl("形状を取得できません: %s" % e)]])
            return
        srcs.sort(key=lambda o: (not o["previewed"], o["y"], o["x"]))
        rows = [[lbl("含める", True), lbl("部品名", True), lbl("形状（現在）", True)]]
        self.src_rows = []
        for o in srcs:
            key = (o["guid"], o["io"], o["param"])
            old, conf = prev.get(key), chosen.get(key, {})
            label = conf.get("label") or (o["nickname"] if o["nickname"] not in ("", o["object"]) else
                                          ("%s %s" % (o["object"], o["param"])).strip())
            row = {"src": o, "check": chk("", old["check"].Checked if old else bool(conf)),
                   "name": tb(old["name"].Text if old else label, width=170)}
            kinds = ", ".join("%s×%d" % kv for kv in o["kinds"].items())
            info = "%s%s  %s%s" % (o["object"], "." + o["param"] if o["param"] else "", kinds,
                                    "  （表示中）" if o["previewed"] else "")
            self.src_rows.append(row)
            rows.append([row["check"], row["name"], lbl(info)])
        self.src_holder.Content = table(rows, scale_last_col=True)

    def _on_source_selected(self, s, e):
        try:
            sel = set(gh_params.selected_object_guids(self._gh_doc()))
        except Exception as ex:
            return self._say("選択を取得できません: %s" % ex, True)
        n = 0
        for r in self.src_rows:
            if r["src"]["guid"] in sel:
                r["check"].Checked = True
                n += 1
        if n:
            self.mesh_all.Checked = False
        self._say("%d 個の形状にチェックしました" % n if n else "GH キャンバスで形状を出力するコンポーネントを選択してください", not n)

    def _collect_sources(self):
        if self.mesh_all.Checked:
            return []
        out = []
        for r in self.src_rows:
            if r["check"].Checked:
                o = r["src"]
                out.append({"guid": o["guid"], "io": o["io"], "param": o["param"],
                            "label": r["name"].Text.strip() or o["object"]})
        if self.mesh_on.Checked and not out:
            raise ValueError("「3D」タブで含める形状を1つ以上チェックするか、「プレビュー表示中の形状すべて」を選んでください")
        return out

    def _browse(self, box):
        def handler(s, e):
            d = ef.SelectFolderDialog()
            d.Title = "フォルダを選択"
            cur = resolve(self.cfg, box.Text or ".")
            if os.path.isdir(cur):
                d.Directory = cur
            if d.ShowDialog(self.form) == ef.DialogResult.Ok:
                box.Text = d.Directory
        return handler

    def _web_url(self):
        host = self.web_host.Text.strip() or "127.0.0.1"
        shown = "127.0.0.1" if host in ("0.0.0.0", "") else host
        return "http://%s:%d" % (shown, int(self.web_port.Value))

    def _update_url(self, s, e):
        self.url.Text = self._web_url() + "/   （プロジェクトごと: /p/<フォルダ名>/）"

    def _update_project_preview(self, s, e):
        if not hasattr(self, "data_dir"):
            return  # output tab not built yet
        root = resolve(self.cfg, self.data_dir.Text.strip() or ".")
        self.project_preview.Text = "保存先: %s\\%s_<日時>\\" % (root, projects.safe_name(self.project_name.Text))

    def _capture_view_name(self):
        v = sel_text(self.cap_view)
        return None if v == ACTIVE_VIEW else v

    # ------------------------------------------------------------ collect / save
    def _collect(self):
        """Build a config dict from the widgets. Raises ValueError on invalid input."""
        cfg = load_config(fallback=True)
        params, names = [], set()
        for r in self.param_rows:
            if not r["check"].Checked:
                continue
            name = r["name"].Text.strip()
            if not name:
                raise ValueError("変化させるパラメータに名前がありません")
            if name in names:
                raise ValueError("パラメータ名が重複しています: %s" % name)
            names.add(name)
            s = r["slider"]
            lo, hi = float(r["min"].Value), float(r["max"].Value)
            if lo > hi:
                raise ValueError("%s: 最小が最大より大きいです" % name)
            old = next((p for p in cfg["seed_params"] if p["guid"] == r["guid"]), {})
            values, group = r["values"].Text.strip(), r["group"].Text.strip()
            try:
                generate.parse_values(values)
            except ValueError as ex:
                raise ValueError("%s: %s" % (name, ex))
            params.append({"name": name, "guid": r["guid"], "note": old.get("note", ", ".join(s.get("targets") or [])),
                           "min": None if lo <= s["min"] else lo, "max": None if hi >= s["max"] else hi,
                           "values": values or None, "group": group or None})
        if not params:
            raise ValueError("「パラメータ」タブで変化させるスライダーを1つ以上チェックしてください")
        enabled = [v["key"] for v in self.views if v["enabled"]]
        if not enabled and not self.values_only.Checked:
            raise ValueError("「視点」タブで撮影する視点を1つ以上選んでください")
        if not self.data_dir.Text.strip() or not self.log_dir.Text.strip():
            raise ValueError("出力先フォルダとアプリのログフォルダを指定してください")
        rng = self.rng.Text.strip()
        if rng and not re.match(r"^-?\d+$", rng):
            raise ValueError("乱数シードは整数で指定してください")
        if not self.project_name.Text.strip():
            raise ValueError("「生成」タブでプロジェクト名を入力してください")
        doc_name = sel_text(self.gh_doc)
        cfg["project_name"] = self.project_name.Text.strip()
        cfg["gh_document"] = None if doc_name == ACTIVE_CANVAS else doc_name
        cfg["seed_params"] = params
        cfg["metrics"] = self._collect_metrics()
        cfg["views"] = {v["key"]: v["def"] for v in self.views}
        cfg["view_order"] = enabled
        cfg["data_dir"] = self.data_dir.Text.strip()
        cfg["log_dir"] = self.log_dir.Text.strip()
        disp = sel_text(self.disp)
        cfg["capture"].update({"width": int(self.img_w.Value), "height": int(self.img_h.Value),
                               "format": sel_text(self.img_fmt),
                               "display_mode": None if disp == CURRENT_MODE else disp,
                               "view": self._capture_view_name(), "margin": float(self.margin.Value),
                               "mesh": bool(self.mesh_on.Checked), "mesh_max_faces": int(self.mesh_faces.Value),
                               "context": bool(self.context_on.Checked), "mesh_sources": self._collect_sources()})
        cfg["bridge"]["port"] = int(self.bridge_port.Value)
        cfg["web"].update({"host": self.web_host.Text.strip() or "127.0.0.1", "port": int(self.web_port.Value),
                           "python": self.python.Text.strip(),
                           "autostart": bool(self.web_autostart.Checked)})
        kind = notifications.KINDS[self.n_kind.SelectedIndex]
        url = self.n_url.Text.strip()
        if kind != "none" and not url.lower().startswith(("http://", "https://")):
            raise ValueError("「通知」タブの Webhook URL は http:// または https:// で始めてください")
        cfg["notify"] = {"rhino_popup": bool(self.n_popup.Checked), "windows": bool(self.n_windows.Checked),
                         "sound": bool(self.n_sound.Checked), "webhook_kind": kind, "webhook_url": url}
        site = self.p_site.Text.strip()
        if self.p_on.Checked and not publishing.NAME_RE.match(site):
            raise ValueError("「公開」タブのサイト名は半角の小文字・数字・ハイフンにしてください（例: ghde-yourname）")
        cfg["publish"] = {"enabled": bool(self.p_on.Checked), "account_id": self.p_account.Text.strip(),
                          "pages_project": site, "auto_new": bool(self.p_auto.Checked)}
        cfg["generation"].update({"count": int(self.count.Value),
                                  "mode": MODES[max(0, self.mode.SelectedIndex)],
                                  "start": int(self.start.Value), "rng_seed": int(rng) if rng else None,
                                  "allow_duplicates": bool(self.allow_dup.Checked),
                                  "restore_after": bool(self.restore_after.Checked),
                                  "values_only": bool(self.values_only.Checked)})
        cfg["analysis"] = self._collect_analysis()
        return cfg

    def _save(self):
        cfg = self._collect()
        for key in ("data_dir", "log_dir"):
            path = resolve(cfg, cfg[key])
            os.makedirs(path, exist_ok=True)  # fail early on an unusable folder
        port_changed = cfg["bridge"]["port"] != self.cfg["bridge"].get("port")
        save_config(cfg, base=self.cfg)  # only what was changed here: keeps edits made elsewhere
        self.save_warning = None
        if port_changed:  # the web UI follows config.json; the bridge listens on the new port right away
            try:
                server.start()
            except OSError as ex:  # saved all the same: say why Rhino is not reachable
                self.save_warning = "設定は保存しましたが、Rhino 連携ポート %d を使えません（ほかのアプリが使用中など）: %s" % (
                    cfg["bridge"]["port"], ex)
        if self.p_token.Text.strip():  # stored outside config.json (see common/publishing.py)
            publishing.save_token(self.p_token.Text)
            self.p_token.Text = ""
            self._update_publish_preview(None, None)
        self.cfg = load_config()
        self.log = get_logger("ghde.panel", self.cfg, "panel.log")
        self._clean = self._snapshot()
        self._update_dirty(None, None)
        return self.cfg

    _TRACKED = ("project_name", "gh_document", "seed_params", "metrics", "views", "view_order", "data_dir",
                "log_dir", "capture", "web", "notify", "publish", "generation", "bridge", "analysis")

    def _snapshot(self):
        """What [設定を保存] would write: differs from the last save when the panel has unsaved edits."""
        try:
            cfg = self._collect()
        except Exception as ex:  # invalid input is a state too: unchanged while the same error remains
            return "invalid: %s" % ex
        return json.dumps({k: cfg.get(k) for k in self._TRACKED}, sort_keys=True, default=str)

    def _on_closing(self, s, e):
        """Closing without [設定を保存] used to drop every edit silently."""
        if self._snapshot() == self._clean and not self.p_token.Text.strip():
            return
        r = ef.MessageBox.Show(self.form, "設定に保存していない変更があります。保存してから閉じますか？",
                               "GH Design Explorer", ef.MessageBoxButtons.YesNoCancel, ef.MessageBoxType.Question)
        if r == ef.DialogResult.Cancel:
            e.Cancel = True
        elif r == ef.DialogResult.Yes:
            try:
                self._save()
            except Exception as ex:
                e.Cancel = True
                self._say("保存できません: %s" % ex, True)

    def _update_dirty(self, s, e):
        dirty = self._snapshot() != self._clean
        text = "設定を保存 *" if dirty else "設定を保存"
        if self.btn_save.Text != text:
            self.btn_save.Text = text
            self.btn_save.Font = ed.SystemFonts.Bold() if dirty else ed.SystemFonts.Default()
            self.btn_save.ToolTip = "保存していない変更があります" if dirty else ""

    def _on_restore_backup(self, s, e):
        if not self.backups:
            return
        path, label = self.backups[self.backup_sel.SelectedIndex]
        r = ef.MessageBox.Show(self.form, "%s の設定に戻します。いまの設定もバックアップに残ります。\n"
                               "保存していない変更は失われます。よろしいですか？" % label,
                               "GH Design Explorer", ef.MessageBoxButtons.YesNo, ef.MessageBoxType.Question)
        if r != ef.DialogResult.Yes:
            return
        try:
            restore_backup(path)
        except Exception as ex:
            return self._say("戻せません: %s" % ex, True)
        self._clean = self._snapshot()  # no "save first?" question: the restored file is what counts now
        self.p_token.Text = ""
        ef.Application.Instance.AsyncInvoke(System.Action(open_panel))  # reopen with the restored settings

    def _on_save(self, s, e):
        try:
            self._save()
            self._say(self.save_warning or "設定を保存しました（変更前の設定は backup/ に保存）", bool(self.save_warning))
        except Exception as ex:
            self._say("保存できません: %s" % ex, True)

    # ------------------------------------------------------------ generation
    def _generating(self):
        return runner.is_running()

    def _refresh_running_state(self, running=None):
        running = runner.is_running() if running is None else running
        stopping = running and runner.stopping()
        self.btn_start.Enabled = not running
        self.btn_stop.Enabled = running and not stopping
        self.btn_stop.Text = "停止中…" if stopping else "停止"
        self.btn_trial.Enabled = not running
        if hasattr(self, "an_run"):
            self.an_run.Enabled = not running and not self._an_busy

    def _on_run_event(self, event, data):
        """Runner events (also for runs started with the GHDEGenerate command). UI thread."""
        if event == "start":
            self.progress.MaxValue = max(data["total"], 1)
            self.progress.Value = 0
            self.gen_status.Text = "開始… %s" % data["project"]
        elif event == "progress":
            self.progress.MaxValue = max(data["total"], 1)
            self.progress.Value = min(data["done"], data["total"])
            self.gen_status.Text = "%s%s\n%s" % (STOPPING if runner.stopping() else "",
                                                 notifications.progress_text(data), data["message"])
        elif event == "done":
            title, message = notifications.summary(data)
            self.gen_status.Text = message.splitlines()[1] if data.get("status") != "error" else message
            self._say(title.replace("GH Design Explorer: ", ""), data.get("status") == "error")
        if event == "done":
            self._fill_add_to()
            self._fill_an_lists()  # a new project to analyse
            self._u_project = None  # what was missing has changed: fresh defaults
            self._update_mode()
            if data.get("trial") and data.get("ok"):
                self._open_web(self.cfg, data["url"], "試し撮りを開きました")
        # the worker may still be notifying / publishing: the run itself is over
        self._refresh_running_state(False if event == "done" else None)

    def _on_start(self, s, e):
        if runner.is_running():
            return
        into = self._add_to_dir()
        try:
            cfg = self._save()
            if into:
                project_dir = runner.start_update(into, cfg=cfg, **self._collect_update())
            else:
                project_dir = runner.start(cfg)
        except Exception as ex:
            return self._say("開始できません: %s" % ex, True)
        self._refresh_running_state()
        self._say(("%s への追加を開始しました" if into else "生成を開始しました: %s") % project_dir)

    def _on_trial(self, s, e):
        if runner.is_running():
            return
        try:
            runner.start(self._save(), trial=True)
        except Exception as ex:
            return self._say("試し撮りを開始できません: %s" % ex, True)
        self._refresh_running_state()
        self._say("試し撮りを開始しました（終わるとブラウザで開きます）")

    def _open_web(self, cfg, url, done_msg):
        """Open url in the browser, starting the web server first if needed."""
        try:
            state = ensure_web_server(cfg)
        except Exception as ex:
            return self._say("Web サーバを起動できません (%s): %s" % (python_exe(cfg), ex), True)
        if state == "started":
            threading.Thread(target=self._open_when_ready, args=(cfg, url), daemon=True).start()
        else:
            webbrowser.open(url)
            self._say("%s: %s" % (done_msg, url))

    def _on_stop(self, s, e):
        if runner.stop():
            self.gen_status.Text = STOPPING + self.gen_status.Text
            self._refresh_running_state()

    # ------------------------------------------------------------ 設定: 通知
    def _build_notify(self):
        n = notifications.settings(self.cfg)
        self.n_popup = chk("Rhino に完了ウィンドウを表示（シート／フォルダを開くボタン付き）", n["rhino_popup"])
        self.n_windows = chk("Windows の通知を表示（クリックでコンタクトシートを開く）", n["windows"])
        self.n_sound = chk("完了音を鳴らす", n["sound"])
        kinds = ["なし", "Discord", "Slack", "ntfy（スマホにプッシュ）", "汎用 JSON"]
        self.n_kind = dd(kinds, list(notifications.KINDS).index(n["webhook_kind"])
                         if n["webhook_kind"] in notifications.KINDS else 0, width=220)
        self.n_url = tb(n["webhook_url"], width=TEXT_W)
        self.n_help = hint("", width=TEXT_W)
        self.n_kind.SelectedIndexChanged += self._update_notify_help
        self._update_notify_help(None, None)
        return table([
            [lbl("Rhino / Windows", True), lbl("")],
            [lbl(""), self.n_popup],
            [lbl(""), self.n_windows],
            [lbl(""), self.n_sound],
            [lbl("外部アプリ", True), lbl("")],
            [lbl("通知先"), hstack(self.n_kind)],
            [lbl("Webhook URL"), self.n_url],
            [lbl(""), self.n_help],
            [lbl(""), hstack(btn("テスト通知を送る", self._on_test_notify))],
            [lbl(""), hint("コマンドラインには常に結果を表示します。通知の失敗は生成に影響しません（panel.log に記録）。", width=TEXT_W)],
        ], scale_last_col=True)

    def _update_notify_help(self, s, e):
        self.n_help.Text = {
            0: "",
            1: "Discord: チャンネルの設定 → 連携サービス → ウェブフック → URL をコピー",
            2: "Slack: Incoming Webhooks アプリで発行した https://hooks.slack.com/... の URL",
            3: "ntfy: スマホに ntfy アプリを入れ、推測されにくいトピック名で https://ntfy.sh/<トピック名> を購読",
            4: "汎用 JSON: title / message / project / url / ok / failed / status を POST します",
        }.get(self.n_kind.SelectedIndex, "")

    def _on_test_notify(self, s, e):
        try:
            cfg = self._save()
            notify.send_test(cfg, self.log)
            self._say("テスト通知を送りました（外部アプリへの送信結果は panel.log に記録）")
        except Exception as ex:
            self._say("テスト通知に失敗: %s" % ex, True)

    # ------------------------------------------------------------ 設定: Web 公開
    def _build_publish(self):
        p = publishing.settings(self.cfg)
        self.p_on = chk("Web 公開を使う（Cloudflare Pages で閲覧専用ページを共有）", p["enabled"])
        self.p_auto = chk("生成が終わったプロジェクトを自動で公開する",
                          p["auto_new"])
        self.p_account = tb(p["account_id"], width=300)
        self.p_site = tb(p["pages_project"], width=220)
        self.p_token = ef.PasswordBox()
        self.p_token.Width = 300
        self.p_token_state = hint("", path=True)
        self.p_url = wrapped(lbl(""), path=True)
        self.p_status = wrapped(lbl(""))
        self.p_site.TextChanged += self._update_publish_preview
        self._update_publish_preview(None, None)
        return table([
            [lbl(""), self.p_on],
            [lbl(""), self.p_auto],
            [lbl(""), hint("オフのときは、ブラウザの［共有 ▾］→［Web 公開する］で選んだものだけ公開します", width=TEXT_W)],
            [lbl("アカウント ID"), hstack(self.p_account)],
            [lbl(""), hint("Cloudflare のダッシュボード右側の Account ID", width=TEXT_W)],
            [lbl("サイト名"), hstack(self.p_site)],
            [lbl(""), hint("半角小文字・数字・ハイフン。例: ghde-yourname", width=TEXT_W)],
            [lbl(""), self.p_url],
            [lbl("API トークン"), hstack(self.p_token, btn("トークンを削除", self._on_clear_token))],
            [lbl(""), self.p_token_state],
            [lbl(""), hstack(btn("接続テスト", self._on_publish_check), btn("公開サイトを開く", self._on_open_site))],
            [lbl(""), self.p_status],
            [top(lbl("準備", True)), hint("1. cloudflare.com で無料アカウントを作成\n"
                                    "2. My Profile → API Tokens → Create Token → Custom token で\n"
                                    "    権限「Account / Cloudflare Pages / Edit」を付けて作成し、上に貼り付けて［設定を保存］\n"
                                    "3. 限定公開にする場合: Zero Trust → Access → Applications で\n"
                                    "    <サイト名>.pages.dev に見せたい人のメールアドレスを登録", width=TEXT_W)],
            [lbl(""), hint("公開とアップロードは別プロセスで行い、Rhino の操作は止めません（記録は publish.log）。\n"
                          "Rhino への適用・削除などの操作は公開されません。", width=TEXT_W)],
        ], scale_last_col=True)

    def _update_publish_preview(self, s, e):
        site = self.p_site.Text.strip()
        if not site:
            self.p_url.Text = "公開 URL: （サイト名を入れてください）"
        elif not publishing.NAME_RE.match(site):
            self.p_url.Text = "サイト名に使えない文字があります"
        else:
            self.p_url.Text = "公開 URL: https://%s.pages.dev/  （名前が使用済みの場合は Cloudflare が別名を付けます）" % site
        has = bool(publishing.read_token())
        self.p_token_state.Text = ("保存済み（変更するときだけ入力）。保存先: %s" % publishing.token_path()) if has \
            else "未保存（config.json とは別の、このPCのユーザーフォルダに保存します）"

    def _on_clear_token(self, s, e):
        try:
            publishing.save_token("")
            self.p_token.Text = ""
            self._update_publish_preview(None, None)
            self._say("API トークンを削除しました")
        except OSError as ex:
            self._say("トークンを削除できません: %s" % ex, True)

    def _on_publish_check(self, s, e):
        try:
            cfg = self._save()
        except Exception as ex:
            return self._say("保存できません: %s" % ex, True)
        probs = publishing.problems(cfg)
        if probs:
            self.p_status.Text = " / ".join(probs)
            return
        self.p_status.Text = "Cloudflare に接続しています…"
        cmd = [python_exe(cfg), "-X", "utf8", publishing.PUBLISHER, "--check"]

        def work():
            try:
                r = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=90,
                                   env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
                out = (r.stdout or b"").decode("utf-8", "replace").strip()
                err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
                text = out or (err[-1] if err else "応答がありません")
                text = ("接続できました: " + text[3:].strip()) if text.startswith("OK:") else text
            except Exception as ex:
                text = "接続テストを実行できません: %s" % ex

            def show():
                self.p_status.Text = text
            Rhino.RhinoApp.InvokeOnUiThread(System.Action(show))
        threading.Thread(target=work, name="ghde-publish-check", daemon=True).start()

    def _on_open_site(self, s, e):
        url = publishing.site_url(self.cfg)
        if not url:
            return self._say("サイト名が設定されていません", True)
        if not os.path.isfile(os.path.join(publishing.cache_root(self.cfg), "site.json")):
            self._say("まだ何も公開していません（開くとエラー 522）。コンタクトシートの［Web 公開］で公開してください", True)
        webbrowser.open(url)

    # ------------------------------------------------------------ web / folders
    def _on_web(self, s, e):
        try:
            cfg = self._save()
        except Exception as ex:
            return self._say("Web を起動できません: %s" % ex, True)
        url = self._last_project_url(cfg)
        try:
            state = ensure_web_server(cfg)
        except Exception as ex:
            return self._say("Web サーバを起動できません (%s): %s" % (python_exe(cfg), ex), True)
        if state == "started":
            self._say("Web サーバを起動中… %s" % url)
            threading.Thread(target=self._open_when_ready, args=(cfg, url), daemon=True).start()
            return
        webbrowser.open(url)
        self._say("ブラウザで開きました: %s%s" % (url, "（別のプロセスのサーバ）" if state == "external" else ""))

    def _on_projects(self, s, e):
        """Open the project list (rename / memo / delete) in the browser."""
        try:
            cfg = self._save()
            state = ensure_web_server(cfg)
        except Exception as ex:
            return self._say("Web を起動できません: %s" % ex, True)
        url = projects.web_base_url(cfg) + "/"
        if state == "started":
            threading.Thread(target=self._open_when_ready, args=(cfg, url), daemon=True).start()
        else:
            webbrowser.open(url)
        self._say("プロジェクト一覧: %s（名前変更・メモ・削除はブラウザで）" % url)

    def start_web_quietly(self):
        """Autostart when the panel opens: server only, no browser."""
        cfg = self.cfg
        if not cfg["web"].get("autostart", True):
            return
        try:
            state = ensure_web_server(cfg)
        except Exception as ex:
            return self._say("Web サーバを自動起動できません (%s): %s" % (python_exe(cfg), ex), True)
        if state == "started":
            def check():
                ok = wait_web_ready(cfg)
                ui_call(lambda: self._say("Web サーバを起動しました: %s/" % projects.web_base_url(cfg)) if ok else
                        self._say("Web サーバが起動しませんでした。ポートや Python 実行ファイルの設定、web.log を確認してください", True))
            threading.Thread(target=check, daemon=True).start()
        else:
            self._say("Web サーバ: %s/" % projects.web_base_url(cfg))

    def _open_when_ready(self, cfg, url):
        if wait_web_ready(cfg):
            webbrowser.open(url)
            ui_call(lambda: self._say("Web: %s" % url))
        else:
            ui_call(lambda: self._say("Web サーバが起動しませんでした。ポートや Python 実行ファイルの設定、web.log を確認してください", True))

    def _last_project(self):
        """The folder of this session's last run, also after it was renamed on the web."""
        p = projects.follow(getattr(_state, "last_project", None))
        if p:
            _state.last_project = p
        return p

    def _last_project_url(self, cfg):
        p = self._last_project()
        if p and os.path.dirname(p) == projects.output_root(cfg):
            return projects.project_url(cfg, p)
        return projects.web_base_url(cfg) + "/"

    def _on_open_folder(self, s, e):
        path = self._last_project() or resolve(self.cfg, self.data_dir.Text.strip() or self.cfg["data_dir"])
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except OSError as ex:
            self._say("フォルダを開けません: %s" % ex, True)

    # ------------------------------------------------------------ misc
    def _say(self, msg, error=False):
        self.status.Text = msg
        self.status.TextColor = ed.Colors.Firebrick if error else ed.Colors.DimGray
        (self.log.error if error else self.log.info)(msg)

    def _on_closed(self, s, e):
        self._dirty_timer.Stop()
        runner.remove_listener(self._on_run_event)
        if getattr(_state, "ui", None) is self:
            _state.ui = None


def open_panel():
    old = getattr(_state, "ui", None)
    if old is not None:
        try:
            old.form.Close()
        except Exception:
            pass
    panel = ExplorerPanel()
    _state.ui = panel
    panel.show()
    panel.start_web_quietly()
    return panel
