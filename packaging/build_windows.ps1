$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

python -m pip install --upgrade pip
python -m pip install -r requirements-build.txt

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name YouTubeManagerAI `
    --collect-all googleapiclient `
    --collect-all google_auth_oauthlib `
    run_app.py

$Executable = Join-Path $ProjectRoot "dist\YouTubeManagerAI\YouTubeManagerAI.exe"
if (-not (Test-Path $Executable)) {
    throw "PyInstaller completed without producing the expected executable: $Executable"
}

Write-Host "Build successful: $Executable"
