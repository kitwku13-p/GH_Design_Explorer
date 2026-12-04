#! python3
"""Register the GH Design Explorer commands as Rhino command aliases (run once).

Run in Rhino:  _-RunPythonScript "<install folder>\\rhino_commands\\install_commands.py"
Remove again:  GHDEUninstall   (or run uninstall_commands.py)

Existing aliases with the same name that were NOT created by this tool are
left untouched (reported on the command line).
"""
import os
import subprocess

import Rhino

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    HERE = os.path.join(os.path.expanduser("~"), "GH_Design_Explorer", "rhino_commands")

COMMANDS = [
    ("GHDE", "ghde_open.py", "パネルを開く"),
    ("GHDEGenerate", "ghde_generate.py", "保存済みの設定で生成を開始"),
    ("GHDEStop", "ghde_stop.py", "生成を停止"),
    ("GHDEWeb", "ghde_web.py", "プロジェクト一覧をブラウザで開く"),
    ("GHDEQuit", "ghde_quit.py", "Bridge と Web サーバを停止"),
    ("GHDEUninstall", "uninstall_commands.py", "これらのコマンドを削除"),
]
MARK = "GH_Design_Explorer"
# same as common.config.RHINO_PYTHON: the web server runs on Rhino 8's own Python
RHINO_PYTHON = os.path.join(os.path.expanduser("~"), ".rhinocode", "py39-rh8", "python.exe")


def macro(script):
    return '! _-RunPythonScript "%s"' % os.path.join(HERE, script)


def install():
    aliases = Rhino.ApplicationSettings.CommandAliasList
    for name, script, desc in COMMANDS:
        m = macro(script)
        if aliases.IsAlias(name):
            current = aliases.GetMacro(name) or ""
            if MARK not in current:
                Rhino.RhinoApp.WriteLine("[GHDE] %s は別の用途で登録済みのため変更しません: %s" % (name, current))
                continue
            aliases.SetMacro(name, m)
            state = "更新"
        else:
            aliases.Add(name, m)
            state = "登録"
        Rhino.RhinoApp.WriteLine("[GHDE] %s %-14s %s" % (state, name, desc))
    Rhino.RhinoApp.WriteLine("[GHDE] コマンドラインに GHDE と入力するとパネルが開きます")


def install_packages():
    """Flask etc. for the web server, in <install folder>\\lib (see common/__init__.py), apart from the
    packages of Rhino's own Python. The installer bundles them; a plain folder copy downloads them once."""
    lib = os.path.join(os.path.dirname(HERE), "lib")
    if all(os.path.isdir(os.path.join(lib, m)) for m in ("flask", "blake3")):
        return
    if not os.path.isfile(RHINO_PYTHON):
        Rhino.RhinoApp.WriteLine("[GHDE] Rhino の Python が見つかりません: %s" % RHINO_PYTHON)
        return
    Rhino.RhinoApp.WriteLine("[GHDE] Web サーバ用の部品（Flask など）をダウンロードしています…（1 分ほど）")
    req = os.path.join(os.path.dirname(HERE), "requirements.txt")
    try:
        r = subprocess.run([RHINO_PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade",
                            "--target", lib, "-r", req],
                           capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                           timeout=600)
        ok, out = r.returncode == 0, (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
    except Exception as e:
        ok, out = False, str(e)
    if ok:
        Rhino.RhinoApp.WriteLine("[GHDE] 部品のインストールが完了しました")
    else:
        Rhino.RhinoApp.WriteLine("[GHDE] 部品をインストールできません（インターネット接続を確認して、もう一度実行してください）: %s"
                                 % (out.splitlines()[-1] if out else "不明なエラー"))


install()
install_packages()
