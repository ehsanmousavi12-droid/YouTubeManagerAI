"""Optional anonymous Instagram acquisition adapter backed by yt-dlp.

No cookies, credentials, browser profile, or login flow are passed. Extractor
availability can change and this adapter reports failures without bypassing
platform access controls.
"""
from __future__ import annotations

from pathlib import Path

from app.core.media_intake import MediaIntakeService


class InstagramDownloader:
    """Download a public Instagram URL into a channel's incoming folder."""

    def __init__(self, *, socket_timeout: int = 20, retries: int = 2):
        self.socket_timeout = max(5, min(60, int(socket_timeout)))
        self.retries = max(0, min(5, int(retries)))

    def download(self, url: str, output_directory: str | Path) -> Path:
        normalized = MediaIntakeService.normalize_instagram_url(url)
        output_dir = Path(output_directory).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        try:
            import yt_dlp
        except ImportError as error:
            raise RuntimeError(
                "Instagram downloading requires yt-dlp. Install the app's "
                "declared dependencies and retry."
            ) from error

        options = {
            "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
            "format": "best[height<=1440][ext=mp4]/best[height<=1440]",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": self.socket_timeout,
            "retries": self.retries,
            "fragment_retries": self.retries,
            "ignoreerrors": False,
            "restrictfilenames": True,
            "overwrites": False,
            "cookiefile": None,
            "cookiesfrombrowser": None,
            "username": None,
            "password": None,
        }
        try:
            with yt_dlp.YoutubeDL(options) as downloader:
                info = downloader.extract_info(normalized, download=True)
                if not info:
                    raise RuntimeError("The extractor returned no media information.")
                candidates = []
                requested = info.get("requested_downloads") or []
                candidates.extend(
                    item.get("filepath") for item in requested if item.get("filepath")
                )
                if info.get("filepath"):
                    candidates.append(info["filepath"])
                candidates.append(downloader.prepare_filename(info))
        except Exception as error:
            raise RuntimeError(
                "Instagram acquisition failed. The post may be private, "
                "unavailable, or unsupported by the current extractor. "
                "No authentication or access-control bypass was attempted. "
                f"Details: {error}"
            ) from error

        for candidate in candidates:
            path = Path(candidate).expanduser().resolve()
            if path.is_file() and path.parent == output_dir:
                if path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm", ".m4v"}:
                    continue
                return path
        raise RuntimeError(
            "The downloader completed but no supported video file was found "
            "inside the selected channel's incoming folder."
        )
