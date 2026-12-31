; Inno Setup 6 script for the GhostMap installer.
; iscc /DAppVersion=0.1.0 [/DDistDir=<PyInstaller dist dir incl. runtime\>] ghostmap.iss
; Output: ..\..\dist\GhostMap-Setup-<version>.exe

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef DistDir
  #define DistDir "..\..\build\windows\dist\GhostMap"
#endif

[Setup]
AppId={{7B1F5C0E-3D84-4E0B-9C57-2A6E8F41D9A3}
AppName=GhostMap
AppVersion={#AppVersion}
AppPublisher=toprakbartmoss
AppPublisherURL=https://github.com/toprakbartmoss/GhostMap
AppSupportURL=https://github.com/toprakbartmoss/GhostMap/issues
AppUpdatesURL=https://github.com/toprakbartmoss/GhostMap/releases
DefaultDirName={autopf}\GhostMap
DefaultGroupName=GhostMap
UninstallDisplayIcon={app}\GhostMap.exe
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\icons\ghostmap.ico
LicenseFile=..\..\LICENSE
OutputDir=..\..\dist
OutputBaseFilename=GhostMap-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Always preselect English; Turkish stays selectable in the language dialog.
LanguageDetectionMethod=none

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\GhostMap"; Filename: "{app}\GhostMap.exe"
Name: "{group}\{cm:UninstallProgram,GhostMap}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\GhostMap"; Filename: "{app}\GhostMap.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\GhostMap.exe"; Description: "{cm:LaunchProgram,GhostMap}"; Flags: nowait postinstall skipifsilent

; User data (%LOCALAPPDATA%\GhostMap, %APPDATA%\GhostMap) is intentionally left in place on uninstall.
