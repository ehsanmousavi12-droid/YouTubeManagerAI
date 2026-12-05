# Windows desktop build

The Windows build is produced as an onedir PyInstaller application.

## Build locally

From the repository root in PowerShell:

```powershell
./packaging/build_windows.ps1
```

The executable and its supporting files are written to:

```text
dist/YouTubeManagerAI/YouTubeManagerAI.exe
```

Copy the entire `dist/YouTubeManagerAI` folder when distributing the application. Do not copy only the executable.

## Application data

The packaged application stores writable data under `%LOCALAPPDATA%/YouTubeManagerAI/`. The SQLite database is stored in the `database` subfolder and the OAuth token is stored as `oauth_token.json` in the data directory. OAuth client secrets, tokens, local databases, and FFmpeg binaries are not bundled.

## First launch

Open Settings and choose **Test YouTube Connection**. If no token exists yet, select the Google OAuth desktop client JSON file when prompted. Google authorization then runs in the browser, and the token is saved in the application data directory. Use **Reauthorize Google Account** if the saved authorization is revoked or needs replacement.

Existing development database data is not automatically migrated or overwritten. Create a verified database backup before moving data between installations.

## CI artifact

Every push to the active feature branch builds a Windows x64 artifact named `YouTubeManagerAI-Windows-x64`. GitHub Actions retains it for 14 days. This is a packaging verification artifact, not a signed installer.
