; LANflix installer (Inno Setup 6.3+/7). Build with tools\build-installer.ps1,
; which passes the defines below. Do not hand-edit paths here.
;
; Per-user install into %LOCALAPPDATA%\Programs\LANflix: the app writes its
; settings, logs and rclone cache next to itself, so it must NOT live in
; Program Files. Only the optional WinFsp driver asks for admin rights.

#ifndef AppVersion
  #error AppVersion not defined - build with tools\build-installer.ps1
#endif
#ifndef SourceDir
  #error SourceDir not defined (the staged LANflix folder from build-release.ps1)
#endif
#ifndef WinFspMsi
  #error WinFspMsi not defined (path to the WinFsp .msi)
#endif

[Setup]
AppId={{8B9BF984-08B7-4444-BB37-D97A756FF1F0}
AppName=LANflix
AppVersion={#AppVersion}
AppVerName=LANflix {#AppVersion}
AppPublisher=Tanvir Bin Zahid
AppPublisherURL=https://github.com/tanvirbinzahid/LanFlix
DefaultDirName={autopf}\LANflix
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=LANflix-Setup-{#AppVersion}
SetupIconFile=..\assets\LANflix.ico
UninstallDisplayIcon={app}\LANflix.exe
UninstallDisplayName=LANflix
WizardStyle=modern
Compression=lzma2/ultra64
SolidCompression=yes
; We stop our own processes ourselves (stop-lanflix.ps1); never let Restart
; Manager touch other pythonw.exe apps on the machine.
CloseApplications=no

[Tasks]
Name: "winfsp"; Description: "Install WinFsp (required for rclone mounts; asks for admin rights)"; Check: not WinFspInstalled
Name: "autostart"; Description: "Start LANflix when I sign in (mounts your media, then opens the dashboard)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "stop-lanflix.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WinFspMsi}"; DestDir: "{tmp}"; DestName: "winfsp.msi"; Flags: deleteafterinstall; Tasks: winfsp

[Icons]
Name: "{autoprograms}\LANflix"; Filename: "{app}\LANflix.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\LANflix"; Filename: "{app}\LANflix.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\LANflix"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\launch-controller.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\LANflix.exe"; Tasks: autostart

[Run]
Filename: "msiexec.exe"; Parameters: "/i ""{tmp}\winfsp.msi"" /qb /norestart"; Verb: "runas"; Flags: shellexec waituntilterminated; StatusMsg: "Installing WinFsp..."; Tasks: winfsp
Filename: "{app}\LANflix.exe"; Description: "Launch LANflix now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\stop-lanflix.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "StopLANflix"

[UninstallDelete]
; Runtime clutter only. settings.json and mount-links.json are kept so a
; reinstall keeps your setup; delete the folder by hand to remove them.
Type: files; Name: "{app}\*.log"
Type: filesandordirs; Name: "{app}\.rclone-cache"
Type: filesandordirs; Name: "{app}\TEMp"
Type: filesandordirs; Name: "{app}\.deploy-backups"
Type: dirifempty; Name: "{app}"

[Code]
function WinFspInstalled: Boolean;
var Dir: String;
begin
  Result := RegQueryStringValue(HKLM32, 'SOFTWARE\WinFsp', 'InstallDir', Dir)
            and DirExists(Dir);
end;

// Upgrades: stop the running copy (watchdog, GUI, its rclone) before files
// are replaced. Plex is never touched.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Script: String; Code: Integer;
begin
  Result := '';
  Script := ExpandConstant('{app}\stop-lanflix.ps1');
  if FileExists(Script) then
    Exec('powershell.exe', '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + Script + '"',
         '', SW_HIDE, ewWaitUntilTerminated, Code);
end;
