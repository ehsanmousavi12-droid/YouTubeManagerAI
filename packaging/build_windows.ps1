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

$SmokeDataDir = Join-Path $env:TEMP "YouTubeManagerAI-PyInstaller-Smoke"
if (Test-Path $SmokeDataDir) {
    Remove-Item -Recurse -Force $SmokeDataDir
}
New-Item -ItemType Directory -Path $SmokeDataDir | Out-Null

$PreviousQtPlatform = $env:QT_QPA_PLATFORM
$PreviousDataDir = $env:YOUTUBE_MANAGER_AI_DATA_DIR
try {
    $env:QT_QPA_PLATFORM = "offscreen"
    $env:YOUTUBE_MANAGER_AI_DATA_DIR = $SmokeDataDir
    & $Executable --smoke-test
    if ($LASTEXITCODE -ne 0) {
        throw "Packaged application smoke test failed with exit code $LASTEXITCODE"
    }
}
finally {
    if ($null -eq $PreviousQtPlatform) {
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    } else {
        $env:QT_QPA_PLATFORM = $PreviousQtPlatform
    }

    if ($null -eq $PreviousDataDir) {
        Remove-Item Env:YOUTUBE_MANAGER_AI_DATA_DIR -ErrorAction SilentlyContinue
    } else {
        $env:YOUTUBE_MANAGER_AI_DATA_DIR = $PreviousDataDir
    }
}

Write-Host "Build and packaged startup smoke test successful: $Executable"
