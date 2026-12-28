# YouTube Audio Proxy for Music Assistant

Music Assistant **music** provider (`youtube_proxy`) that combines native YouTube search/playback with unauthenticated LAN HTTP proxy routes under `/yt_proxy/...` for Home Assistant `play_media` automations.

## Features

- Native Music Assistant `search`, `get_track`, and `get_stream_details`.
- Dynamic HTTP routes mounted directly onto Music Assistant's webserver (no separate container or port `8787`):
  - `GET /yt_proxy/healthz` — returns `200 ok`.
  - `GET /yt_proxy/metadata/<video_id>` — returns JSON metadata (`id`, `title`, `artist`, `thumbnail`, `duration`, and `content_type`).
  - `GET /yt_proxy/audio/<video_id>` — proxies best audio bytes with `Range` support and retries once on `403`/`410`.
  - `GET /yt_proxy/stream?q=<query>&start=<sec>` (alias `/yt_proxy/search`) — searches YouTube and transcodes via `ffmpeg` to MP3 (`192k`) with ICY/ID3 metadata.
  - `GET /yt_proxy/file/<video_id>` and `GET /yt_proxy/file?q=<query>` — caches full audio to disk with HTTP `206` byte-range support (falls back to `ffmpeg` for live streams).

## Configuration

| Key | Default | Description |
| --- | --- | --- |
| `cookies_file` | `""` | Optional Netscape-format `cookies.txt` path. |
| `pot_server_url` | `""` | Optional `bgutil-ytdlp-pot-provider` base URL. |
| `cache_ttl` | `14400` | Stream URL cache TTL in seconds (clamped to URL `expire` minus 60s). |
| `enable_file_cache` | `true` | Enable `/yt_proxy/file` disk caching. |
| `cache_dir` | `/data/youtube_proxy_cache` | Directory for cached audio files (advanced). |
| `cache_max_bytes` | `4294967296` (4 GiB) | Max disk cache size before evicting oldest entries (advanced). |

## Home Assistant Example

Point your automation's `play_media` URL at Music Assistant:

```text
http://<MA_HOST>:<MA_PORT>/yt_proxy/stream?q=<title and channel>&start=<seconds>
```

## Notes

- Intended for **personal / self-hosted LAN use**; dynamic routes under `/yt_proxy/...` are unauthenticated and `/yt_proxy/file` caches audio locally.
- If submitting publicly to `music-assistant/community-catalog`, disable or remove persistent `/file` caching.
