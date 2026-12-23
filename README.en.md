# Tencent Video Universal Downloader & Standardized Muxer (v3 Engine / Agent Skill)

> [简体中文](./README.md) | **English**

**Full Agent Skill manual: [`SKILL.en.md`](./SKILL.en.md).** To let an AI coding agent download any Tencent Video (`v.qq.com`) URL or album, install this repository as an Agent Skill (e.g., copy to `~/.agents/skills/tencent-video-download/`) or point the agent to this directory.

## Features

- **VIP Full-Length Access (`getvinfo` + cKey)**: Sends full cookie headers without domain filtering and fixes `video_guid` reuse to prevent `em=94` simultaneous-device-limit errors.
- **v3 Async HTTP/2 Engine (`qq_dl.py`)**: Uses `platform=4100201` with 24 concurrent HTTP/2 segment downloads (20–44 MiB/s), and automatically falls back to `h2_burst` (`12` H2 connections × `256` streams × `8000 B` burst chunks) when hitting `LEGO_LMT` throttling.
- **Universal Protected Stream / HLS Support (`qq_drm.py` → `qq_protected.py` → `qq_decrypt.py`)**: Automatically detects master playlists, `AES-128`, `SAMPLE-AES` / `SAMPLE-AES-CTR` / `SAMPLE-AES-CBC`, fMP4, and multi-track audio/subtitles, and muxes into standard MP4 via `ffmpeg -decryption_key`, `mp4decrypt`, built-in CENC/CBCS decryptor fallback, or native HLS.
- **Local SSD Cache & Atomic Output**: Caches temporary segments, `ffmpeg` mux intermediates, and `batch_state.json` on local SSD (`%LOCALAPPDATA%\qq_dl_cache`), verifies with `ffprobe`, and atomically writes the final MP4 to the target directory.

## Setup & Prerequisites

1. Install Python dependencies (Python 3.10+ recommended):

```bash
pip install -r requirements.txt
```

2. Ensure `ffmpeg` and `ffprobe` are in your system `PATH` (or set `FFMPEG_BIN` / `FFPROBE_BIN` environment variables).
3. Export your logged-in Tencent Video VIP cookies in Netscape 7-column format and save as `cookie.txt` in this directory (see [`cookie.txt.example`](./cookie.txt.example); **never commit real credentials**).
4. Optional for Widevine-protected streams (`SAMPLE-AES-CTR` / fMP4): place a valid client device credential `.wvd` file at `cdm/device.wvd` (or pass `--wvd` / `QQ_WVD_FILE`; no `.wvd` files are included in this repository).

## Common Commands

```powershell
cd "<skill-dir>"

# 1. Probe VIP status, available resolutions, and codec (default: best quality + H.264; add --hevc for H.265)
py -3 qq_getvinfo.py probe "https://v.qq.com/x/cover/<cid>/<vid>.html"

# 2. Download a single episode (default: best quality + H.264; use --defn uhd/fhd/shd/hd/sd, --hevc to prefer H.265)
py -3 -u qq_batch.py url "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "./downloads"

# 3. Enumerate an entire album/series and filter by keywords
py -3 -u qq_batch.py album "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "./downloads/<show>" --include "纯享" --exclude "预告,花絮"

# 4. Generate an episode list JSON first, then batch download
py -3 qq_series.py --url "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "episodes.json" --category "正片"
py -3 -u qq_batch.py list "episodes.json" --out "./downloads/<show>"

# 5. Protected streams (AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / fMP4 / master): qq_batch branches automatically
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "./downloads/<show>"
py -3 -u qq_protected.py --vid <VID> [--cid <CID>] --out "./downloads/output.mp4"

# 6. Any local/remote m3u8, variant/track selection, explicit keys, or custom license endpoint
py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "./downloads/output.mp4"
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle zh --out "./downloads/output.mp4"
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4" --key <KID>:<KEY>
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4" --license-url "<url>" --wrapper json_challenge

# 7. Standardized muxing only from an existing local shard directory (fully offline with content_keys.json)
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4"

# 8. Offline capability matrix self-test (62 checks, no network or credentials required)
py -3 -u qq_drm_selftest.py
```

## Reference Documentation

| File | Description |
|---|---|
| [`SKILL.en.md`](./SKILL.en.md) | Complete AI execution manual (English) |
| [`SKILL.md`](./SKILL.md) | Complete AI execution manual (简体中文) |
| [`references/en/troubleshooting.md`](./references/en/troubleshooting.md) | Common errors & symptom-to-fix table |
| [`references/en/flow-and-signing.md`](./references/en/flow-and-signing.md) | `getvinfo` / `vinfo_proxy`, cKey signing, `video_guid` reuse, HTTP/2 & `h2_burst` internals |
| [`references/en/ruled-out-paths.md`](./references/en/ruled-out-paths.md) | Empirically ruled-out paths and throttling conclusions |
| [`references/en/standardized-muxing.md`](./references/en/standardized-muxing.md) | Protected distribution (`SAMPLE-AES-CTR` / fMP4 / implicit IV) specification & box-tree analysis |
| [`references/en/drm-support-matrix.md`](./references/en/drm-support-matrix.md) | Supported HLS/DRM matrix, strategy fallback chain, full CLI options, `manifest.json` schema |
| [`cookie.txt.example`](./cookie.txt.example) | Netscape cookie file format example |
| [`browser_extension/`](./browser_extension/README.md) | Zero-click Chrome/Edge MV3 Cookie Auto-Sync extension & Native Messaging host |

## Performance & Resilience

- **Multi-HTTP/2 pool + weak-network adaptation**: Defaults to `6` independent HTTP/2 clients × `48` workers with latency-ranked CDN selection; auto-throttles to `4–6` workers and `90s` read timeout when probed speed is `< 1.0 MiB/s` (overridable via `QQ_PROT_CONNS` / `QQ_PROT_WORKERS` / `QQ_PROT_TIMEOUT` / `QQ_FAST_CONNS` / `QQ_FAST_WORKERS`).
- **Multi-episode pipelining**: `qq_batch.py` overlaps downloading episode `N+1` with background muxing/copying of episode `N` (disable with `--no-pipeline`).
- **Fast muxing**: `qq_decrypt.py` skips `-movflags +faststart` by default to avoid rewriting the entire MP4 (opt in with `--faststart`).

## License & Disclaimer

- Released under the [MIT License](./LICENSE) for personal study, technical research, and local media compatibility archiving of content you are authorized to access. Please respect platform terms of service and applicable copyright laws.
- This repository contains no real user `cookie.txt` or `.wvd` device credentials; users supply their own local files and must never redistribute credentials.
