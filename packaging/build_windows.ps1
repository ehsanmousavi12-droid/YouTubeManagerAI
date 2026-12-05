$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
}

Write-Host "Checking Python dependencies..."
& $Python -m pip install --upgrade pip
& $Python -m pip install -r (Join-Path $RepoRoot "requirements.txt")

Write-Host "Running unit tests..."
& $Python -m unittest discover -s tests -v

Write-Host "Building YouTube Manager AI (onedir)..."
& $Python -m PyInstaller --noconfirm --clean --windowed --onedir --name YouTubeManagerAI --collect-all googleapiclient --collect-all google_auth_oauthlib --collect-all google.auth --collect-all keyring --collect-all boto3 --collect-all botocore --collect-all s3transfer --collect-all yt_dlp --collect-all PySide6 (Join-Path $RepoRoot "app\ui\main_window.py")

$Executable = Join-Path $RepoRoot "dist\YouTubeManagerAI\YouTubeManagerAI.exe"
if (-not (Test-Path $Executable)) {
    throw "Build did not produce the expected executable: $Executable"
}

Write-Host "Build successful: $Executable"
