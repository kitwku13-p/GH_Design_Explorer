#! python3
"""Rhino command GHDEGenerate: 保存済みの設定で生成を開始する（パネル不要）
Registered as an alias by install_commands.py:  GHDEGenerate -> _-RunPythonScript "<this file>"
"""
import os
import sys

try:
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:
    _root = os.path.join(os.path.expanduser("~"), "GH_Design_Explorer")
if _root not in sys.path:
    sys.path.insert(0, _root)

import importlib  # noqa: E402

from rhino_bridge import boot  # noqa: E402

boot = importlib.reload(boot)  # boot's own module list changes between versions

fresh = boot.load()

import Rhino  # noqa: E402
from common.config import load_config  # noqa: E402
from rhino_bridge import explorer_panel, runner  # noqa: E402

try:
    cfg = load_config()
    if cfg["web"].get("autostart", True):
        explorer_panel.ensure_web_server(cfg)  # so the link in the notification works
    folder = runner.start(cfg)
    Rhino.RhinoApp.WriteLine("[GHDE] 進捗はステータスバーに表示されます。停止: GHDEStop")
except Exception as e:
    Rhino.RhinoApp.WriteLine("[GHDE] 生成を開始できません: %s" % e)
