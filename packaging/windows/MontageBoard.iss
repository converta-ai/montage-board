#ifndef AppVersion
  #error "AppVersion must be passed to ISCC."
#endif
#ifndef Bundle
  #error "Bundle must be passed to ISCC."
#endif
#ifndef Output
  #error "Output must be passed to ISCC."
#endif
#ifndef OutputName
  #define OutputName "MontageBoard-Setup-x64"
#endif

[Setup]
AppId={{366D3DDC-D314-491B-91A2-0D47F57B39D8}
AppName=Montage Board
AppVersion={#AppVersion}
AppPublisher=Converta AI
DefaultDirName={localappdata}\Programs\Montage Board
DefaultGroupName=Montage Board
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#Output}
OutputBaseFilename={#OutputName}
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\MontageBoard.exe
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
english.DesktopIcon=Create a desktop shortcut
english.Autostart=Start Montage Board when I sign in
english.OpenBoard=Open Montage Board
english.StopFailed=Close Montage Board before continuing. Setup could not stop it safely.
russian.DesktopIcon=Создать ярлык на рабочем столе
russian.Autostart=Запускать Montage Board при входе в Windows
russian.OpenBoard=Открыть Montage Board
russian.StopFailed=Закройте Montage Board. Установщик не смог безопасно остановить приложение.

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"; Flags: unchecked
Name: "autostart"; Description: "{cm:Autostart}"; Flags: unchecked

[InstallDelete]
Type: files; Name: "{userdesktop}\Montage Board.lnk"; Tasks: not desktopicon
Type: files; Name: "{userstartup}\Montage Board.lnk"; Tasks: not autostart

[Files]
Source: "{#Bundle}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Montage Board"; Filename: "{app}\MontageBoard.exe"; Parameters: "--open"
Name: "{userdesktop}\Montage Board"; Filename: "{app}\MontageBoard.exe"; Parameters: "--open"; Tasks: desktopicon
Name: "{userstartup}\Montage Board"; Filename: "{app}\MontageBoard.exe"; Parameters: "--background"; Tasks: autostart

[Run]
Filename: "{app}\MontageBoard.exe"; Parameters: "--open"; Description: "{cm:OpenBoard}"; Flags: postinstall nowait skipifsilent

[Code]
function StopBoard(): Boolean;
var
  Exe: String;
  ExitCode: Integer;
begin
  Exe := ExpandConstant('{app}\MontageBoard.exe');
  Result := not FileExists(Exe);
  if not Result then
    Result := Exec(Exe, '--stop', '', SW_HIDE, ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not StopBoard() then
    Result := CustomMessage('StopFailed');
end;

function InitializeUninstall(): Boolean;
begin
  Result := StopBoard();
  if not Result then
    SuppressibleMsgBox(CustomMessage('StopFailed'), mbError, MB_OK, IDOK);
end;
