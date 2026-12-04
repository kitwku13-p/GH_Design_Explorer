@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
rem Rhino 8's own Python (packages installed by install_commands.py), else the py launcher
set "PY=%USERPROFILE%\.rhinocode\py39-rh8\python.exe"
if not exist "%PY%" set "PY=py"
start "" http://127.0.0.1:5000
"%PY%" -X utf8 web_explorer\app.py
