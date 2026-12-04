#! python3
"""Open the GH Design Explorer panel (starts the bridge and the web server).

Same as the Rhino command GHDE (see rhino_commands/install_commands.py).
Run in Rhino:  _-RunPythonScript "<install folder>\\rhino_bridge\\open_explorer.py"
"""
import os
import runpy

try:
    _here = os.path.dirname(os.path.abspath(__file__))
except NameError:
    _here = os.path.join(os.path.expanduser("~"), "GH_Design_Explorer", "rhino_bridge")
runpy.run_path(os.path.join(os.path.dirname(_here), "rhino_commands", "ghde_open.py"), run_name="__main__")
