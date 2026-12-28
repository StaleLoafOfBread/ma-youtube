"""Dynamic aiohttp HTTP routes for Home Assistant and LAN playback."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

from .backend import LiveStreamError, YouTubeProxyBackend
from .constants import (
    FFMPEG_MP3_BITRATE,
    FFMPEG_TERMINATE_TIMEOUT,
    ROUTE_PREFIX,
    STREAM_CHUNK_SIZE,
    UPSTREAM_TIMEOUT,
    VIDEO_ID_RE,
)
from .helpers import parse_byte_range, safe_header_value

RouteHandler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class YouTubeProxyRoutes:
    """Mounts unauthenticated LAN proxy routes onto Music Assistant's webserver."""

    def __init__(
        self,
        backend: YouTubeProxyBackend,
        http_session: ClientSession,
        logger: logging.Logger,
    ) -> None:
        self.backend = backend
        self.http_session = http_session
        self.logger = logger
        self._unregister_callbacks: list[Callable[[], None]] = []

    def register(self, webserver: object) -> None:
        """Register all dynamic routes under ROUTE_PREFIX."""
        routes: list[tuple[str, str, RouteHandler]] = [
            ("GET", f"{ROUTE_PREFIX}/healthz", self.handle_healthz),
            ("GET", f"{ROUTE_PREFIX}/metadata/*", self.handle_metadata),
            ("GET", f"{ROUTE_PREFIX}/audio/*", self.handle_audio),
            ("GET", f"{ROUTE_PREFIX}/stream", self.handle_stream),
            ("GET", f"{ROUTE_PREFIX}/search", self.handle_stream),
            ("GET", f"{ROUTE_PREFIX}/file", self.handle_file),
            ("GET", f"{ROUTE_PREFIX}/file/*", self.handle_file),
        ]
        register_fn = webserver.register_dynamic_route  # type: ignore[attr-defined]
        for method, path, handler in routes:
            unreg = register_fn(path, handler, method=method)
            if callable(unreg):
                self._unregister_callbacks.append(unreg)
        self.logger.info("Registered %d dynamic routes under %s", len(routes), ROUTE_PREFIX)

    def unregister(self) -> None:
        """Remove all registered dynamic routes."""
        for unreg in self._unregister_callbacks:
            try:
                unreg()
            except Exception as exc:  # pragma: no cover - defensive cleanup
                self.logger.debug("Error unregistering route: %s", exc)
        self._unregister_callbacks.clear()

    async def handle_healthz(self, request: web.Request) -> web.Response:
        """Return 200 ok for health checks."""
        return web.Response(status=200, text="ok\n")

    async def handle_metadata(self, request: web.Request) -> web.Response:
        """Return normalized metadata JSON for a YouTube video ID."""
        video_id = request.path.removeprefix(f"{ROUTE_PREFIX}/metadata/").strip("/")
        if not VIDEO_ID_RE.fullmatch(video_id):
            return web.json_response({"error": "Invalid video ID"}, status=400)
        try:
            media = await self.backend.resolve(video_id)
        except Exception as exc:
            self.logger.warning("Metadata error for %s: %s", video_id, exc)
            return web.json_response({"error": str(exc)}, status=502)
        return web.json_response(
            {
                "id": video_id,
                "title": media["title"],
                "artist": media["artist"],
                "thumbnail": media["thumbnail"],
                "duration": media["duration"],
                "content_type": media["content_type"],
            }
        )

    async def handle_audio(self, request: web.Request) -> web.StreamResponse:
        """Proxy best audio stream bytes with Range support and 403/410 retry."""
        video_id = request.path.removeprefix(f"{ROUTE_PREFIX}/audio/").strip("/")
        if not VIDEO_ID_RE.fullmatch(video_id):
            return web.Response(status=400, text="Invalid video ID.\n")

        range_header = request.headers.get("Range")
        try:
            media = await self.backend.resolve(video_id)
            upstream = await self._open_upstream(media, range_header)
            if upstream.status in (403, 410):
                upstream.release()
                self.logger.info("Stale stream for %s, resolving again", video_id)
                media = await self.backend.resolve(video_id, force=True)
                upstream = await self._open_upstream(media, range_header)
        except Exception as exc:
            self.logger.warning("Audio error for %s: %s", video_id, exc)
            return web.Response(status=502, text=f"Could not play this video: {exc}\n")

        try:
            headers = {
                "Content-Type": upstream.headers.get("Content-Type")
                or str(media["content_type"]),
                "Accept-Ranges": "bytes",
            }
            if length := upstream.headers.get("Content-Length"):
                headers["Content-Length"] = length
            if content_range := upstream.headers.get("Content-Range"):
                headers["Content-Range"] = content_range

            response = web.StreamResponse(status=upstream.status, headers=headers)
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(STREAM_CHUNK_SIZE):
                await response.write(chunk)
            await response.write_eof()
            return response
        except (ConnectionResetError, asyncio.CancelledError):
            return web.Response(status=499)
        finally:
            upstream.release()

    async def _open_upstream(
        self, media: dict[str, object], range_header: str | None
    ):
        headers = dict(media["headers"])  # type: ignore[arg-type]
        if range_header:
            headers["Range"] = range_header
        timeout = ClientTimeout(total=None, sock_connect=UPSTREAM_TIMEOUT, sock_read=UPSTREAM_TIMEOUT)
        return await self.http_session.get(str(media["url"]), headers=headers, timeout=timeout)

    async def handle_stream(self, request: web.Request) -> web.StreamResponse:
        """Search YouTube and stream MP3 audio via ffmpeg with optional start offset."""
        query = request.query.get("q", "").strip()
        if not query:
            return web.Response(status=400, text="Use ?q=<title and channel>.\n")
        try:
            video_id = await self.backend.search_video_id(query)
            media = await self.backend.resolve(video_id)
            duration = float(media.get("duration") or 0)
            try:
                start = max(0.0, float(request.query.get("start", "0")))
            except ValueError:
                start = 0.0
            if duration > 1 and start >= duration - 1:
                start = max(0.0, duration - 1)
        except Exception as exc:
            self.logger.warning("Stream search error for %r: %s", query, exc)
            return web.Response(status=502, text=f"Could not play this search: {exc}\n")

        return await self._stream_ffmpeg(request, media, start)

    async def handle_file(self, request: web.Request) -> web.StreamResponse:
        """Serve a cached full audio file with HTTP 206 byte-range support."""
        prefix = f"{ROUTE_PREFIX}/file/"
        video_id = (
            request.path.removeprefix(prefix).strip("/")
            if request.path.startswith(prefix)
            else ""
        )
        if not video_id:
            query = request.query.get("q", "").strip()
            if not query:
                return web.Response(status=400, text="Use /file?q=<title and channel>.\n")
            try:
                video_id = await self.backend.search_video_id(query)
            except Exception as exc:
                return web.Response(status=502, text=f"Could not find this search: {exc}\n")

        if not VIDEO_ID_RE.fullmatch(video_id):
            return web.Response(status=400, text="Invalid video ID.\n")

        try:
            file_path, meta = await self.backend.download_audio(video_id)
        except LiveStreamError:
            try:
                media = await self.backend.resolve(video_id)
                return await self._stream_ffmpeg(request, media, 0.0)
            except Exception as exc:
                return web.Response(status=502, text=f"Could not play this live video: {exc}\n")
        except Exception as exc:
            return web.Response(status=502, text=f"Could not save this video: {exc}\n")

        return await self._serve_file(request, file_path, meta)

    async def _serve_file(
        self, request: web.Request, path: Path, meta: dict[str, object]
    ) -> web.StreamResponse:
        size = path.stat().st_size
        content_type = str(meta.get("content_type") or "application/octet-stream")
        start, end = 0, size - 1
        status = 200
        range_header = request.headers.get("Range", "")
        if range_header:
            parsed = parse_byte_range(range_header, size)
            if parsed is None:
                return web.Response(
                    status=416,
                    headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"},
                )
            start, end = parsed
            status = 206

        headers = {
            "Content-Type": content_type,
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"

        response = web.StreamResponse(status=status, headers=headers)
        await response.prepare(request)
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = handle.read(min(STREAM_CHUNK_SIZE, remaining))
                if not chunk:
                    break
                await response.write(chunk)
                remaining -= len(chunk)
        await response.write_eof()
        return response

    async def _stream_ffmpeg(
        self, request: web.Request, media: dict[str, object], start: float
    ) -> web.StreamResponse:
        headers: dict[str, str] = {"Content-Type": "audio/mpeg"}
        if icy_name := safe_header_value(str(media.get("title") or "")):
            headers["icy-name"] = icy_name
        if icy_desc := safe_header_value(str(media.get("artist") or "")):
            headers["icy-description"] = icy_desc

        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
        ]
        raw_headers = media.get("headers")
        if isinstance(raw_headers, dict) and raw_headers:
            headers_str = "".join(f"{k}: {v}\r\n" for k, v in raw_headers.items())
            cmd.extend(["-headers", headers_str])
        if start > 0:
            cmd.extend(["-ss", f"{start:.3f}"])
        cmd.extend(
            [
                "-i",
                str(media["url"]),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-b:a",
                FFMPEG_MP3_BITRATE,
                "-id3v2_version",
                "3",
                "-metadata",
                f"title={media['title']}",
                "-metadata",
                "album=YouTube",
            ]
        )
        if artist := str(media.get("artist") or ""):
            cmd.extend(["-metadata", f"artist={artist}"])
        cmd.extend(["-f", "mp3", "pipe:1"])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        response = web.StreamResponse(status=200, headers=headers)
        await response.prepare(request)
        disconnected = False
        try:
            assert proc.stdout is not None
            while chunk := await proc.stdout.read(STREAM_CHUNK_SIZE):
                await response.write(chunk)
            await response.write_eof()
        except (ConnectionResetError, asyncio.CancelledError):
            disconnected = True
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=FFMPEG_TERMINATE_TIMEOUT)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
            if not disconnected and proc.returncode not in (0, None) and proc.stderr:
                err = (await proc.stderr.read()).decode("utf-8", errors="replace").strip()
                if err:
                    self.logger.warning("ffmpeg error (rc=%s): %s", proc.returncode, err)
        return response
