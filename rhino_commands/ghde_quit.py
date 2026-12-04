#! python3
"""Rhino command GHDEQuit: Bridge と Web サーバを停止し、パネルを閉じる
Registered as an alias by install_commands.py:  GHDEQuit -> _-RunPythonScript "<this file>"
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
from rhino_bridge import _state, explorer_panel, runner, server  # noqa: E402

if runner.is_running():
    Rhino.RhinoApp.WriteLine("[GHDE] 生成中です。先に GHDEStop で停止してください")
else:
    if getattr(_state, "ui", None) is not None:
        _state.ui.form.Close()
    explorer_panel.stop_web_process(getattr(_state, "web_proc", None))
    _state.web_proc = None
    server.stop()
    Rhino.RhinoApp.WriteLine("[GHDE] Bridge と Web サーバを停止しました")
