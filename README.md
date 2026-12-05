# YouTube Manager AI

Windows desktop application for managing YouTube upload workflows, queue state, channel configuration, media validation, and local operational data.

## Current implementation

- PySide6 desktop interface with dashboard, upload, history, and settings views.
- SQLite-backed upload history and persistent queue with worker leases and resumable upload session recovery.
- Multi-channel OAuth profiles with separate per-channel token files, upload-time channel selection, and independent local workspace/category/storage settings for each channel.
- Central queue and upload-history lists linked by YouTube channel IDs, with category snapshots retained on each record.
- Media preflight: reject sources below 480p, accept 480p–1440p, and calculate aspect-ratio-preserving downscales for larger sources.
- Duplicate-upload checks against completed local upload history.
- Channel profile registry, scheduling helpers, and a persistent scheduled-publication repository.
- Optional subtitle sidecar validation and MP4 soft-subtitle command generation.
- Monetization Guardian review dialog with persistent risk assessments. Low/medium risk can be cleared after review; high/unknown risk requires explicit manual approval. Queue claiming, direct upload, and scheduled dispatch enforce the review decision. Approval is bound to the reviewed source file's path/size/modification-time fingerprint and is invalidated if that source changes. Imported queue jobs always require fresh local review.
- Verified SQLite backup and restore-to-new-file tools, with explicit backup upload to S3-compatible Oracle, Cloudflare R2, Google Cloud Storage interoperability, and Backblaze B2 endpoints.
- JSON main-data export/import with secret-field redaction, transactional merge, and duplicate skipping.
- Fail-closed cloud-AI consent gate. No cloud AI provider is invoked by this gate.

## Requirements

- Windows 10 x64 or later.
- Python 3.13 for development.
- FFmpeg/FFprobe for media probing and processing features.
- A Google OAuth desktop client (`client_secret.json`) and authorized YouTube account for live YouTube operations. Packaged first launch migrates the existing local client file when available; otherwise place it in `%LOCALAPPDATA%/YouTubeManagerAI/client_secret.json`.
- Additional Google accounts must be allowed as OAuth test users while the Google Cloud consent screen is in Testing mode.

Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

Run the desktop application:

```powershell
python -m app.ui.main_window
```

Run unit tests:

```powershell
python -m unittest discover -s tests -v
```

## Windows packaging

Build a PyInstaller onedir application:

```powershell
./packaging/build_windows.ps1
```

The executable is written to `dist/YouTubeManagerAI/YouTubeManagerAI.exe`. Distribute the entire folder, not only the executable. GitHub Actions also builds a Windows artifact on pushes to the development branch; artifacts are temporary CI outputs and are not signed installers.

## Local application data

- Packaged builds use `%LOCALAPPDATA%/YouTubeManagerAI/`.
- Development builds preserve the existing `G:\YouTubeManagerAI\development` data location when that directory exists.
- Set `YOUTUBE_MANAGER_DATA_DIR` to override the data location.
- OAuth tokens, databases, backups, logs, and local exports must remain outside source control.

## Cloud object storage

The Settings page includes an S3-compatible adapter for Oracle Cloud, Cloudflare R2, Google Cloud Storage interoperability, and Backblaze B2. Enter the endpoint, region, bucket, and key prefix; access and secret keys are stored in the operating-system credential store. Use the connection test before uploading a verified SQLite backup.

Typical endpoint formats (replace placeholders with values from the provider console):

- Cloudflare R2: `https://<account-id>.r2.cloudflarestorage.com`
- Backblaze B2: `https://s3.<region>.backblazeb2.com`
- Google Cloud Storage: `https://storage.googleapis.com` with S3 interoperability HMAC keys
- Oracle Cloud: `https://<namespace>.compat.objectstorage.<region>.oraclecloud.com`

Use a private bucket. Full database backups contain local upload history, queue state, channel IDs, and resumable-session state. MEGA and Telegram are not enabled for persistent backup storage.

## Data exchange and GitHub

Local JSON import/export and private-repository GitHub import/export are implemented. In Settings, save a fine-grained GitHub token with repository Contents read/write permission, then use Export to GitHub or Import from GitHub. The application verifies that the target repository is private before every data transfer and stores the token in the operating-system credential store. The GitHub data file is compressed; exports above the Contents API size threshold are rejected. Never commit OAuth tokens, GitHub tokens, resumable session URLs, private video files, or live database exports to a public repository.

## Important limitations

- The Queue UI supports manual scheduling, randomized hour windows, and processing due scheduled jobs while the application is open. Background dispatch while the application is closed is not implemented.
- S3-compatible storage and credential handling are implemented for Oracle, Cloudflare R2, Google Cloud Storage interoperability, and Backblaze B2. Per-channel storage settings and connection tests are available; automatic media synchronization from each channel workspace to its cloud bucket is not implemented yet. Global database backup upload is a separate manual operation. MEGA remains planned; Telegram remains experimental temporary transfer only.
- Cloud AI consent enforcement is a foundation only; no cloud AI feature currently consumes it.
- Channel selection is available for individual uploads and queue records. Each channel's category and workspace path are configurable, but channel-specific media-library automation is still part of the development roadmap.
- Full end-to-end testing against the user's Windows machine, installed FFmpeg build, Google OAuth environment, and actual YouTube channels is still required before release.
- Monetization risk scoring is an offline heuristic, not a copyright determination or YouTube monetization decision. Manual approval only records the user's acceptance of high/unknown risk; it does not guarantee monetization or establish usage rights.

## Security

Do not share OAuth credentials or tokens in chat or commit them. Use a private repository for any future GitHub-based operational-data backup, and request explicit approval before enabling cloud services or uploading user data.

## Project status

This is an active development branch, not a finished release. See GitHub Actions for current automated test and Windows packaging results.
