#Requires -Version 7.0
param([string]$Python, [switch]$ReuseBuild)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    if (-not $ReuseBuild) {
        & .\Build.ps1 -Python $Python
        & .\service\Build-Service.ps1
    }
    $dir = Join-Path $PSScriptRoot '.build'
    $stage = Join-Path $dir ('package-' + [guid]::NewGuid().ToString('N'))
    Copy-Item -LiteralPath "$dir\release\AmneziaLive" -Destination $stage -Recurse
    Copy-Item "$dir\native\AmneziaLiveRoutes.exe",README.md,README.en.md,CHANGELOG.md,LICENSE.txt -Destination $stage
    Copy-Item -LiteralPath 'docs' -Destination $stage -Recurse
    New-Item -Path "$stage\src" -ItemType Directory | Out-Null
    Copy-Item -LiteralPath 'src\ipc_interface.rep' -Destination "$stage\src"
    $payload = "$stage.zip"
    [IO.Compression.ZipFile]::CreateFromDirectory($stage, $payload, [IO.Compression.CompressionLevel]::Optimal, $false)
    $installer = "$dir\AmneziaLive-Setup-1.4.0-x64.exe"
    & .\installer\Build-Setup.ps1 -Payload $payload -Output $installer
    & .\tests\Test-Setup.ps1 -Setup $installer
    $digest = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$installer.sha256" -Value "$digest  $([IO.Path]::GetFileName($installer))" -Encoding ascii
    Write-Output $stage
} finally {
    Pop-Location
}
