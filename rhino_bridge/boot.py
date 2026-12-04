"""Shared start-up for the Rhino command scripts (rhino_commands/*.py).

load() reloads the code modules (dependencies first) so edits take effect
without restarting Rhino - except while a generation is running, when the
running code is left untouched. rhino_bridge._state is never reloaded.
"""
import importlib
import sys

MODULES = ("common.config", "common.projects", "common.notifications", "common.publishing", "common.bridge_client", "common.glb",
           "gh_engine.gh_params", "gh_engine.generate",
           "rhino_bridge.capture", "rhino_bridge.meshing", "rhino_bridge.server", "rhino_bridge.notify", "rhino_bridge.runner",
           "rhino_bridge.explorer_panel")


def generating():
    st = sys.modules.get("rhino_bridge._state")
    t = getattr(st, "gen_thread", None) if st else None
    return t is not None and t.is_alive()


def load():
    """Import (or reload) all modules. Returns False if reloading was skipped (generation running)."""
    import rhino_bridge._state  # noqa: F401  (create once, never reload)
    busy = generating()
    for name in MODULES:
        if name in sys.modules and not busy:
            importlib.reload(sys.modules[name])
        elif name not in sys.modules:
            importlib.import_module(name)
    return not busy
