#Requires -Version 7.0
param([string]$Python)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $py = $Python
    if (-not $py) {
        $py = Join-Path $PSScriptRoot '.build\venv\Scripts\python.exe'
        if (-not (Test-Path -LiteralPath $py)) {
            python -m venv .build\venv
            if ($LASTEXITCODE) { throw 'Не удалось создать окружение Python 3.12.' }
        }
        & $py -m pip install --only-binary=:all: PySide6==6.11.1 psutil==7.2.2 pyinstaller==6.22.3
        if ($LASTEXITCODE) { throw 'Не удалось загрузить зависимости.' }
    }
    & $py -c "import sys, struct, PySide6, psutil, PyInstaller; assert sys.version_info[:2]==(3,12) and struct.calcsize('P')==8 and (PySide6.__version__,psutil.__version__,PyInstaller.__version__)==('6.11.1','7.2.2','6.22.3')"
    if ($LASTEXITCODE) { throw 'Нужно совместимое окружение Python 3.12 x64.' }
    & "$PSScriptRoot\Test.ps1" -Python $py
    $icon = (Resolve-Path -LiteralPath 'src\app.ico').Path
    & $py -m PyInstaller --noconfirm --log-level WARN --windowed --onedir --name AmneziaLive --distpath .build\release --workpath .build\work --specpath .build --icon $icon --add-data "$($icon):." --exclude-module tkinter --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick src\main.py
    if ($LASTEXITCODE) { throw 'Сборка не завершена.' }
    Write-Output (Resolve-Path -LiteralPath '.build\release\AmneziaLive\AmneziaLive.exe').Path
} finally {
    Pop-Location
}
