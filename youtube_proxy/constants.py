"""Authoritative constants and configuration keys for YouTube Audio Proxy."""

from __future__ import annotations

import re

DOMAIN = "youtube_proxy"
ROUTE_PREFIX = "/yt_proxy"

# Configuration entry keys
CONF_COOKIES_FILE = "cookies_file"
CONF_POT_SERVER_URL = "pot_server_url"
CONF_CACHE_TTL = "cache_ttl"
CONF_ENABLE_FILE_CACHE = "enable_file_cache"
CONF_CACHE_DIR = "cache_dir"
CONF_CACHE_MAX_BYTES = "cache_max_bytes"

# Default configuration values
DEFAULT_COOKIES_FILE = ""
DEFAULT_POT_SERVER_URL = ""
DEFAULT_CACHE_TTL = 14400
DEFAULT_ENABLE_FILE_CACHE = False
DEFAULT_CACHE_DIR = "/data/.cache/youtube_proxy"
DEFAULT_CACHE_MAX_BYTES = 1 * 1024**3  # 1 GiB bounded playback cache

# Cache and streaming parameters
SEARCH_CACHE_TTL = 3600
MIN_CACHE_TTL = 60
URL_EXPIRE_SAFETY_MARGIN = 60
STREAM_CHUNK_SIZE = 64 * 1024
YTDL_SOCKET_TIMEOUT = 20
YTDL_RETRIES = 2
UPSTREAM_TIMEOUT = 30
FFMPEG_TERMINATE_TIMEOUT = 3.0
FFMPEG_MP3_BITRATE = "192k"

# Validation patterns
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_URL_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?.*v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
