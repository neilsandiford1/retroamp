# Builds RetroAmp.exe (single file, no console) with PyInstaller.
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

# icon from the first skin in .\skins (optional)
if (Test-Path icon.ico) { Remove-Item icon.ico }
.\.venv\Scripts\python.exe make_icon.py

# stop a running copy so the exe can be replaced
Get-Process RetroAmp -ErrorAction SilentlyContinue | Stop-Process -Force

$pyiArgs = @("--noconfirm", "--onefile", "--noconsole", "--name", "RetroAmp",
             "--add-data", "skins;skins",
             "--collect-submodules", "winrt", "--collect-submodules", "pycaw",
             "--collect-submodules", "comtypes")
if (Test-Path icon.ico) { $pyiArgs += @("--icon", "icon.ico") }
.\.venv\Scripts\pyinstaller.exe @pyiArgs retroamp.py

Copy-Item dist\RetroAmp.exe .\RetroAmp.exe -Force
Write-Host "Built RetroAmp.exe"
