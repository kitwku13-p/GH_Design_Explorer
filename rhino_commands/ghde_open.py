#! python3
"""Rhino command GHDE: 設定・実行パネルを開く（Bridge と Web サーバも起動）
Registered as an alias by install_commands.py:  GHDE -> _-RunPythonScript "<this file>"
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
from rhino_bridge import explorer_panel, server  # noqa: E402

if fresh:
    server.start()  # restart so code edits take effect
else:
    Rhino.RhinoApp.WriteLine("[GHDE] 生成中のため、Bridge は再起動せずにパネルだけ開きます")
explorer_panel.open_panel()
Rhino.RhinoApp.WriteLine("[GHDE] パネルを開きました")
