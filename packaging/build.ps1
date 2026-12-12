# Сборка stai.exe на Windows: powershell -ExecutionPolicy Bypass -File packaging\build.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\stai.spec
Write-Host "Готово: dist\stai.exe"
