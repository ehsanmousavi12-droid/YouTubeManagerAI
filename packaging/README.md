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

The packaged application stores writable data under:

```text
%LOCALAPPDATA%/YouTubeManagerAI/
```

The SQLite database is stored in the `database` subfolder and the OAuth token is stored as `oauth_token.json` in the data directory. The application does not bundle OAuth tokens, client secrets, local databases, or FFmpeg binaries.

## CI artifact

Every push to the active feature branch builds a Windows x64 artifact named `YouTubeManagerAI-Windows-x64`. It is retained by GitHub Actions for 14 days.

This build is a packaging verification artifact, not yet a signed installer. The first packaged run still requires a valid OAuth token in the application data directory. Existing development data is not automatically migrated or overwritten.
