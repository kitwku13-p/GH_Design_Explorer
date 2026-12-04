import os
import sys

# Flask etc. that the installer bundles in <install folder>\lib, built for Rhino 8's Python 3.9 (binary
# wheels would not load in another version). Appended, so packages already installed elsewhere still win.
_LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")
if sys.version_info[:2] == (3, 9) and os.path.isdir(_LIB) and _LIB not in sys.path:
    sys.path.append(_LIB)
