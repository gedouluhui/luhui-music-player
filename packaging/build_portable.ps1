param(
    [string]$Version = "1.2.4",
    [Parameter(Mandatory = $true)]
    [string]$PythonDir,
    [string]$OutputRoot = "dist",
    [string]$Dotnet = "dotnet",
    [switch]$NoZip
)

$ErrorActionPreference = "Stop"
$env:PIP_INDEX_URL = "https://pypi.org/simple"
$env:PYTHONUTF8 = "1"
$Root = Split-Path -Parent $PSScriptRoot
$Stage = Join-Path $OutputRoot "LuHuiMusic-Portable-$Version"
$Zip = Join-Path $OutputRoot "LuHuiMusic-Portable-$Version.zip"
$PythonExe = Join-Path $PythonDir "python.exe"

if (-not (Test-Path $PythonExe)) { throw "PythonDir must contain python.exe" }
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Path $Stage -Force | Out-Null

& $Dotnet publish (Join-Path $Root "native/SaltPlayer.Native/SaltPlayer.Native.csproj") `
    --configuration Release --runtime win-x64 --self-contained true `
    --output $Stage --verbosity minimal
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }

$Backend = Join-Path $Stage "backend"
New-Item -ItemType Directory -Path $Backend -Force | Out-Null
Copy-Item (Join-Path $Root "salt_player.py") $Backend
Copy-Item (Join-Path $Root "sp") $Backend -Recurse
Copy-Item (Join-Path $Root "web") $Backend -Recurse
Copy-Item (Join-Path $Root "requirements.lock") $Backend
New-Item -ItemType Directory -Path (Join-Path $Backend "python") -Force | Out-Null
Copy-Item (Join-Path $PythonDir "*") (Join-Path $Backend "python") -Recurse -Force
$SitePackages = Join-Path $Backend "python/Lib/site-packages"
if (Test-Path $SitePackages) { Remove-Item $SitePackages -Recurse -Force }
Copy-Item (Join-Path $Root "LICENSE") $Stage
Copy-Item (Join-Path $Root "THIRD_PARTY_NOTICES.md") $Stage
Copy-Item (Join-Path $Root "README.md") $Stage

$PackagedPython = Join-Path $Backend "python/python.exe"
$GetPip = Join-Path $OutputRoot "get-pip.py"
$GetPipHash = "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98"
$GetPipActual = if (Test-Path -LiteralPath $GetPip) {
    (Get-FileHash -LiteralPath $GetPip -Algorithm SHA256).Hash.ToLowerInvariant()
}
if ($GetPipActual -ne $GetPipHash) {
    python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" `
        "https://bootstrap.pypa.io/get-pip.py" $GetPip
    if ($LASTEXITCODE -ne 0) { throw "get-pip download failed" }
    $GetPipActual = (Get-FileHash -LiteralPath $GetPip -Algorithm SHA256).Hash.ToLowerInvariant()
}
if ($GetPipActual -ne $GetPipHash) { throw "get-pip hash mismatch" }
& $PackagedPython $GetPip --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw "pip bootstrap failed" }
$Pth = Get-ChildItem (Join-Path $Backend "python") -Filter "python*._pth" | Select-Object -First 1
if ($Pth) {
    (Get-Content $Pth.FullName -Raw).Replace("#import site", "import site") | Set-Content $Pth.FullName -Encoding Ascii
}
& $PackagedPython -m pip install --require-hashes -r (Join-Path $Backend "requirements.lock") `
    --target (Join-Path $Backend "python/Lib/site-packages")
if ($LASTEXITCODE -ne 0) { throw "locked Python dependency install failed" }

python (Join-Path $Root "packaging/verify_portable.py") $Stage --create-manifest
if ($LASTEXITCODE -ne 0) { throw "manifest creation failed" }
python (Join-Path $Root "packaging/verify_portable.py") $Stage
if ($LASTEXITCODE -ne 0) { throw "portable folder verification failed" }
if (-not $NoZip) {
    if (Test-Path $Zip) { Remove-Item $Zip -Force }
    python (Join-Path $Root "packaging/verify_portable.py") $Stage --zip $Zip
    if ($LASTEXITCODE -ne 0) { throw "deterministic ZIP creation failed" }
    python (Join-Path $Root "packaging/verify_portable.py") $Zip
    if ($LASTEXITCODE -ne 0) { throw "final ZIP verification failed" }
    $ReleasePrivateKey = $env:SALTPLAYER_RELEASE_PRIVATE_KEY
    if ($ReleasePrivateKey) {
        if (-not $env:SALTPLAYER_RELEASE_PUBLISHER) { throw "SALTPLAYER_RELEASE_PUBLISHER is required with the release key" }
        python (Join-Path $Root "packaging/sign_release_manifest.py") $Zip `
            --version $Version --publisher $env:SALTPLAYER_RELEASE_PUBLISHER `
            --private-key $ReleasePrivateKey --output "$Zip.release.json"
        if ($LASTEXITCODE -ne 0) { throw "detached release signing failed" }
    }
    Write-Host "Portable package: $Zip"
} else {
    Write-Host "Portable folder: $Stage"
}
