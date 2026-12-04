#! python3
"""Stop the GH Design Explorer bridge.  _-RunPythonScript "...\\rhino_bridge\\stop_bridge.py" """
import sys

mod = sys.modules.get("rhino_bridge.server")
if mod is not None and mod.stop():
    print("GH Design Explorer bridge stopped")
else:
    print("GH Design Explorer bridge is not running")
