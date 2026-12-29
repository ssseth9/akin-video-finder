# Rebuild the distributable GUI exe after code changes.
# Usage:  .\build-exe.ps1
# Output: dist\akin-video-finder-gui.exe
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $repo
try {
    & "$repo\.venv\Scripts\python.exe" -m PyInstaller `
        "$repo\packaging\akin-video-finder-gui.spec" --clean --noconfirm
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }
    if (-not (Test-Path -LiteralPath "$repo\dist\akin-video-finder-gui.exe")) {
        throw "PyInstaller exited 0 but the GUI exe was not produced"
    }
    Write-Host "`nBuilt: $repo\dist\akin-video-finder-gui.exe"
} finally {
    Pop-Location
}
