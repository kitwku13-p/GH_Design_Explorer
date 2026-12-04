@echo off
rem usage: generate.bat --count 30   (arguments are passed to gh_engine\generate.py)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
rem Rhino 8's own Python, else the py launcher
set "PY=%USERPROFILE%\.rhinocode\py39-rh8\python.exe"
if not exist "%PY%" set "PY=py"
"%PY%" -X utf8 gh_engine\generate.py %*
