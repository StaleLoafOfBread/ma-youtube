"""Pure helper functions for YouTube Audio Proxy."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlparse

from .constants import (
    MIN_CACHE_TTL,
    URL_EXPIRE_SAFETY_MARGIN,
    VIDEO_ID_RE,
    YOUTUBE_URL_ID_RE,
    YTDL_RETRIES,
    YTDL_SOCKET_TIMEOUT,
)


def extract_video_id(value: str) -> str | None:
    """Return an 11-character YouTube video ID from an ID or URL, or None."""
    cleaned = value.strip()
    if VIDEO_ID_RE.fullmatch(cleaned):
        return cleaned
    match = YOUTUBE_URL_ID_RE.search(cleaned)
    return match.group(1) if match else None


def build_ydl_options(
    cookies_file: str = "",
    pot_server_url: str = "",
) -> dict[str, object]:
    """Build baseline yt-dlp options for audio-only extraction."""
    options: dict[str, object] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "format": "bestaudio/best",
        "socket_timeout": YTDL_SOCKET_TIMEOUT,
        "retries": YTDL_RETRIES,
    }
    if cookies_file:
        options["cookiefile"] = cookies_file
    if pot_server_url:
        options["extractor_args"] = {
            "youtubepot-bgutilhttp": {"base_url": [pot_server_url]}
        }
    return options


def content_type_for_extension(extension: str) -> str:
    """Map an audio file extension to a MIME type."""
    ext = extension.lower().lstrip(".")
    if ext in ("m4a", "mp4"):
        return "audio/mp4"
    if ext == "mp3":
        return "audio/mpeg"
    return "audio/webm"


def build_media_dict(video_id: str, info: dict[str, object]) -> dict[str, object]:
    """Normalize a yt-dlp info dictionary into a compact media record."""
    extension = str(info.get("ext") or "").lower()
    raw_headers = info.get("http_headers")
    headers = dict(raw_headers) if isinstance(raw_headers, dict) else {}
    return {
        "id": video_id,
        "url": str(info["url"]),
        "headers": headers,
        "content_type": str(
            info.get("mimetype") or content_type_for_extension(extension)
        ),
        "title": str(info.get("title") or video_id),
        "artist": str(
            info.get("artist")
            or info.get("uploader")
            or info.get("channel")
            or ""
        ),
        "thumbnail": str(
            info.get("thumbnail")
            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        ),
        "duration": int(info.get("duration") or 0),
        "is_live": bool(info.get("is_live"))
        or str(info.get("live_status") or "") in ("is_live", "is_upcoming"),
    }


def compute_cache_ttl(url: str, configured_ttl: int, now: float | None = None) -> int:
    """Clamp cache TTL to the URL's `expire` query parameter minus a safety margin."""
    current = int(time.time() if now is None else now)
    expire = parse_qs(urlparse(url).query).get("expire", [""])[0]
    if expire.isdigit():
        return max(
            MIN_CACHE_TTL,
            min(configured_ttl, int(expire) - current - URL_EXPIRE_SAFETY_MARGIN),
        )
    return max(MIN_CACHE_TTL, configured_ttl)


def safe_header_value(value: str) -> str:
    """Sanitize a string for use in Latin-1 HTTP/ICY headers."""
    return (
        value.replace("\r", " ")
        .replace("\n", " ")
        .encode("latin-1", "ignore")
        .decode("latin-1")
        .strip()
    )


def parse_byte_range(header: str, size: int) -> tuple[int, int] | None:
    """Parse an HTTP `Range: bytes=...` header into an inclusive (start, end) tuple.

    Returns None when the range is malformed or unsatisfiable.
    """
    raw = header.strip()
    if not raw.startswith("bytes="):
        return None
    spec = raw[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    first, last = spec.split("-", 1)
    try:
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        else:
            length = int(last)
            if length <= 0:
                return None
            start = max(0, size - length)
            end = size - 1
    except ValueError:
        return None
    if start >= size or start > end:
        return None
    return start, min(end, size - 1)
