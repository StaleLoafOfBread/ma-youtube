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
| `enable_file_cache` | `false` | Opt-in bounded playback-only cache for `/yt_proxy/file`. |
| `cache_dir` | `/data/.cache/youtube_proxy` | Directory for temporary playback-only cached audio files (advanced). |
| `cache_max_bytes` | `1073741824` (1 GiB) | Max playback cache size before evicting oldest entries (advanced). |

## Local Testing (HA Dev Add-on)

An isolated dev-mode Music Assistant add-on (`local_ma_dev`) is configured on Home Assistant to test custom providers without touching production MA:

- **Provider folder**: `\\10.0.0.241\share\ma_dev_providers\<domain>\` (mounted at `/share/ma_dev_providers` inside `local_ma_dev`).
- **Web UI**: `http://10.0.0.241:18095` (initial setup at `/setup`), or **MA Dev** in the Home Assistant sidebar.
- **Ports**: `18095` (API/UI) and `18097` (streams), separate from production MA.
- **Reload after edits**: Copy the updated provider folder into `\\10.0.0.241\share\ma_dev_providers\youtube_proxy\` and restart **Music Assistant (Dev)**.
- **Test other providers** (like `ma-beat-sfx`): drop its `beat_sfx/` folder into `\\10.0.0.241\share\ma_dev_providers\beat_sfx\` and restart **Music Assistant (Dev)**.

## Home Assistant Example

Point your automation's `play_media` URL at Music Assistant:

```text
http://<MA_HOST>:<MA_PORT>/yt_proxy/stream?q=<title and channel>&start=<seconds>
```

## Notes

- Dynamic routes under `/yt_proxy/...` are unauthenticated for LAN `play_media` automations.
- The `/yt_proxy/file` route is an opt-in, bounded playback-only cache (disabled by default) that automatically evicts oldest entries at `cache_max_bytes`.
- Licensed under [Apache-2.0](LICENSE).
