; The installer. build.sh passes the version: ISCC /DVersion=0.8.0 setup.iss
[Setup]
AppId={{6C1B8F0E-6D0B-4C0C-9E55-5B1A0C7E51C4}
AppName=StowLock
AppVersion={#Version}
AppPublisher=Agnibha Sarkar
AppPublisherURL=https://github.com/agnibha11/StowLock
AppSupportURL=https://github.com/agnibha11/StowLock/issues
DefaultDirName={autopf}\StowLock
DisableProgramGroupPage=yes
DisableDirPage=yes
LicenseFile=..\..\LICENSE
SetupIconFile=..\..\data\icons\stowlock.ico
UninstallDisplayIcon={app}\StowLock.exe
UninstallDisplayName=StowLock
; In Program Files, where only an administrator can change what runs with administrator rights.
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 22H2
MinVersion=10.0.19045
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
OutputDir=..\..\dist
OutputBaseFilename=StowLock-{#Version}-setup

[Tasks]
Name: desktop; Description: "Put StowLock on the desktop"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\StowLock\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"
Source: "..\..\NOTICE"; DestDir: "{app}"
Source: "..\..\LICENSES\*"; DestDir: "{app}\LICENSES"
Source: "..\..\dist\licenses\*"; DestDir: "{app}\LICENSES"; Flags: recursesubdirs skipifsourcedoesntexist

[Icons]
Name: "{autoprograms}\StowLock"; Filename: "{app}\StowLock.exe"; Comment: "Back up, sync and unlock external drives"
Name: "{autodesktop}\StowLock"; Filename: "{app}\StowLock.exe"; Tasks: desktop

[Run]
Filename: "{app}\StowLock.exe"; Description: "Open StowLock"; Flags: postinstall nowait skipifsilent runasoriginaluser

; An update stopped the background program. Without this it would start again only with the next session.
Filename: "{app}\StowLock.exe"; Parameters: "--background"; Check: InBackground; Flags: nowait runasoriginaluser

[UninstallRun]
Filename: "{app}\StowLock.exe"; Parameters: "--remove"; RunOnceId: "Background"; Flags: runhidden

[Code]
function InBackground: Boolean;
begin
  Result := RegValueExists(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'StowLock');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  { The command line can name another folder. Other people who use the computer could change the files there,
    and StowLock asks the drive for its password with administrator rights. }
  if CompareText(ExtractFileDir(ExpandFileName(ExpandConstant('{app}'))), ExpandConstant('{autopf}')) <> 0 then begin
    Result := 'StowLock can only be installed in ' + ExpandConstant('{autopf}') + ', where other people who use ' +
      'this computer cannot change it.';
    Exit;
  end;
  { An earlier version may be running in the background, and would keep its files in use. }
  if FileExists(ExpandConstant('{app}\StowLock.exe')) then
    Exec(ExpandConstant('{app}\StowLock.exe'), '--stop', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
