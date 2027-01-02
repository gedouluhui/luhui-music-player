; LuHui音乐（LuHuiMusic）Inno Setup 6 安装脚本
; 构建前先由 packaging/build_portable.ps1 产出便携目录，再用 ISCC.exe 编译本脚本：
;   ISCC.exe /DAppVersion=1.7.0 /DSourceDir="C:/path/to/LuHuiMusic-Portable-1.7.0" packaging\installer.iss
; 特性：
;   · 按用户安装到 %LOCALAPPDATA%\Programs\LuHuiMusic（无需管理员权限）；
;   · 注册 Windows 10/11 官方「默认应用」Capabilities + RegisteredApplications（不写 UserChoice，不触系统保护）；
;   · 支持资源管理器双击 /「打开方式」传 "%1" 启动（配合单实例命名管道转发给已运行实例）；
;   · 卸载只清理程序目录，保留 %LOCALAPPDATA%\SaltPlayerPro 里的曲库、歌单、设置与封面缓存。

#define RepoRoot SourcePath + ".."
#define AppIdGuid "{{8F4E2B91-3C6D-4F0A-9D21-7A5B3C9E1D44}"
#define AppName "LuHui音乐"
#define AppExeName "LuHuiMusic.exe"
#ifndef AppVersion
  #define AppVersion "1.7.1"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\LuHuiMusic-Portable-" + AppVersion
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
AppId={#AppIdGuid}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=LuHuiMusic
AppPublisherURL=https://github.com/gedouluhui/luhui-music-player
DefaultDirName={localappdata}\Programs\LuHuiMusic
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutputDir}
OutputBaseFilename=LuHuiMusic-Setup-{#AppVersion}
SetupIconFile={#RepoRoot}\app.ico
UninstallDisplayIcon={app}\{#AppExeName}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Languages]
#if FileExists(RepoRoot + "\packaging\lang\ChineseSimplified.isl")
Name: "chinesesimplified"; MessagesFile: "{#RepoRoot}\packaging\lang\ChineseSimplified.isl"
#else
Name: "english"; MessagesFile: "compiler:Default.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务："

[Files]
; 便携暂存目录里已由 build_portable.ps1 放入 LICENSE / THIRD_PARTY_NOTICES.md / SOURCE.txt / licenses/，
; 这里只列一次整树，避免同一目标文件从两个不同源路径重复声明导致 ISCC 报“重复目标”错误。
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动 {#AppName}"; Flags: nowait postinstall skipifsilent

; ---------------------------------------------------------------- 文件关联与「默认应用」注册
[Registry]
; App Paths：让 Win+R 或第三方启动器能找到 LuHuiMusic.exe
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\{#AppExeName}"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExeName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\{#AppExeName}"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Flags: uninsdeletekey

; Capabilities：Windows 10/11 设置 → 默认应用 能识别本应用并让用户勾选默认
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExeName},0"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#AppName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "支持无损分轨、无缝接龙与 WASAPI 独占的原生音乐播放器"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "{#AppName}"; ValueData: "Software\Classes\Applications\{#AppExeName}\Capabilities"; Flags: uninsdeletevalue

; ProgID：LuHuiMusic.Audio（音频文件）与 LuHuiMusic.Playlist（CUE / M3U）
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Audio"; ValueType: string; ValueName: ""; ValueData: "LuHuiMusic 音频"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Audio"; ValueType: string; ValueName: "FriendlyTypeName"; ValueData: "LuHuiMusic 音频文件"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Audio\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExeName},0"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Audio\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Audio\shell\play\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""; Flags: uninsdeletekey

Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Playlist"; ValueType: string; ValueName: ""; ValueData: "LuHuiMusic 歌单/分轨"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Playlist\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExeName},0"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\LuHuiMusic.Playlist\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExeName}"" ""%1"""; Flags: uninsdeletekey

; 各扩展名在 OpenWithProgids 登记「打开方式」，Capabilities\FileAssociations 供默认应用面板展示
Root: HKCU; Subkey: "Software\Classes\.flac\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".flac"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.mp3\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".mp3"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.wav\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".wav"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.m4a\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".m4a"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.aac\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".aac"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.ogg\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ogg"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.opus\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".opus"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.ape\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ape"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.alac\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".alac"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.wv\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".wv"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.aiff\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".aiff"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.aif\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".aif"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.dsf\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".dsf"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.dff\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Audio"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".dff"; ValueData: "LuHuiMusic.Audio"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.cue\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Playlist"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cue"; ValueData: "LuHuiMusic.Playlist"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.m3u\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Playlist"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".m3u"; ValueData: "LuHuiMusic.Playlist"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\.m3u8\OpenWithProgids"; ValueType: string; ValueName: "LuHuiMusic.Playlist"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExeName}\Capabilities\FileAssociations"; ValueType: string; ValueName: ".m3u8"; ValueData: "LuHuiMusic.Playlist"; Flags: uninsdeletevalue
