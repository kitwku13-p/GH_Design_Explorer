"""The local web UI and the published / exported pages stay alike (docs/developer.md「UI を揃える」).

Each page is rendered both ways for the same project and reduced to its UI parts: controls (buttons, links,
fields, menus with their labels and data-* actions), element ids and the app scripts it loads (the parts
those scripts draw - detail pane, review bar, summary pane - come along with the scripts). Any part on one
side only fails the test unless INTENDED lists it with its reason: a new control goes on both sides, or is
recorded here as deliberately local-only / published-only.
"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common import projects, publishing  # noqa: E402
from common.config import load_config  # noqa: E402
from gh_engine import generate  # noqa: E402
from tests.fakes import FIXTURE, FakeBridge  # noqa: E402
from web_explorer import publish  # noqa: E402
from web_explorer.app import create_app  # noqa: E402

# page -> side -> {UI part: why only this side has it}. Keep reasons short; they are the spec of the difference.
RHINO = "Rhino がつながるのは手元だけ"
EDIT = "公開版は閲覧専用（編集しない）"
SHARE = "共有・公開の操作は手元だけ"
FILES = "手元のファイル操作"
STATIC = "公開版だけ: 閲覧専用の印・公開サイトの案内"
LOCAL_JS = "app.js: 手元のサーバに話す部分（Rhino の状態・適用・名前変更・共有メニュー）"
PROJECT_HEADER_LOCAL = {
    "#titleEdit": EDIT, "input#titleEdit": EDIT,
    "#sheetShare": SHARE, "#sheetShareSum": SHARE, "summary#sheetShareSum": SHARE, "summary:共有 ▾": SHARE,
    "#sheetPublish": SHARE, "button#sheetPublish": SHARE, "button:Web 公開": SHARE,
    "#sheetPublicLink": SHARE, "a#sheetPublicLink": SHARE, "a:公開ページを開く ↗": SHARE,
    "#sheetExport": SHARE, "button#sheetExport": SHARE, "button:閲覧用に書き出す": SHARE,
    "#pubDlg": SHARE, "dialog#pubDlg": SHARE, "button:キャンセル": SHARE, "button:公開を停止": SHARE, "button:今すぐ更新": SHARE,
    "#sheetMore": FILES, "summary:その他 ▾": FILES, "#sheetFolder": FILES, "button#sheetFolder": FILES,
    "button:フォルダを開く": FILES, "#sheetMoreReviews": FILES, "#sheetDelete": FILES, "button#sheetDelete": FILES,
    "button:プロジェクトを削除…": FILES,
    "#bridge": RHINO, "script:app": LOCAL_JS,
}
PROJECT_HEADER_PUBLIC = {"span.readonly": STATIC}
INTENDED = {
    "list": {
        "local": {
            "#bridge": RHINO, "script:app": LOCAL_JS,
            "#selall": EDIT, "input#selall": EDIT, "label:すべて選択": EDIT, "#delsel": EDIT, "button#delsel": EDIT,
            "button:選択を削除": EDIT, "input.psel": EDIT, "summary:…": EDIT,
            "button[data-act=rename]": EDIT, "button:名前を変更…": EDIT, "button[data-act=memo]": EDIT,
            "button:メモを編集…": EDIT, "button[data-act=delete]": EDIT, "button:削除…": EDIT,
            "button[data-act=folder]": FILES, "button:フォルダを開く": FILES,
            "#dlg": EDIT, "dialog#dlg": EDIT, "#dlgform": EDIT, "#dlgtitle": EDIT, "#dlgbody": EDIT,
            "#dlgcancel": EDIT, "button#dlgcancel": EDIT, "button:キャンセル": EDIT, "#dlgok": EDIT, "button#dlgok": EDIT,
            "button:OK": EDIT,
        },
        "public": {"a:生成の進捗": STATIC, "span.readonly": STATIC},
    },
    "sheet": {"local": dict(PROJECT_HEADER_LOCAL, **{"button.apply-btn": RHINO, "button:Rhino に適用": RHINO}),
              "public": PROJECT_HEADER_PUBLIC},
    # the map's 評価指標を計算 dialog has a キャンセル on both sides (its button is hidden on the published page)
    "map": {"local": {k: v for k, v in PROJECT_HEADER_LOCAL.items() if k != "button:キャンセル"},
            "public": PROJECT_HEADER_PUBLIC},
    "comments": {"local": PROJECT_HEADER_LOCAL, "public": PROJECT_HEADER_PUBLIC},
    "viewer": {"local": {"#bridge": RHINO, "script:app": LOCAL_JS}, "public": {"span.readonly": STATIC}},
}

SKIP_IDS = re.compile(r"^M\d{6}$")  # model rows: data, not UI


class UIParts(HTMLParser):
    """Controls, ids and app scripts of one page."""
    CONTROLS = {"a", "button", "input", "select", "textarea", "summary", "label", "dialog"}

    def __init__(self):
        super().__init__()
        self.parts, self.stack, self.in_script = set(), [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id") and not SKIP_IDS.match(a["id"]):
            self.parts.add("#" + a["id"])
        if tag == "script":
            self.in_script = a
            src = a.get("src") or ""
            name = os.path.basename(src.split("?")[0])
            if name.endswith(".js") and not src.split("?")[0].startswith(("data/", "vendor/")) \
                    and "/data/" not in src and "/vendor/" not in src and name != "ghde_runtime.js":
                self.parts.add("script:" + name[:-3])
            return
        if tag == "span" and "readonly" in (a.get("class") or "").split():
            self.parts.add("span.readonly")
        if tag in self.CONTROLS:
            cls = (a.get("class") or "").split()
            if a.get("id"):
                self.parts.add(tag + "#" + a["id"])
            elif cls and cls[0] in ("psel", "apply-btn"):
                self.parts.add(tag + "." + cls[0])
            for k in ("data-act", "data-view", "data-tab", "data-sort", "data-key"):
                if a.get(k) and not a[k].startswith("v:"):
                    self.parts.add("%s[%s=%s]" % (tag, k, a[k]))
            self.stack.append([tag, ""])

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = None
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                t, text = self.stack.pop(i)
                text = " ".join(text.split())
                # the labels people read; link texts with digits are names / model ids (data, not UI)
                if text and t in ("button", "summary", "label", "a") and not (t == "a" and re.search(r"\d", text)):
                    self.parts.add("%s:%s" % (t, text))
                break

    def handle_data(self, data):
        if self.in_script is not None:  # the published pages load modules through the runtime: import "ghde/x"
            for m in re.findall(r'import "ghde/(\w+)"', data):
                if m != "static":
                    self.parts.add("script:" + m)
            return
        for s in self.stack:
            s[1] += data


def parts(html):
    p = UIParts()
    p.feed(html)
    return p.parts


class UIParityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(self.tmp, "appdata")})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = load_config(FIXTURE)
        self.cfg["data_dir"] = os.path.join(self.tmp, "out")
        self.cfg["log_dir"] = os.path.join(self.tmp, "logs")
        self.cfg["project_name"] = "屋根A"
        fake = FakeBridge(self.cfg)
        cfg, opts = generate.apply_cli(self.cfg, generate.build_parser().parse_args(["--values", "1,2,3", "4,5,6"]))
        self.proj = projects.create_project(cfg)
        generate.run(cfg, opts, client=fake, project_dir=self.proj)
        self.pid = os.path.basename(self.proj)
        self.local = create_app(self.cfg, client=fake).test_client()
        site = publish.Site(self.cfg)  # the published site, built on disk (no upload)
        self.slug, _ = site.build_project(self.proj)
        site.write_index()
        self.site = site.root

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pages(self):
        base = "/p/%s/" % self.pid
        def pub(*p):
            with open(os.path.join(self.site, *p), encoding="utf-8") as f:
                return f.read()
        get = lambda u: self.local.get(u).get_data(as_text=True)  # noqa: E731
        return {"list": (get("/"), pub("index.html")),
                "sheet": (get(base), pub(self.slug, "index.html")),
                "map": (get(base + "map"), pub(self.slug, "map.html")),
                "comments": (get(base + "comments"), pub(self.slug, "comments.html")),
                "viewer": (get(base + "3d/M000001"), pub(self.slug, "viewer.html"))}

    def test_local_and_published_pages_have_the_same_ui(self):
        problems = []
        for page, (local, public) in self.pages().items():
            pl, pp = parts(local), parts(public)
            for side, only, allowed in (("local", pl - pp, INTENDED[page]["local"]),
                                        ("public", pp - pl, INTENDED[page]["public"])):
                extra = sorted(only - set(allowed))
                if extra:
                    problems.append("%s: only %s has %s" % (page, side, extra))
            # an intended difference that no longer exists is stale: drop it from INTENDED
            for side, only, allowed in (("local", pl - pp, INTENDED[page]["local"]),
                                        ("public", pp - pl, INTENDED[page]["public"])):
                stale = sorted(k for k in allowed if k not in only and k in (pl | pp))
                if stale:
                    problems.append("%s: INTENDED %s lists parts both sides now have: %s" % (page, side, stale))
        self.assertFalse(problems, "\n" + "\n".join(problems) +
                         "\n→ 両方に入れるか、意図的な違いなら INTENDED に理由と一緒に足してください")


if __name__ == "__main__":
    unittest.main()
