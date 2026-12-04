; GH Design Explorer installer (Inno Setup 6). Build: installer\build.bat -> installer\Output\
; Per-user install (no admin rights). The web server runs on Rhino 8's own Python with the packages
; bundled in {app}\lib (build.bat fetches them), so nothing is downloaded on the user's PC.

#define AppName "GH Design Explorer"
; the one version number: ..\VERSION (also shown in the panel title and on the web project list)
#define VerFile FileOpen(AddBackslash(SourcePath) + "..\VERSION")
#define AppVersion FileRead(VerFile)
#expr FileClose(VerFile)
#undef VerFile

[Setup]
AppId={{D2E4921E-479F-405D-A7B1-3F6DCE5B3248}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=kitwk
; fixed folder: its name marks the Rhino aliases as ours (install_commands.py / uninstall_commands.py)
DefaultDirName={localappdata}\Programs\GH_Design_Explorer
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
LicenseFile=..\LICENSE
OutputDir=Output
OutputBaseFilename=GH_Design_Explorer_Setup_{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#AppName}

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Files]
Source: "..\analysis\*"; DestDir: "{app}\analysis"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\common\*"; DestDir: "{app}\common"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\gh_engine\*"; DestDir: "{app}\gh_engine"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\rhino_bridge\*"; DestDir: "{app}\rhino_bridge"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\rhino_commands\*"; DestDir: "{app}\rhino_commands"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\web_explorer\*"; DestDir: "{app}\web_explorer"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\*.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\VERSION"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\*"; DestDir: "{app}\docs"; Flags: recursesubdirs ignoreversion
Source: "build\lib\*"; DestDir: "{app}\lib"; Excludes: "__pycache__,*.pyc"; Flags: recursesubdirs ignoreversion
; config.json, backup\ and logs\ are created on use and kept on update / uninstall

; Files dropped or renamed in a newer version stay behind on an update: list them here (Type: files).
[InstallDelete]
Type: filesandordirs; Name: "{app}\lib"
Type: files; Name: "{app}\web_explorer\static\map3d.js"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\lib"
Type: filesandordirs; Name: "{app}\common\__pycache__"
Type: filesandordirs; Name: "{app}\gh_engine\__pycache__"
Type: filesandordirs; Name: "{app}\rhino_bridge\__pycache__"
Type: filesandordirs; Name: "{app}\rhino_commands\__pycache__"
Type: filesandordirs; Name: "{app}\web_explorer\__pycache__"

[Run]
Filename: "{code:RhinoExe}"; Parameters: "/nosplash /runscript=""_-RunPythonScript {code:InstallScript}"""; \
  Description: "Rhino 8 を起動して GHDE コマンドを登録する（初回は必須）"; \
  Flags: postinstall nowait skipifsilent; Check: HasRhino

[Code]
function RhinoDir(var Dir: String): Boolean;
begin
  // HKLM64: Rhino 8 is 64-bit only, and plain HKLM reads the 32-bit view from this 32-bit setup
  Result := IsWin64 and RegQueryStringValue(HKLM64, 'SOFTWARE\McNeel\Rhinoceros\8.0\Install', 'Path', Dir)
            and FileExists(AddBackslash(Dir) + 'Rhino.exe');
end;

function HasRhino: Boolean;
var Dir: String;
begin
  Result := RhinoDir(Dir);
end;

function RhinoExe(Param: String): String;
var Dir: String;
begin
  if RhinoDir(Dir) then Result := AddBackslash(Dir) + 'Rhino.exe' else Result := '';
end;

// quotes cannot be nested inside /runscript="...": a path with spaces goes in its 8.3 short form
function InstallScript(Param: String): String;
begin
  Result := ExpandConstant('{app}\rhino_commands\install_commands.py');
  if Pos(' ', Result) > 0 then Result := GetShortName(Result);
end;

function RhinoRunning: Boolean;
var Locator, Service, Procs: Variant;
begin
  Result := False;
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Procs := Service.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name = ''Rhino.exe''');
    Result := Procs.Count > 0;
  except
    // no WMI: install anyway
  end;
end;

// a running Rhino keeps the old modules (and its web server the old code) after files are replaced
function InitializeSetup: Boolean;
begin
  Result := True;
  if WizardSilent then Exit;
  while Result and RhinoRunning do
    Result := MsgBox('Rhino が起動しています。' + #13#10 +
                     '開いている Rhino をすべて閉じてから［OK］を押してください（［キャンセル］でインストールを中止）。',
                     mbError, MB_OKCANCEL) = IDOK;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not HasRhino and not WizardSilent then
    MsgBox('Rhino 8 が見つかりませんでした。Rhino 8 を入れてから、Rhino のコマンドラインで次を実行してください。' + #13#10#13#10 +
           '_-RunPythonScript "' + ExpandConstant('{app}') + '\rhino_commands\install_commands.py"', mbInformation, MB_OK);
end;

function InitializeUninstall: Boolean;
begin
  Result := MsgBox('Rhino に登録したコマンド（GHDE など）は自動では外れません。' + #13#10 +
                   '外す場合は、先に Rhino で GHDEUninstall を実行してください。' + #13#10#13#10 +
                   '設定（config.json）と生成したデータは残ります。アンインストールを続けますか？',
                   mbConfirmation, MB_YESNO) = IDYES;
end;
