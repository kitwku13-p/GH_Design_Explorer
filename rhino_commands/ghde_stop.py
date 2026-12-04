#! python3
"""Rhino command GHDEStop: 実行中の生成を停止する
Registered as an alias by install_commands.py:  GHDEStop -> _-RunPythonScript "<this file>"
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
from rhino_bridge import runner  # noqa: E402

if runner.stop():
    Rhino.RhinoApp.WriteLine("[GHDE] 停止を要求しました（処理中のモデルが終わり次第、停止して値を戻します）")
else:
    Rhino.RhinoApp.WriteLine("[GHDE] 実行中の生成はありません")
