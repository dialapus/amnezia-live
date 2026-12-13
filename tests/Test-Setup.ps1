#Requires -Version 7.0
param([string]$Setup = "$PSScriptRoot\..\.build\AmneziaLive-Setup-1.4.1-x64.exe")
$ErrorActionPreference = 'Stop'
$framework = Join-Path $env:windir 'Microsoft.NET\Framework64\v4.0.30319'
$test = Join-Path $PSScriptRoot 'SetupOffline.cs'
$folder = Join-Path $PSScriptRoot "..\.build\test-setup-$([guid]::NewGuid().ToString('N'))"
$dir = [IO.Directory]::CreateDirectory($folder).FullName
$exe = Join-Path $dir 'SetupOffline.exe'
& "$framework\csc.exe" /nologo /platform:x64 /langversion:5 /warnaserror+ "/reference:$framework\System.IO.Compression.dll" "/out:$exe" $test
if ($LASTEXITCODE) { throw 'Setup test compilation failed.' }
& $exe (Resolve-Path -LiteralPath $Setup).Path $dir
if ($LASTEXITCODE) { throw 'Setup validation failed.' }
[IO.File]::Delete($exe)
[IO.Directory]::Delete($dir)
