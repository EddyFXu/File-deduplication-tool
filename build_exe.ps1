Param(
    [string]$PythonPath
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot

if (-not $PythonPath) {
    Write-Error "Please provide -PythonPath"
    exit 1
}

$Python = $PythonPath
Write-Host "Using Python: $Python"

# Install dependencies
Write-Host "Installing dependencies..."
& $Python -m pip install --upgrade pip
& $Python -m pip install pyinstaller pillow imageio

# Build assets
Write-Host "Building assets..."
& $Python "$Root\_build_assets.py"

# Build EXE
Write-Host "Building EXE..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --icon "$Root\assets\logo.ico" `
    --name "FileDedupTool" `
    --add-data "$Root\assets;assets" `
    "$Root\app.py"

# Post build rename
Write-Host "Running post-build tasks..."
& $Python "$Root\_post_build.py"

Write-Host "Done."
