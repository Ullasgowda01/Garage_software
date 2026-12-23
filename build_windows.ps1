# Reproducible Windows x64 Build Script for SWARNA GOWRI AUTO WORLD
# Run on Windows 10/11 x64 with Python 3.10+ and NSIS 3.x installed.
$ErrorActionPreference = "Stop"

Write-Host "=== 1. Setting up clean build venv ==="
python -m venv .venv_build
.\.venv_build\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-desktop.txt

Write-Host "=== 2. Running automated test suite ==="
python -m unittest discover -s tests -v

Write-Host "=== 3. Cleaning previous build artifacts ==="
if (Test-Path build) { Remove-Item -Recurse -Force build }
if (Test-Path dist) { Remove-Item -Recurse -Force dist }
if (Test-Path release\windows) { Remove-Item -Recurse -Force release\windows }
New-Item -ItemType Directory -Force -Path release\windows | Out-Null

Write-Host "=== 4. Building SwarnaGowriAutoWorld (one-folder) ==="
pyinstaller --noconfirm packaging\SwarnaGowriAutoWorld.spec

Write-Host "=== 5. Building SwarnaGowriBackupMigration.exe ==="
pyinstaller --noconfirm packaging\SwarnaGowriBackupMigration.spec
Copy-Item dist\SwarnaGowriBackupMigration.exe release\windows\SwarnaGowriBackupMigration.exe

Write-Host "=== 6. Building NSIS Installer (SwarnaGowriAutoWorld_Setup.exe) ==="
makensis installer\SwarnaGowriAutoWorld.nsi

Write-Host "=== 7. Generating PDF documentation & SHA256SUMS.txt ==="
python docs\build_release_pdfs.py
Get-ChildItem -File release\windows\* -Exclude SHA256SUMS.txt | ForEach-Object {
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    "$hash  $($_.Name)"
} | Set-Content -Encoding UTF8 release\windows\SHA256SUMS.txt

Write-Host "=== BUILD COMPLETE ==="
Get-ChildItem release\windows
