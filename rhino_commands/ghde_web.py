#! python3
"""Rhino command GHDEWeb: プロジェクト一覧（または最後のプロジェクト）をブラウザで開く
Registered as an alias by install_commands.py:  GHDEWeb -> _-RunPythonScript "<this file>"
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

import os  # noqa: E402
import webbrowser  # noqa: E402

import Rhino  # noqa: E402
from common import projects  # noqa: E402
from common.config import load_config  # noqa: E402
from rhino_bridge import _state, explorer_panel, runner  # noqa: E402

cfg = load_config()
try:
    state = explorer_panel.ensure_web_server(cfg)
    url = projects.web_base_url(cfg) + "/"
    last = getattr(_state, "last_project", None)
    if runner.is_running() and last and os.path.isdir(last):
        url = projects.project_url(cfg, last)  # follow the running generation
    if state == "started":
        explorer_panel.wait_web_ready(cfg)
    webbrowser.open(url)
    Rhino.RhinoApp.WriteLine("[GHDE] %s" % url)
except Exception as e:
    Rhino.RhinoApp.WriteLine("[GHDE] Web を開けません: %s" % e)
