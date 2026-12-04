#! python3
"""Start (or restart) the GH Design Explorer bridge inside Rhino 8.

Run in Rhino:  _-RunPythonScript "<install folder>\\rhino_bridge\\start_bridge.py"
The server keeps running in a background thread after this script returns.
"""
import importlib
import os
import sys

try:
    _here = os.path.dirname(os.path.abspath(__file__))
except NameError:  # fallback if the host does not define __file__
    _here = os.path.join(os.path.expanduser("~"), "GH_Design_Explorer", "rhino_bridge")
ROOT = os.path.dirname(_here)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Reload code modules so edits take effect without restarting Rhino
# (rhino_bridge._state is intentionally not reloaded).
for _name in ("common.config", "gh_engine.gh_params", "rhino_bridge.capture", "rhino_bridge.server"):
    if _name in sys.modules:
        importlib.reload(sys.modules[_name])  # dependencies first
    else:
        importlib.import_module(_name)
import rhino_bridge.server  # noqa: E402

url = rhino_bridge.server.start()
print("GH Design Explorer bridge: %s" % url)
