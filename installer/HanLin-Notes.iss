#define HanLinProduct "Notes"
#define HanLinAppIcon "..\assets\hanlin-notes.ico"
#define MyAppName "寒淋笔记"
#define SetupIntroZh "在本机整理笔记、文章和图片。升级便携版时，可以选择原来的程序文件夹。"
#define SetupIntroEn "Organize notes, articles and images on this computer. To upgrade a portable copy, select its existing folder."

#ifndef PayloadDir
  #error Use tools/make-portable.py to prepare PayloadDir.
#endif

#ifndef MyAppVersion
  #error Use tools/make-portable.py to read the project version.
#endif

#include "Brand\HanLinWizard.iss"

[Setup]
AppId={{F4E2BFC9-54D1-479E-A6C2-F716EE8932D7}
AppVersion={#MyAppVersion}
AppPublisher=TangSong777
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} 安装程序
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductTextVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\HanLin\HanLin-Notes
PrivilegesRequired=lowest
OutputBaseFilename=HanLin-Notes-Setup-{#MyAppVersion}
UninstallDisplayIcon={app}\HanLin-Notes.exe
CloseApplicationsFilter=*.exe,*.dll,*.pyd

[Files]
Source: "{#PayloadDir}\HanLin-Notes.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#PayloadDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\寒淋笔记"; Filename: "{app}\HanLin-Notes.exe"; WorkingDir: "{app}"; AppUserModelID: "HanLin.Notes.Desktop"

[Run]
Filename: "{app}\HanLin-Notes.exe"; WorkingDir: "{app}"; Description: "{cm:HanLinLaunch,{cm:HanLinNotesName}}"; Flags: postinstall nowait skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunKey, Command, Exe: string;
begin
  if CurUninstallStep <> usUninstall then exit;
  RunKey := 'Software\Microsoft\Windows\CurrentVersion\Run';
  Exe := '"' + ExpandConstant('{app}\HanLin-Notes.exe') + '"';
  if RegQueryStringValue(HKCU, RunKey, 'HanLin-Notes', Command) and
     ((CompareText(Command, Exe) = 0) or (CompareText(Command, Exe + ' --silent') = 0)) then
    RegDeleteValue(HKCU, RunKey, 'HanLin-Notes');
end;
