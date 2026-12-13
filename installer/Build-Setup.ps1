#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Payload,
    [Parameter(Mandatory)] [string]$Output
)

$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathFullyQualified($Payload) -or -not [IO.Path]::IsPathFullyQualified($Output)) {
    throw 'Payload and Output must be absolute paths.'
}
$payloadPath = [IO.Path]::GetFullPath($Payload)
$outputPath = [IO.Path]::GetFullPath($Output)
if ([string]::Equals($payloadPath, $outputPath, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Payload and Output must be different files.'
}
$framework = Join-Path $env:windir 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'The x64 .NET Framework C# compiler is required.'
}
$destination = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($outputPath))
$staging = [IO.Directory]::CreateDirectory((Join-Path $destination.FullName ([Guid]::NewGuid().ToString('N'))))
Push-Location -LiteralPath $staging.FullName
try {
    Copy-Item -LiteralPath $payloadPath -Destination 'payload.zip'
    $digest = (Get-FileHash -LiteralPath 'payload.zip' -Algorithm SHA256).Hash
    Set-Content -LiteralPath 'PayloadDigest.cs' -Encoding ascii -Value @"
internal static class PayloadDigest { internal const string Sha256 = "$digest"; }
"@
    Set-Content -LiteralPath 'Setup.manifest' -Encoding ascii -Value @'
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false" />
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
'@
    $arguments = @(
        '/nologo', '/target:winexe', '/platform:x64', '/langversion:5', '/optimize+', '/codepage:65001', '/warnaserror+'
        '/win32manifest:Setup.manifest', "/reference:$framework\System.IO.Compression.dll", '/reference:System.Windows.Forms.dll'
    )
    $sources = @((Join-Path $PSScriptRoot 'Setup.cs'), 'PayloadDigest.cs')
    & $compiler @arguments /define:UNINSTALL_ONLY /out:Uninstall.exe @sources
    if ($LASTEXITCODE) { throw "The uninstaller compiler failed with exit code $LASTEXITCODE." }
    & $compiler @arguments /out:Setup.exe /resource:payload.zip,AmneziaLive.Payload.zip /resource:Uninstall.exe,AmneziaLive.Uninstall.exe @sources
    if ($LASTEXITCODE) { throw "The setup compiler failed with exit code $LASTEXITCODE." }
    [IO.File]::Move((Join-Path $staging.FullName 'Setup.exe'), $outputPath, $true)
    Write-Output $outputPath
} finally {
    Pop-Location
    foreach ($file in 'payload.zip', 'PayloadDigest.cs', 'Setup.manifest', 'Uninstall.exe', 'Setup.exe') {
        [IO.File]::Delete((Join-Path $staging.FullName $file))
    }
    [IO.Directory]::Delete($staging.FullName)
}
