; RadioTerminal_setup.iss - Inno Setup 6/7 script for RadioTerminal.
;
; Packs the folder build from lag_exe.bat (radioterminal.exe, waterfall_monitor.exe,
; config.py and the shared _internal folder) into one RadioTerminal_setup_v<N>.exe.
; The installer copies the folder ONCE to %LOCALAPPDATA%\Programs\RadioTerminal, so the
; program starts without unpacking anything (unlike a PyInstaller --onefile exe).
;
; Per-user install without administrator rights: RadioTerminal writes its settings
; (.radioterminal_settings.json), _debug.log and the waterfall exchange files next to
; the exe, and a normal user cannot write inside Program Files.
;
; lag_exe.bat runs it as:
;   ISCC.exe /DAppVersion=<APP_VERSION> /DSourceDir=<All_File> /DOutputDir=<dist\release> RadioTerminal_setup.iss
; Without /D the defaults below apply; relative paths are relative to this script's folder.

#ifndef AppVersion
  #define AppVersion "0"
#endif
#ifndef SourceDir
  #define SourceDir "dist\release\All_File"
#endif
#ifndef OutputDir
  #define OutputDir "dist\release"
#endif

[Setup]
AppId={{4A5E24C1-AFC4-4FDD-9F87-FB6EE1E3F4F9}
AppName=RadioTerminal
AppVersion={#AppVersion}
AppVerName=RadioTerminal v{#AppVersion}
AppPublisher=LA5VNA
DefaultDirName={localappdata}\Programs\RadioTerminal
DefaultGroupName=RadioTerminal
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=RadioTerminal_setup_v{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\radioterminal.exe
CloseApplications=yes

[InstallDelete]
; Remove the libraries of an older version first, so no stale file is left in _internal.
; Settings, logs and config.py in {app} are not touched here.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\RadioTerminal"; Filename: "{app}\radioterminal.exe"; WorkingDir: "{app}"
Name: "{group}\Uninstall RadioTerminal"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\radioterminal.exe"; WorkingDir: "{app}"; Description: "Start RadioTerminal"; Flags: nowait postinstall skipifsilent
