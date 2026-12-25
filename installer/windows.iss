; The Windows installer. Built with Inno Setup: iscc /DVersion=1.2.3 installer\windows.iss
; It needs no administrator. Agent Bridge installs Claude Code and Codex when it first opens.
[Setup]
AppId={{6E0B6C0A-6B0E-4C55-9D3B-0B7F4C1F2A61}
AppName=Agent Bridge
AppVersion={#Version}
AppPublisher=Agent Bridge
AppPublisherURL=https://github.com/j0E9/agent-bridge
DefaultDirName={autopf}\Agent Bridge
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
SourceDir=..
OutputDir=.
OutputBaseFilename=agent-bridge-windows-setup
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\Agent Bridge.exe
WizardStyle=modern
Compression=lzma2
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Messages]
FinishedLabel=Agent Bridge is installed.%n%nWhen it first opens, it downloads Claude Code and Codex if they are missing. Then press the two Sign in buttons.

[Tasks]
Name: desktopicon; Description: "Put a shortcut on the desktop"

[Files]
Source: "agent-bridge-windows.exe"; DestDir: "{app}"; DestName: "Agent Bridge.exe"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Agent Bridge"; Filename: "{app}\Agent Bridge.exe"
Name: "{autodesktop}\Agent Bridge"; Filename: "{app}\Agent Bridge.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Agent Bridge.exe"; Description: "Open Agent Bridge"; Flags: nowait postinstall skipifsilent
