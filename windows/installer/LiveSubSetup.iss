; LiveSub for Windows - Inno Setup Installer Script
; Produces a single-file Windows installer: LiveSub-Setup-<version>-x64.exe

#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif

#define AppName "LiveSub"
#define AppPublisher "LiveSub Project"
#define AppURL "https://github.com/IvanSusa/LiveSub"
#define AppExeName "LiveSub.exe"

[Setup]
AppId={{8D6E4921-4B3C-4E8A-9C1B-2E4D9F7A1102}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=LiveSub-Setup-{#AppVersion}-x64
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式 (Create Desktop Shortcut)"; GroupDescription: "快捷方式 (Shortcuts):"
Name: "vbcableguide"; Description: "安装完成后打开 VB-Cable 虚拟声卡下载页（可选：仅当需要把英文语音送入 Zoom/腾讯会议时）"; GroupDescription: "虚拟声卡（可选）:"; Flags: unchecked

[Files]
Source: "..\dist\LiveSub\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "https://vb-audio.com/Cable/"; Flags: shellexec runasoriginaluser postinstall skipifsilent; Tasks: vbcableguide
Filename: "{app}\{#AppExeName}"; Description: "立即启动 LiveSub 实时双语同传 (Launch LiveSub)"; Flags: nowait postinstall skipifsilent
