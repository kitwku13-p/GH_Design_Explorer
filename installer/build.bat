@echo off
rem Builds installer\Output\GH_Design_Explorer_Setup_(VERSION).exe  -- keep this file ASCII (cmd reads it in the ANSI code page)
rem Needs Inno Setup 6 (winget install JRSoftware.InnoSetup) and Rhino 8, whose Python 3.9 fetches the bundled packages
cd /d "%~dp0"
set "PY=%USERPROFILE%\.rhinocode\py39-rh8\python.exe"
if not exist "%PY%" (
  echo Rhino 8 Python not found: %PY%
  exit /b 1
)
rem the packages ship in the installer: no download on the user's PC, and Rhino's own Python stays untouched
if exist build\lib rmdir /s /q build\lib
"%PY%" -m pip install --disable-pip-version-check --target build\lib -r ..\requirements.txt || exit /b 1
set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
"%ISCC%" ghde.iss
