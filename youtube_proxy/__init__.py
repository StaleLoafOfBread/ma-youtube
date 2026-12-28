"""Music Assistant community provider for YouTube Audio Proxy."""

from __future__ import annotations

from collections.abc import Sequence

from music_assistant_models.config_entries import ConfigEntry, ConfigValueType
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import (
    Artist,
    AudioFormat,
    ItemMapping,
    MediaItemImage,
    ProviderMapping,
    SearchResults,
    Track,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.models.music_provider import MusicProvider

from .backend import ProxySettings, YouTubeProxyBackend
from .constants import (
    CONF_CACHE_DIR,
    CONF_CACHE_MAX_BYTES,
    CONF_CACHE_TTL,
    CONF_COOKIES_FILE,
    CONF_ENABLE_FILE_CACHE,
    CONF_POT_SERVER_URL,
    DEFAULT_CACHE_DIR,
    DEFAULT_CACHE_MAX_BYTES,
    DEFAULT_CACHE_TTL,
    DEFAULT_COOKIES_FILE,
    DEFAULT_ENABLE_FILE_CACHE,
    DEFAULT_POT_SERVER_URL,
)
from .helpers import extract_video_id
from .routes import YouTubeProxyRoutes

SUPPORTED_FEATURES = {
    ProviderFeature.SEARCH,
}


async def setup(
    mass: object, manifest: object, config: object
) -> YouTubeProxyProvider:
    """Initialize the YouTube Audio Proxy provider."""
    return YouTubeProxyProvider(mass, manifest, config)  # type: ignore[arg-type]


async def get_config_entries(
    mass: object,
    instance_id: str | None = None,
    action: str | None = None,
    values: dict[str, ConfigValueType] | None = None,
) -> tuple[ConfigEntry, ...]:
    """Return provider configuration entries."""
    return (
        ConfigEntry(
            key=CONF_COOKIES_FILE,
            type=ConfigEntryType.STRING,
            label="Cookies file path",
            default_value=DEFAULT_COOKIES_FILE,
            required=False,
            description="Optional path to a Netscape-format cookies.txt file.",
        ),
        ConfigEntry(
            key=CONF_POT_SERVER_URL,
            type=ConfigEntryType.STRING,
            label="PO token server URL",
            default_value=DEFAULT_POT_SERVER_URL,
            required=False,
            description="Optional bgutil-ytdlp-pot-provider base URL.",
        ),
        ConfigEntry(
            key=CONF_CACHE_TTL,
            type=ConfigEntryType.INTEGER,
            label="Stream URL cache TTL (seconds)",
            default_value=DEFAULT_CACHE_TTL,
            description="How long to cache resolved stream URLs (clamped to URL expiry).",
        ),
        ConfigEntry(
            key=CONF_ENABLE_FILE_CACHE,
            type=ConfigEntryType.BOOLEAN,
            label="Enable temporary playback cache (/file)",
            default_value=DEFAULT_ENABLE_FILE_CACHE,
            description=(
                "Opt-in bounded playback-only cache for /yt_proxy/file. "
                "Oldest entries are evicted automatically when max size is reached."
            ),
        ),
        ConfigEntry(
            key=CONF_CACHE_DIR,
            type=ConfigEntryType.STRING,
            label="Temporary playback cache directory",
            default_value=DEFAULT_CACHE_DIR,
            required=False,
            advanced=True,
        ),
        ConfigEntry(
            key=CONF_CACHE_MAX_BYTES,
            type=ConfigEntryType.INTEGER,
            label="Max playback cache size (bytes)",
            default_value=DEFAULT_CACHE_MAX_BYTES,
            advanced=True,
        ),
    )


class YouTubeProxyProvider(MusicProvider):
    """Music Assistant provider exposing YouTube search, playback, and LAN proxy routes."""

    def __init__(self, mass, manifest, config) -> None:
        super().__init__(mass, manifest, config, SUPPORTED_FEATURES)
        self.backend: YouTubeProxyBackend | None = None
        self.routes: YouTubeProxyRoutes | None = None

    async def handle_async_init(self) -> None:
        """Set up the yt-dlp backend and register dynamic HTTP routes."""
        raw_ttl = self.config.get_value(CONF_CACHE_TTL)
        raw_enable_cache = self.config.get_value(CONF_ENABLE_FILE_CACHE)
        raw_max_bytes = self.config.get_value(CONF_CACHE_MAX_BYTES)
        settings = ProxySettings(
            cookies_file=str(self.config.get_value(CONF_COOKIES_FILE) or ""),
            pot_server_url=str(self.config.get_value(CONF_POT_SERVER_URL) or ""),
            cache_ttl=int(DEFAULT_CACHE_TTL if raw_ttl is None else raw_ttl),
            enable_file_cache=bool(
                DEFAULT_ENABLE_FILE_CACHE
                if raw_enable_cache is None
                else raw_enable_cache
            ),
            cache_dir=str(self.config.get_value(CONF_CACHE_DIR) or DEFAULT_CACHE_DIR),
            cache_max_bytes=int(
                DEFAULT_CACHE_MAX_BYTES if raw_max_bytes is None else raw_max_bytes
            ),
        )
        self.backend = YouTubeProxyBackend(settings, self.logger)
        self.routes = YouTubeProxyRoutes(
            backend=self.backend,
            http_session=self.mass.http_session,
            logger=self.logger,
        )
        self.routes.register(self.mass.webserver)

    async def unload(self, is_removed: bool = False) -> None:
        """Unregister dynamic routes and release caches."""
        if self.routes is not None:
            self.routes.unregister()
            self.routes = None
        if self.backend is not None:
            self.backend.clear_locks()
            self.backend = None

    async def search(
        self,
        search_query: str,
        media_types: Sequence[MediaType],
        limit: int = 5,
    ) -> SearchResults:
        """Search YouTube for tracks."""
        results = SearchResults()
        if MediaType.TRACK not in media_types or self.backend is None:
            return results
        items = await self.backend.search(search_query, limit=limit)
        results.tracks = [self._to_track(item) for item in items]
        return results

    async def get_track(self, prov_track_id: str) -> Track:
        """Resolve a YouTube video ID or URL into a Music Assistant Track."""
        if self.backend is None:
            raise MediaNotFoundError("Provider is not initialized")
        video_id = extract_video_id(prov_track_id)
        if not video_id:
            raise MediaNotFoundError(f"Invalid YouTube video ID: {prov_track_id}")
        media = await self.backend.resolve(video_id)
        return self._to_track(media)

    async def get_stream_details(
        self, item_id: str, media_type: MediaType = MediaType.TRACK
    ) -> StreamDetails:
        """Return direct HTTP stream details for a YouTube video ID."""
        if self.backend is None:
            raise MediaNotFoundError("Provider is not initialized")
        video_id = extract_video_id(item_id)
        if not video_id:
            raise MediaNotFoundError(f"Invalid YouTube video ID: {item_id}")
        media = await self.backend.resolve(video_id)
        content_type = (
            ContentType.MP3
            if "mpeg" in str(media["content_type"])
            else ContentType.M4A
            if "mp4" in str(media["content_type"])
            else ContentType.OGG
        )
        return StreamDetails(
            item_id=video_id,
            provider=self.instance_id,
            audio_format=AudioFormat(content_type=content_type),
            stream_type=StreamType.HTTP,
            path=str(media["url"]),
            duration=int(media.get("duration") or 0) or None,
            can_seek=not bool(media.get("is_live")),
        )

    def _to_track(self, media: dict[str, object]) -> Track:
        video_id = str(media["id"])
        artist_name = str(media.get("artist") or "YouTube")
        track = Track(
            item_id=video_id,
            provider=self.instance_id,
            name=str(media.get("title") or video_id),
            duration=int(media.get("duration") or 0),
            provider_mappings={
                ProviderMapping(
                    item_id=video_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    url=f"https://www.youtube.com/watch?v={video_id}",
                )
            },
        )
        track.artists.append(
            Artist(
                item_id=artist_name,
                provider=self.instance_id,
                name=artist_name,
                provider_mappings={
                    ProviderMapping(
                        item_id=artist_name,
                        provider_domain=self.domain,
                        provider_instance=self.instance_id,
                    )
                },
            )
            if not isinstance(artist_name, ItemMapping)
            else artist_name
        )
        if thumbnail := str(media.get("thumbnail") or ""):
            track.metadata.add_image(
                MediaItemImage(
                    type=ImageType.THUMB,
                    path=thumbnail,
                    provider=self.instance_id,
                    remotely_accessible=True,
                )
            )
        return track
