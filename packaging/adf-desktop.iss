; ADF Desktop 的 Windows 安裝程式（Inno Setup 6）。由 packaging\build_win.ps1 呼叫：
;   ISCC.exe /DAppVersion=0.1.0 /DSourceDir=<dist\win\ADF Desktop> /DOutputDir=<dist> packaging\adf-desktop.iss
; 只裝給目前使用者（不需要管理員權限、不改系統 PATH）。解除安裝不刪 ~\.adf-desktop\、鑰匙圈與
; %LOCALAPPDATA%\ADF Desktop\tools\。
; 介面語言：繁體中文。語系檔 packaging\languages\ChineseTraditional.isl 取自 Inno Setup 官方原始碼
;   （github.com/jrsoftware/issrc，Files/Languages/ChineseTraditional.isl，commit 6ef3219，適用 6.5.0 以上），加上 UTF-8 BOM。
; 本檔需以 UTF-8（含 BOM）儲存。

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\win\ADF Desktop"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={{A421EFC6-237C-42B6-B9FE-C83D455FDB95}
AppName=ADF Desktop
AppVersion={#AppVersion}
AppVerName=ADF Desktop {#AppVersion}
AppPublisher=ADF Desktop
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\ADF Desktop
DisableProgramGroupPage=yes
DisableDirPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=ADF-Desktop-Setup-{#AppVersion}
SetupIconFile=adf-desktop.ico
UninstallDisplayIcon={app}\adf-desktop.ico
UninstallDisplayName=ADF Desktop
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=no
CloseApplications=yes

[Languages]
Name: "zh_TW"; MessagesFile: "languages\ChineseTraditional.isl"

[Tasks]
Name: "desktopicon"; Description: "建立桌面捷徑"; Flags: unchecked

[InstallDelete]
; 更新時先移除舊版的內嵌 Python 與套件，避免留下已移除的檔案
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\ADF Desktop"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s -m adf_desktop"; WorkingDir: "{app}"; IconFilename: "{app}\adf-desktop.ico"; AppUserModelID: "local.adf-desktop"
Name: "{autodesktop}\ADF Desktop"; Filename: "{app}\python\pythonw.exe"; Parameters: "-s -m adf_desktop"; WorkingDir: "{app}"; IconFilename: "{app}\adf-desktop.ico"; AppUserModelID: "local.adf-desktop"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-s -m adf_desktop"; WorkingDir: "{app}"; Description: "啟動 ADF Desktop"; Flags: nowait postinstall skipifsilent

[Code]
// 解除安裝時只刪 {app} 內執行時產生的 __pycache__（萬用字元無法遞迴比對資料夾名稱，所以用程式碼），
// 其餘使用者資料與工具資料夾都不動。
procedure DeletePycache(const Dir: String);
var
  FindRec: TFindRec;
  Path: String;
begin
  if FindFirst(Dir + '\*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') and
           ((FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
           ((FindRec.Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0) then
        begin
          Path := Dir + '\' + FindRec.Name;
          if CompareText(FindRec.Name, '__pycache__') = 0 then
            DelTree(Path, True, True, True)
          else
            DeletePycache(Path);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    DeletePycache(ExpandConstant('{app}'));
end;
