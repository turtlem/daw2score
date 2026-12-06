; Inno Setup script for Riffdesk (formerly daw2score). Built by packaging/build.py, which passes AppVersion,
; SourceDir (the PyInstaller folder dist/Riffdesk) and OutputDir.

#ifndef AppVersion
  #error AppVersion not defined: run packaging/build.py
#endif

[Setup]
; never change AppId: upgrades and uninstall find the installed copy by it
AppId={{46FE6A2F-48D0-4FE1-8C09-D7FAAD4F0A59}
AppName=Riffdesk
AppVersion={#AppVersion}
AppVerName=Riffdesk {#AppVersion}
AppPublisher=turtlem
AppPublisherURL=https://github.com/turtlem/daw2score
AppSupportURL=https://github.com/turtlem/daw2score/issues
AppUpdatesURL=https://github.com/turtlem/daw2score/releases
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Riffdesk
; an upgrade from daw2score keeps its folder (same AppId: UsePreviousAppDir)
DefaultDirName={autopf}\Riffdesk
DefaultGroupName=Riffdesk
DisableProgramGroupPage=yes
; per-user install by default (no administrator rights needed), all users on request
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
LicenseFile=..\LICENSE
SetupIconFile=..\gp_export\assets\daw2score.ico
UninstallDisplayIcon={app}\Riffdesk.exe
UninstallDisplayName=Riffdesk {#AppVersion}
OutputDir={#OutputDir}
OutputBaseFilename=Riffdesk-{#AppVersion}-setup
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
; .riffdesk playlists open in the app (HKCU / HKLM per install mode)
ChangesAssociations=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; an upgrade replaces the whole bundled runtime (no stale modules from the previous version)
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"
; daw2score (before the rename): its exe and shortcuts
Type: files; Name: "{app}\daw2score.exe"
Type: files; Name: "{autoprograms}\daw2score.lnk"
Type: files; Name: "{autodesktop}\daw2score.lnk"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Riffdesk"; Filename: "{app}\Riffdesk.exe"
Name: "{autodesktop}\Riffdesk"; Filename: "{app}\Riffdesk.exe"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Classes\.riffdesk"; ValueType: string; ValueName: ""; ValueData: "Riffdesk.Playlist"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\Riffdesk.Playlist"; ValueType: string; ValueName: ""; ValueData: "Riffdesk playlist"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\Riffdesk.Playlist\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\Riffdesk.exe,0"
Root: HKA; Subkey: "Software\Classes\Riffdesk.Playlist\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\Riffdesk.exe"" ""%1"""

[Run]
Filename: "{app}\Riffdesk.exe"; Description: "{cm:LaunchProgram,Riffdesk}"; Flags: nowait postinstall skipifsilent
; update from the app (updates.py: /SILENT): start it again once installed
Filename: "{app}\Riffdesk.exe"; Flags: nowait skipifnotsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
; settings (registry), the log, caches and stems in %LOCALAPPDATA%\Riffdesk are user data: kept
