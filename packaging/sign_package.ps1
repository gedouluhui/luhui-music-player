param(
    [Parameter(Mandatory = $true)]
    [string]$CertificatePath,
    [Parameter(Mandatory = $true)]
    [string[]]$Files,
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$SignTool = Get-Command signtool.exe -ErrorAction Stop
$Password = $env:SALTPLAYER_CERT_PASSWORD

foreach ($File in $Files) {
    if (-not (Test-Path $File)) { throw "File not found: $File" }
    $Arguments = @("sign", "/fd", "SHA256", "/tr", $TimestampUrl, "/td", "SHA256",
                   "/f", $CertificatePath)
    if ($Password) { $Arguments += @("/p", $Password) }
    $Arguments += $File
    & $SignTool.Path @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Signing failed: $File" }
    & $SignTool.Path verify /pa /v $File
    if ($LASTEXITCODE -ne 0) { throw "Signature verification failed: $File" }
}
