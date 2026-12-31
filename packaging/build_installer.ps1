# LuHui音乐 一键构建专业安装包（便携包 → Inno Setup 安装器）
# 用法（PowerShell 执行）：
#   packaging\build_installer.ps1 -Version 1.7.0 -PythonDir <内嵌python目录> -OutputRoot <构建输出目录> [-SkipPortable] [-CertificatePath <PFX证书路径>]
param(
    [string]$Version = "",
    [Parameter(Mandatory = $true)][string]$PythonDir,
    [string]$OutputRoot = "",
    [string]$Iscc = "",
    [string]$Dotnet = "dotnet",
    [switch]$SkipPortable,
    [string]$CertificatePath = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

# 版本默认取 sp/__init__.py 中的 __version__
if (-not $Version) {
    $initTxt = Get-Content -Raw -LiteralPath (Join-Path $root "sp\__init__.py")
    if ($initTxt -match '__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] } else { throw "无法从 sp/__init__.py 解析版本号" }
}
if (-not $OutputRoot) {
    $OutputRoot = Join-Path $root "dist"
}
$stageDir = Join-Path $OutputRoot "LuHuiMusic-Portable-$Version"

if (-not $SkipPortable) {
    & (Join-Path $PSScriptRoot "build_portable.ps1") -Version $Version -PythonDir $PythonDir -OutputRoot $OutputRoot -Dotnet $Dotnet
}
$pyExe = Join-Path $PythonDir "python.exe"
& $pyExe (Join-Path $PSScriptRoot "verify_portable.py") $stageDir | Out-Null
if ($LASTEXITCODE -ne 0) { throw "便携包清单校验失败" }

# 定位 Inno Setup 6 编译器
if (-not $Iscc) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { $Iscc = $c; break } }
}
if (-not $Iscc -or -not (Test-Path -LiteralPath $Iscc)) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Iscc = $cmd.Source }
}
if (-not $Iscc -or -not (Test-Path -LiteralPath $Iscc)) {
    throw "未找到 Inno Setup 6 (ISCC.exe)。可从 https://jrsoftware.org/isdl.php 安装 Inno Setup 6 后重跑，或用 -Iscc 指定路径。"
}

$iss = Join-Path $PSScriptRoot "installer.iss"
& $Iscc "/DAppVersion=$Version" "/DSourceDir=$stageDir" "/DOutputDir=$OutputRoot" $iss
if ($LASTEXITCODE -ne 0) { throw "ISCC 编译失败（退出码 $LASTEXITCODE）" }

$installer = Join-Path $OutputRoot "LuHuiMusic-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $installer)) { throw "安装包未生成：$installer" }

if ($CertificatePath) {
    # 同时给安装包与主程序 exe 签名（sign_package.ps1 还会校验签名有效性）
    & (Join-Path $PSScriptRoot "sign_package.ps1") -CertificatePath $CertificatePath -Files @(
        (Join-Path $stageDir "LuHuiMusic.exe"), $installer
    )
}

$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash.ToLowerInvariant()
$result = [ordered]@{
    ok = $true
    version = $Version
    installer = $installer
    sha256 = $hash
    size_bytes = (Get-Item -LiteralPath $installer).Length
}
$result | ConvertTo-Json -Depth 4
