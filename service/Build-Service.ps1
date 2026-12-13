#Requires -Version 7.0
param([switch]$RequireLink)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$target = Join-Path $root '.build\native'
[IO.Directory]::CreateDirectory($target) | Out-Null
$msvc = Get-ChildItem "$env:ProgramFiles\Microsoft Visual Studio\*\*\VC\Tools\MSVC\*" -Directory |
    Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'bin\Hostx64\x64\cl.exe') } |
    Sort-Object Name -Descending | Select-Object -First 1 -ExpandProperty FullName
$kits = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows Kits\Installed Roots').KitsRoot10
$sdk = Get-ChildItem (Join-Path $kits 'Include') -Directory |
    Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'um\fwpmu.h') } |
    Sort-Object Name -Descending | Select-Object -First 1 -ExpandProperty Name
if (-not $msvc -or -not $sdk) { throw 'Install Visual C++ x64 and Windows SDK.' }
$compiler = Join-Path $msvc 'bin\Hostx64\x64\cl.exe'
$flags = @('/nologo','/W4','/WX','/std:c++17','/permissive-','/EHsc','/O2','/MT','/utf-8','/DUNICODE','/D_UNICODE','/guard:cf',
           "/I$msvc\include","/I$kits\Include\$sdk\um","/I$kits\Include\$sdk\shared","/I$kits\Include\$sdk\ucrt")
$link = @('/link','/DYNAMICBASE','/NXCOMPAT','/HIGHENTROPYVA','/guard:cf','/INCREMENTAL:NO',
          "/LIBPATH:$msvc\lib\x64","/LIBPATH:$kits\Lib\$sdk\um\x64","/LIBPATH:$kits\Lib\$sdk\ucrt\x64",
          'advapi32.lib','iphlpapi.lib','fwpuclnt.lib','ws2_32.lib','bcrypt.lib')
Push-Location $target
try {
    foreach ($suite in 'engine','routes','registry') {
        $test = Join-Path $root "tests\$($suite)_test.cpp"
        $files = @($test)
        if ($suite -ne 'registry') { $files += Join-Path $PSScriptRoot "$suite.cpp" }
        $exe = "$target\$($suite)_test.exe"
        & $compiler @flags @files "/Fe:$exe" @link
        if ($LASTEXITCODE) { throw "Compilation failed for $suite" }
        $options = @()
        if ($RequireLink -and $suite -eq 'routes') { $options = @('--require-link') }
        & $exe @options
        if ($LASTEXITCODE) { throw "Tests failed for $suite" }
    }
    $sources = 'host','engine','routes','registry' | ForEach-Object { Join-Path $PSScriptRoot "$_.cpp" }
    & $compiler @flags @sources '/Fe:AmneziaLiveRoutes.exe' @link
    if ($LASTEXITCODE) { throw 'Service compilation failed.' }
    Write-Output (Join-Path $target 'AmneziaLiveRoutes.exe')
} finally {
    Pop-Location
}
