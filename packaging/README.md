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

Existing development database data is not automatically migrated or overwritten. To migrate it, open Settings → Restore Database Backup and select the existing `app/database/youtube_manager.db` file from the development workspace. The application validates the SQLite database and creates a safety backup of the current database before replacing it. The selected source file is not modified. Keep a separate copy of the source database until the restored data has been checked. Queue records retain their original video file paths, so the videos must remain at those paths or be moved back to them before retrying or uploading.

## CI artifact

Every push to the active feature branch builds a Windows x64 artifact named `YouTubeManagerAI-Windows-x64`. GitHub Actions retains it for 14 days. This is a packaging verification artifact, not a signed installer.
