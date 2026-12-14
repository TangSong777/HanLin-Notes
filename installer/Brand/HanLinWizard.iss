; Shared by HanLin-IME, HanLin-Notes and HanLin-ToDo. Inno Setup 6.6 or newer.
[Setup]
SetupIconFile={#HanLinAppIcon}
WizardStyle=modern light excludelightcontrols hidebevels
WizardBackColor=#FFFCF9
WizardImageFile=Brand\HanLin-Welcome.png
WizardSmallImageFile=Brand\HanLin-Header.png
WizardSmallImageBackColor=#FFFCF9
AppName={cm:HanLin{#HanLinProduct}Name}
DefaultGroupName={cm:HanLin{#HanLinProduct}Name}
UninstallDisplayName={cm:HanLin{#HanLinProduct}Name}
DisableWelcomePage=no
DisableDirPage=no
AppendDefaultDirName=no
DirExistsWarning=no
DisableReadyPage=no
DisableProgramGroupPage=yes
DisableFinishedPage=no
ShowLanguageDialog=no
LanguageDetectionMethod=locale
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
Compression=lzma2
SolidCompression=yes
MinVersion=10.0
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os

[Languages]
Name: "chinese"; MessagesFile: "Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
chinese.WelcomeLabel1=安装 [name]
chinese.WelcomeLabel2={#SetupIntroZh}
chinese.WizardSelectDir=选择安装位置
chinese.SelectDirDesc=选择 [name] 的安装文件夹。
chinese.SelectDirLabel3=请选择该软件的安装文件夹。覆盖升级时，请选择原目录。
chinese.ReadyLabel1=确认下方位置，然后点击「安装」。
chinese.FinishedHeadingLabel=安装完成
chinese.FinishedLabel=[name] 已安装。
chinese.FinishedLabelNoIcons=[name] 已安装。
chinese.ButtonBack=上一步(&B)
chinese.ButtonNext=下一步(&N)
chinese.ButtonWizardBrowse=浏览(&R)…
english.WelcomeLabel1=Install [name]
english.WelcomeLabel2={#SetupIntroEn}
english.WizardSelectDir=Choose Install Location
english.SelectDirDesc=Choose the installation folder for [name].
english.SelectDirLabel3=Choose the installation folder for this app. To upgrade in place, select the existing folder.
english.ReadyLabel1=Review the location below, then click Install.
english.FinishedHeadingLabel=Installation complete

[CustomMessages]
chinese.HanLinIMEName=寒淋输入法
chinese.HanLinNotesName=寒淋笔记
chinese.HanLinToDoName=寒淋待办
english.HanLinIMEName=HanLin-IME
english.HanLinNotesName=HanLin-Notes
english.HanLinToDoName=HanLin-ToDo
chinese.HanLinLaunch=打开 %1
english.HanLinLaunch=Open %1
chinese.HanLinDirectoryConflict=所选文件夹中已有 %1。请为 %2 选择独立的文件夹。
english.HanLinDirectoryConflict=The selected folder contains %1. Choose a separate folder for %2.
chinese.HanLinOtherIme=其他输入法
english.HanLinOtherIme=another input method

[Code]
function HanLinDirectoryError(const Directory: String): String;
var
  Folder, Product: String;
begin
  Folder := AddBackslash(Directory);
  Product := '';
  if ('{#HanLinProduct}' <> 'Notes') and FileExists(Folder + 'HanLin-Notes.exe') then
    Product := CustomMessage('HanLinNotesName')
  else if ('{#HanLinProduct}' <> 'ToDo') and FileExists(Folder + 'HanLin-ToDo.exe') then
    Product := CustomMessage('HanLinToDoName')
  else if ('{#HanLinProduct}' <> 'IME') and
          (FileExists(Folder + 'HanLinHost.exe') or FileExists(Folder + 'HanLinTools.exe')) then
    Product := CustomMessage('HanLinIMEName')
  else if ('{#HanLinProduct}' = 'IME') and
          (FileExists(Folder + 'WeaselServer.exe') or FileExists(Folder + 'WeaselSetup.exe')) then
    Product := CustomMessage('HanLinOtherIme');

  Result := '';
  if Product <> '' then
    Result := FmtMessage(CustomMessage('HanLinDirectoryConflict'), [Product,
      CustomMessage('HanLin{#HanLinProduct}Name')]);
end;

<event('NextButtonClick')>
function HanLinCheckDirectoryPage(CurPageID: Integer): Boolean;
var
  MessageText: String;
begin
  Result := True;
  if (CurPageID <> wpSelectDir) or WizardSilent then
    Exit;
  MessageText := HanLinDirectoryError(WizardDirValue);
  if MessageText <> '' then
  begin
    MsgBox(MessageText, mbError, MB_OK);
    Result := False;
  end;
end;

<event('PrepareToInstall')>
function HanLinCheckDestination(var NeedsRestart: Boolean): String;
begin
  Result := HanLinDirectoryError(WizardDirValue);
  if Result <> '' then
    Log(Result);
end;

procedure InitializeWizard;
begin
  if HighContrastActive then
    Exit;
  { TColor uses BGR byte order. }
  WizardForm.WelcomeLabel1.Font.Color := $003C3C3C;
  WizardForm.WelcomeLabel2.Font.Color := $00606473;
  WizardForm.PageNameLabel.Font.Color := $003C3C3C;
  WizardForm.PageDescriptionLabel.Font.Color := $00606473;
  WizardForm.FinishedHeadingLabel.Font.Color := $003C3C3C;
  WizardForm.FinishedLabel.Font.Color := $00606473;
end;
