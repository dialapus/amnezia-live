#Requires -Version 7.0
param([string]$Python = "$PSScriptRoot\.build\venv\Scripts\python.exe")
$ErrorActionPreference = 'Stop'
$oldPlatform = $env:QT_QPA_PLATFORM
$env:QT_QPA_PLATFORM = 'offscreen'
Push-Location $PSScriptRoot
try {
    & $Python -B -m unittest discover -s tests -p 'test_*.py'
    if ($LASTEXITCODE) { throw 'Ошибка модульных тестов.' }
    foreach ($test in 'ui_smoke', 'site_ui_smoke', 'features_ui_smoke', 'qt_test') {
        & $Python -B "tests\$test.py"
        if ($LASTEXITCODE) { throw "Ошибка теста $test" }
    }
} finally {
    $env:QT_QPA_PLATFORM = $oldPlatform
    Pop-Location
}
