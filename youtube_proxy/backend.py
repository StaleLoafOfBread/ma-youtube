"""Async YouTube resolution, search, and optional disk cache backend."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import yt_dlp

from .constants import (
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_MAX_BYTES,
    DEFAULT_CACHE_TTL,
    DEFAULT_ENABLE_FILE_CACHE,
    SEARCH_CACHE_TTL,
    VIDEO_ID_RE,
)
from .helpers import (
    build_media_dict,
    build_ydl_options,
    compute_cache_ttl,
    content_type_for_extension,
)


class LiveStreamError(RuntimeError):
    """Raised when attempting to persist a live or upcoming stream to disk."""


@dataclass(slots=True)
class ProxySettings:
    """Runtime settings for the YouTube proxy backend."""

    cookies_file: str = ""
    pot_server_url: str = ""
    cache_ttl: int = DEFAULT_CACHE_TTL
    enable_file_cache: bool = DEFAULT_ENABLE_FILE_CACHE
    cache_dir: str = DEFAULT_CACHE_DIR
    cache_max_bytes: int = DEFAULT_CACHE_MAX_BYTES


class YouTubeProxyBackend:
    """Non-blocking wrapper around yt-dlp resolution and optional file caching."""

    def __init__(self, settings: ProxySettings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger
        self._stream_cache: dict[str, tuple[float, dict[str, object]]] = {}
        self._search_cache: dict[str, tuple[float, list[dict[str, object]]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _ydl_options(self) -> dict[str, object]:
        cookies = self.settings.cookies_file
        effective_cookies = cookies if cookies and os.path.isfile(cookies) else ""
        return build_ydl_options(
            cookies_file=effective_cookies,
            pot_server_url=self.settings.pot_server_url.strip(),
        )

    def _lock_for(self, video_id: str) -> asyncio.Lock:
        return self._locks.setdefault(video_id, asyncio.Lock())

    def _cache_media(self, video_id: str, info: dict[str, object]) -> dict[str, object]:
        media = build_media_dict(video_id, info)
        ttl = compute_cache_ttl(str(media["url"]), self.settings.cache_ttl)
        self._stream_cache[video_id] = (time.time() + ttl, media)
        return media

    async def resolve(self, video_id: str, force: bool = False) -> dict[str, object]:
        """Return resolved audio stream details for a video ID, cached until expiry."""
        if not VIDEO_ID_RE.fullmatch(video_id):
            raise ValueError(f"Invalid video ID: {video_id!r}")

        now = time.time()
        if not force:
            cached = self._stream_cache.get(video_id)
            if cached and cached[0] > now:
                return cached[1]

        async with self._lock_for(video_id):
            now = time.time()
            if not force:
                cached = self._stream_cache.get(video_id)
                if cached and cached[0] > now:
                    return cached[1]

            info = await asyncio.to_thread(self._extract_video, video_id)
            if not info or not info.get("url"):
                raise RuntimeError("yt-dlp returned no audio URL")

            media = self._cache_media(video_id, info)
            self.logger.debug("Resolved %s: %s", video_id, media["title"])
            return media

    def _extract_video(self, video_id: str) -> dict[str, object]:
        url = f"https://www.youtube.com/watch?v={video_id}"
        with yt_dlp.YoutubeDL(self._ydl_options()) as ydl:
            return ydl.extract_info(url, download=False) or {}

    async def search(self, query: str, limit: int = 1) -> list[dict[str, object]]:
        """Search YouTube and return normalized media metadata records."""
        cleaned = query.strip()
        if not cleaned:
            return []
        cache_key = f"{limit}:{cleaned}"
        now = time.time()
        cached = self._search_cache.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]

        entries = await asyncio.to_thread(self._extract_search, cleaned, max(1, limit))
        results: list[dict[str, object]] = []
        for entry in entries:
            video_id = str(entry.get("id") or "")
            if not VIDEO_ID_RE.fullmatch(video_id):
                continue
            if entry.get("url"):
                results.append(self._cache_media(video_id, entry))
            else:
                results.append(
                    {
                        "id": video_id,
                        "url": "",
                        "headers": {},
                        "content_type": "audio/mp4",
                        "title": str(entry.get("title") or video_id),
                        "artist": str(
                            entry.get("artist")
                            or entry.get("uploader")
                            or entry.get("channel")
                            or ""
                        ),
                        "thumbnail": str(
                            entry.get("thumbnail")
                            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
                        ),
                        "duration": int(entry.get("duration") or 0),
                        "is_live": bool(entry.get("is_live")),
                    }
                )

        if results:
            self._search_cache[cache_key] = (time.time() + SEARCH_CACHE_TTL, results)
        return results

    def _extract_search(self, query: str, limit: int) -> list[dict[str, object]]:
        with yt_dlp.YoutubeDL(self._ydl_options()) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False) or {}
        entries = info.get("entries") or []
        return [entry for entry in entries if isinstance(entry, dict)]

    async def search_video_id(self, query: str) -> str:
        """Return the first matching YouTube video ID for a search query."""
        results = await self.search(query, limit=1)
        if not results:
            raise RuntimeError("YouTube search returned no result")
        return str(results[0]["id"])

    def _entry_dir(self, video_id: str) -> Path:
        if not VIDEO_ID_RE.fullmatch(video_id):
            raise ValueError(f"Invalid video ID: {video_id!r}")
        return Path(self.settings.cache_dir) / video_id

    def _cached_file_sync(self, video_id: str) -> tuple[Path, dict[str, object]] | None:
        entry = self._entry_dir(video_id)
        meta_path = entry / "metadata.json"
        if not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        name = str(meta.get("file") or "")
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return None
        path = entry / name
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path, meta
        except OSError:
            return None
        return None

    def _cleanup_cache_sync(self) -> None:
        cache_root = Path(self.settings.cache_dir)
        if not cache_root.is_dir():
            return
        try:
            entries = [p for p in cache_root.iterdir() if p.is_dir()]
            sizes = {
                p: sum(f.stat().st_size for f in p.glob("audio.*") if f.is_file())
                for p in entries
            }
            total = sum(sizes.values())
            max_bytes = self.settings.cache_max_bytes
            if total <= max_bytes:
                return
            for entry in sorted(entries, key=lambda p: p.stat().st_mtime):
                if total <= max_bytes:
                    break
                shutil.rmtree(entry, ignore_errors=True)
                total -= sizes.get(entry, 0)
        except OSError:
            pass

    async def download_audio(self, video_id: str) -> tuple[Path, dict[str, object]]:
        """Download full audio once to disk and return (path, metadata)."""
        if not self.settings.enable_file_cache:
            raise RuntimeError("Local file caching is disabled in provider settings")

        cached = await asyncio.to_thread(self._cached_file_sync, video_id)
        if cached:
            return cached

        async with self._lock_for(video_id):
            cached = await asyncio.to_thread(self._cached_file_sync, video_id)
            if cached:
                return cached
            return await asyncio.to_thread(self._download_audio_sync, video_id)

    def _download_audio_sync(self, video_id: str) -> tuple[Path, dict[str, object]]:
        entry = self._entry_dir(video_id)
        entry.mkdir(parents=True, exist_ok=True)
        for old in entry.glob("audio.*"):
            if old.is_file():
                old.unlink()

        url = f"https://www.youtube.com/watch?v={video_id}"
        options = self._ydl_options()
        options.update(
            {
                "skip_download": False,
                "outtmpl": str(entry / "audio.%(ext)s"),
                "noprogress": True,
                "postprocessors": [{"key": "FFmpegMetadata", "add_metadata": True}],
            }
        )
        with yt_dlp.YoutubeDL(options) as ydl:
            check = ydl.extract_info(url, download=False) or {}
            live_status = str(check.get("live_status") or "")
            if check.get("is_live") or live_status in ("is_live", "is_upcoming"):
                raise LiveStreamError(f"{video_id} is {live_status or 'live'}")
            try:
                info = ydl.extract_info(url, download=True) or {}
            except Exception as exc:
                if "ffmpeg" not in str(exc).lower():
                    raise
                options.pop("postprocessors", None)
                for old in entry.glob("audio.*"):
                    if old.is_file():
                        old.unlink()
                info = ydl.extract_info(url, download=True) or {}

        files = [
            p
            for p in entry.glob("audio.*")
            if p.is_file() and p.suffix not in (".part", ".ytdl")
        ]
        if not files:
            raise RuntimeError("yt-dlp produced no audio file")
        path = max(files, key=lambda p: p.stat().st_size)
        meta: dict[str, object] = {
            "file": path.name,
            "title": str(info.get("title") or video_id),
            "artist": str(info.get("artist") or info.get("uploader") or ""),
            "duration": int(info.get("duration") or 0),
            "content_type": content_type_for_extension(path.suffix),
        }
        (entry / "metadata.json").write_text(
            json.dumps(meta, indent=2), encoding="utf-8"
        )
        self._cleanup_cache_sync()
        self.logger.info("Downloaded %s: %s", video_id, meta["title"])
        return path, meta

    def clear_locks(self) -> None:
        """Clear in-memory caches and locks on provider unload."""
        self._stream_cache.clear()
        self._search_cache.clear()
        self._locks.clear()
