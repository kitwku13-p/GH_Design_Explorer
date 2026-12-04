#! python3
"""Remove the GH Design Explorer command aliases (only those created by install_commands.py)."""
import Rhino

NAMES = ("GHDE", "GHDEGenerate", "GHDEStop", "GHDEWeb", "GHDEQuit", "GHDEUninstall")
aliases = Rhino.ApplicationSettings.CommandAliasList
for name in NAMES:
    if aliases.IsAlias(name) and "GH_Design_Explorer" in (aliases.GetMacro(name) or ""):
        aliases.Delete(name)
        Rhino.RhinoApp.WriteLine("[GHDE] 削除 %s" % name)
Rhino.RhinoApp.WriteLine("[GHDE] コマンドを削除しました（再登録: install_commands.py）")
