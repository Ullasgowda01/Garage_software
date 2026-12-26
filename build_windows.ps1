# Reproducible Windows x64 Build Script for SWARNA GOWRI AUTO WORLD
# Run on Windows 10/11 x64 with Python 3.10+ and NSIS 3.x installed.
$ErrorActionPreference = "Stop"

function Resolve-MakensisPath {
    $cmd = Get-Command makensis.exe -ErrorAction SilentlyContinue
    if (-not $cmd) {
        $cmd = Get-Command makensis -ErrorAction SilentlyContinue
    }
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }

    $candidates = @()
    if (${env:ProgramFiles(x86)}) {
        $candidates += (Join-Path ${env:ProgramFiles(x86)} "NSIS\makensis.exe")
    }
    if ($env:ProgramFiles) {
        $candidates += (Join-Path $env:ProgramFiles "NSIS\makensis.exe")
    }
    if ($env:ChocolateyInstall) {
        $candidates += (Join-Path $env:ChocolateyInstall "bin\makensis.exe")
    }
    $candidates += "C:\Program Files (x86)\NSIS\makensis.exe"
    $candidates += "C:\Program Files\NSIS\makensis.exe"

    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) {
            return $candidate
        }
    }

    throw "NSIS compiler (makensis.exe) was not found in PATH or standard locations: $($candidates -join ', ')"
}

Write-Host "=== 1. Detecting NSIS compiler ==="
$makensisExe = Resolve-MakensisPath
$makensisDir = Split-Path -Parent $makensisExe
if (-not ($env:PATH -split ';' | Where-Object { $_ -eq $makensisDir })) {
    $env:PATH = "$makensisDir;$env:PATH"
}
Write-Host "Detected NSIS compiler: $makensisExe"
$nsisVersion = & $makensisExe /VERSION
if ($LASTEXITCODE -ne 0) {
    throw "Failed to execute NSIS compiler at $makensisExe (exit code $LASTEXITCODE)"
}
Write-Host "NSIS version: $nsisVersion"

Write-Host "=== 2. Setting up clean build venv ==="
python -m venv .venv_build
.\.venv_build\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-desktop.txt

Write-Host "=== 3. Running automated test suite ==="
python -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) {
    throw "Automated tests failed with exit code $LASTEXITCODE"
}

Write-Host "=== 4. Cleaning previous build artifacts ==="
if (Test-Path build) { Remove-Item -Recurse -Force build }
if (Test-Path dist) { Remove-Item -Recurse -Force dist }
if (Test-Path release\windows) { Remove-Item -Recurse -Force release\windows }
New-Item -ItemType Directory -Force -Path release\windows | Out-Null

Write-Host "=== 5. Building SwarnaGowriAutoWorld (one-folder) ==="
pyinstaller --noconfirm packaging\SwarnaGowriAutoWorld.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build for SwarnaGowriAutoWorld failed with exit code $LASTEXITCODE"
}

Write-Host "=== 6. Building SwarnaGowriBackupMigration.exe ==="
pyinstaller --noconfirm packaging\SwarnaGowriBackupMigration.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build for SwarnaGowriBackupMigration failed with exit code $LASTEXITCODE"
}

Write-Host "=== 7. Verifying installer inputs ==="
$mainExe = "dist\SwarnaGowriAutoWorld\SwarnaGowriAutoWorld.exe"
$backupExe = "dist\SwarnaGowriBackupMigration.exe"
if (-not (Test-Path $mainExe)) { throw "Missing main executable: $mainExe" }
if (-not (Test-Path $backupExe)) { throw "Missing backup utility executable: $backupExe" }
if (-not ((Test-Path "dist\SwarnaGowriAutoWorld\_internal\templates") -or (Test-Path "dist\SwarnaGowriAutoWorld\templates"))) {
    throw "Missing bundled templates directory in dist\SwarnaGowriAutoWorld"
}
if (-not ((Test-Path "dist\SwarnaGowriAutoWorld\_internal\static") -or (Test-Path "dist\SwarnaGowriAutoWorld\static"))) {
    throw "Missing bundled static directory in dist\SwarnaGowriAutoWorld"
}
if (Test-Path "redist\MicrosoftEdgeWebview2Setup.exe") {
    Write-Host "WebView2 installer found: redist\MicrosoftEdgeWebview2Setup.exe"
} else {
    Write-Host "Note: redist\MicrosoftEdgeWebview2Setup.exe not present; installer will rely on existing WebView2 Runtime."
}
Copy-Item $backupExe release\windows\SwarnaGowriBackupMigration.exe

Write-Host "=== 8. Building NSIS Installer (SwarnaGowriAutoWorld_Setup.exe) ==="
& $makensisExe "installer\SwarnaGowriAutoWorld.nsi"
if ($LASTEXITCODE -ne 0) {
    throw "NSIS installer compilation failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path "release\windows\SwarnaGowriAutoWorld_Setup.exe")) {
    throw "NSIS succeeded but release\windows\SwarnaGowriAutoWorld_Setup.exe was not created."
}

Write-Host "=== 9. Generating PDF documentation & SHA256SUMS.txt ==="
python docs\build_release_pdfs.py
if ($LASTEXITCODE -ne 0) {
    throw "PDF documentation generation failed with exit code $LASTEXITCODE"
}
Get-ChildItem -File release\windows\* -Exclude SHA256SUMS.txt | ForEach-Object {
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    "$hash  $($_.Name)"
} | Set-Content -Encoding UTF8 release\windows\SHA256SUMS.txt

Write-Host "=== BUILD COMPLETE ==="
Get-ChildItem release\windows | Select-Object Name, Length
