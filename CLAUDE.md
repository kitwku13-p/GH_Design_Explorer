# GH Design Explorer

- Reports and replies to the user are in Japanese.
- The local web UI (`web_explorer/templates/`) and the published / exported pages (`web_explorer/templates/share/`,
  `web_explorer/publish.py`) must offer the same UI, except for deliberate read-only differences (Rhino, editing,
  sharing, local file paths). When you change the UI of one side, change the other side in the same change, or record
  the difference with its reason in `INTENDED` in `tests/test_ui_parity.py`. That test fails on any part present on
  one side only. Rules: docs/developer.md「UI を揃える」.
- The installed copy (`%LOCALAPPDATA%\Programs\GH_Design_Explorer`) is what Rhino runs: a repository change reaches it
  only through `installer\build.bat` and the installer. Releases: docs/developer.md「インストーラーを作る・配る」.
- Run the tests with `py -X utf8 -m unittest discover -s tests -t .`.
