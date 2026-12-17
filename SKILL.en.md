---
name: tencent-video-download
description: Download Tencent Video (v.qq.com) VIP movies, TV series, variety shows, or full albums as standard MP4 files, or resume/batch-download using VIP cookies. Automatically picks the highest available resolution (best) and H.264/AVC by default (optional --defn for specific resolution, --hevc to prefer H.265), uses the platform=4100201 async HTTP/2 engine (with 8000 B burst fallback), caches on local SSD, verifies via ffprobe, and automatically routes protected streams (AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / fMP4 / Widevine / FairPlay / PlayReady / multi-variant master playlists) through the universal standardized muxing pipeline.
agent_created: true
---

# Tencent Video Universal Download & Standardized Muxing (Default Best Quality H.264 / v3 Engine)

> [简体中文](./SKILL.md) | **English**

## 1. Goals & Fixed Constraints

Download any `v.qq.com` VIP feature, episode, or variety show into a standard **MP4 (default: highest available quality + H.264/AVC + AAC)** saved to the target directory (default `./downloads`). Plain TS streams use the high-speed HTTP/2 engine; protected distributions (`AES-128` / `SAMPLE-AES` / `SAMPLE-AES-CTR` / `SAMPLE-AES-CBC` / fMP4 / multi-variant master / Widevine / FairPlay / PlayReady) automatically branch to Section 8.

| Item | Default |
|---|---|
| Resolution & Codec | `defn = "best"` (automatically picks the highest resolution/bitrate available to the account & title; override with `--defn uhd/fhd/shd/hd/sd`). Default codec is **H.264/AVC** (`hevclv=0`); pass `--hevc` to prefer H.265 or `--require-hevc` to enforce H.265 strictly. Never switch to `yt-dlp` / `Parabolic` / `FetchV`. |
| Tool Directory | `<skill-dir>` |
| Unified Entry | `qq_batch.py` (`url` / `vid` / `list` / `album` subcommands) |
| Core Engine | `qq_dl.py` v3 Async HTTP/2 (`platform=4100201`, 24 concurrent full-segment streams, 20–44 MiB/s measured; auto-switches to 12×256 `H2_CHUNK=8000 B` burst fallback on throttled edges) |
| Protected Streams | `qq_drm.py` (universal HLS/DRM layer) → `qq_protected.py` (shard downloader) → `qq_decrypt.py` (multi-strategy muxer), auto-branched by `qq_batch.py`; see [`references/en/drm-support-matrix.md`](./references/en/drm-support-matrix.md) |
| Device Fingerprint | Always reuse `video_guid` from `cookie.txt` (never generate a random `guid`) |
| Cache Strategy | Temporary shards, `ffmpeg` muxing, and `batch_state.json` all stay on local SSD (`%LOCALAPPDATA%\qq_dl_cache`, overridable via `QQ_TMP_DIR`). Verified outputs are atomically moved to the target directory; `batch_state.json` is never written inside the media output directory. |

## 2. Subcommand Selection

| User Input | Command |
|---|---|
| Single episode page URL | `py -3 -u qq_batch.py url "<URL>" --out "<out-dir>" [--defn best] [--hevc]` |
| Bare 11-char `vid` | `py -3 -u qq_batch.py vid <VID> [--cid <CID>] --out "<out-dir>" [--defn best] [--hevc]` |
| Full series / variety show URL (optional keyword filter) | `py -3 -u qq_batch.py album "<URL>" --out "<out-dir>" [--defn best] [--include k1,k2] [--exclude k1,k2] [--category name]` |
| Existing episode manifest JSON (`episodes.json`) | `py -3 -u qq_batch.py list "<episodes.json>" --out "<out-dir>" [--defn best]` |
| Probe resolution, VIP status, and DRM/codec only | `py -3 qq_getvinfo.py probe "<URL-or-VID>"` (default `best`, or `all` for every format) |
| Enumerate album episodes only (no download) | `py -3 qq_series.py --url "<URL>" --out "<episodes.json>" [--include ...] [--exclude ...] [--category ...]` |
| Standardized muxing from an existing local shard dir | `py -3 -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>"` |
| End-to-end protected download for a specific `vid` | `py -3 -u qq_protected.py --vid <VID> [--cid <CID>] [--defn best] --out "<output.mp4>"` |
| Direct local/remote m3u8 (bypass `getvinfo`) | `py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "<output.mp4>"` (or `qq_batch.py ... --m3u8`) |
| Offline capability matrix self-test | `py -3 -u qq_drm_selftest.py` |

URL extraction patterns: `https://v.qq.com/x/cover/<cid>/<vid>.html` or `https://v.qq.com/x/page/<vid>.html`.

## 3. Pre-Flight Checks

### 3.1 Dependencies & Syntax
Use `py -3` (Windows) or `python3` consistently so the environment with all packages installed is selected:
```powershell
cd "<skill-dir>"
py -3 -m py_compile qq_*.py
py -3 -c "import Crypto, httpx, h2, pywidevine, google.protobuf; print('deps OK')"
py -3 -u qq_drm_selftest.py
```
If packages are missing: `py -3 -m pip install pycryptodome "httpx[http2]" pywidevine protobuf`.

### 3.2 Install & Verify VIP Cookies
Cookies must be in Netscape 7-column format exported from an active VIP browser session (containing `v_vusession` and `video_guid`):
- Save as `cookie.txt` in `<skill-dir>`, or set `QQ_COOKIE_FILE=<absolute-path>`.
- **Self-check**:
```powershell
py -3 qq_getvinfo.py probe "<target-URL-or-VID>" --defn fhd
```
Pass criteria:
- `login > 0` (typically `1` or `3`)
- `em == 0`
- Available formats include `fhd` (and `hevc == 1` / `vcodec == 2` if `--hevc` was requested)
- Inline or remote playlist duration is close to `vi.td` (not a 300s preview)
- If the playlist is a master playlist or contains `#EXT-X-KEY` / `#EXT-X-MAP` / `#EXT-X-SESSION-KEY` or `getvinfo` returns `ckc`, it is a protected stream: **go straight to Section 8** (handled automatically by `qq_batch.py`; full signal list in [`references/en/drm-support-matrix.md`](./references/en/drm-support-matrix.md) §1.1).

### 3.3 `ffmpeg` / `ffprobe` & Network Environment
- `ffmpeg` / `ffprobe` are resolved from system `PATH`, overridable via `FFMPEG_BIN` / `FFPROBE_BIN`; optional `mp4decrypt` via `MP4DECRYPT_BIN`.
- Pause or close active Tencent Video browser tabs before downloading to avoid consuming extra simultaneous SVIP device slots; scripts explicitly disable system HTTP proxies (`trust_env=False` / `ProxyHandler({})`).

## 4. Batching, Filtering & Breakpoint Resume

1. **`album` one-command series download**:
   - Calls `qq_series.enumerate_album()` to fetch and filter `video_ids`, saves `<out-dir>\episodes.json`, then downloads episodes sequentially.
   - To organize into subdirectories, generate `episodes.json` with `qq_series.py`, add `"subdir": "folder-name"` to items, and run `qq_batch.py list`.
2. **Breakpoint resume**:
   - **Simply rerun the exact same command.** Already verified output MP4s are `[跳过]` (skipped); intact cached TS segments (length + `0x47` sync byte) are skipped; expired `token` values are refreshed automatically via `getvinfo`.
3. **Codec selection (H.264 / H.265)**:
   - Defaults to **H.264/AVC** (`hevclv=0`) for maximum compatibility and never skips titles that lack H.265.
   - Pass `--hevc` to prefer H.265 (falls back to H.264 if unavailable) or `--require-hevc` to skip non-HEVC titles strictly.
   - **Priority order**: `qq_dl.build_tasks()` checks for protected streams (`ProtectedStream`) *before* HEVC enforcement so protected H.264 streams are not misclassified under `--require-hevc`.
4. **Protected stream resume**: shards live under `%LOCALAPPDATA%\qq_dl_cache\protected_<vid>\<track>\NNNN.mp4` (`track` can be `video` / `audio` / `audio2` / `subtitle`, etc.), validated against `manifest.items[].expect`. Rerun `qq_protected.py` or the same `qq_batch.py` command to skip completed shards. Use `--variant` / `--audio` / `--subtitle` / `--all-audio` for track selection, and `--key` / `--license-url` / `--pssh` / `--wvd` for key/license parameters.

## 5. Verification & Reporting

`qq_batch.py` automatically runs `ffprobe` on every completed file: checks for both video and audio streams, `width >= 1280` (scaled by `defn`), `codec_name == "hevc"` (only when `--require-hevc` is set), duration within `< 5%` of expected, and file size `> 1 MiB` before cleaning that episode's local SSD shard cache.
The standardized muxing branch validates with `require_hevc=False` (typically H.264/AVC + AAC), and `qq_decrypt.py` additionally checks `manifest.duration` + decodes the first 10 seconds, dynamically adapting stream-count checks from `qq_drm.classify` (supporting video-only, multi-audio, and subtitle tracks).

Report to the user: output directory and file path, resolution / codecs / duration / size, succeeded / skipped / failed counts, remaining disk space, and the exact resume command.

## 6. File & Reference Index

| File | Purpose |
|---|---|
| `SKILL.en.md` / `SKILL.md` | Agent Skill execution manuals (English / 中文) |
| `qq_batch.py` | Unified entry (`url` / `vid` / `list` / `album`), scheduling, verification, cleanup, protected-flag passthrough |
| `qq_dl.py` | v3 Async HTTP/2 download engine (`fast` / `h2_burst` auto-switch) & `ffmpeg` muxing; raises `ProtectedStream` on protected playlists |
| `qq_drm.py` | **Universal HLS/DRM layer**: master/media parsing, DRM classification, PSSH/KID extraction, key resolution, strategy selection, built-in CENC/CBCS decryptor, verification |
| `qq_protected.py` | **Section 8 entry**: playlist parsing, `manifest.json` generation, concurrent shard download, invokes `qq_decrypt.py` |
| `qq_decrypt.py` | Multi-source parameter resolution → track concatenation → multi-strategy muxing & fallback → verification |
| `qq_drm_selftest.py` | Offline capability matrix self-test (62 checks, no network or credentials) |
| `cdm/device.wvd` | User-supplied client device credential (`qq_decrypt.py` default path; overridable via `QQ_WVD_FILE` or `--wvd`; not in repo) |
| `qq_getvinfo.py` | VIP `getvinfo` + cKey signing + `video_guid` reuse + format/VIP probe |
| `qq_series.py` | Album `video_ids` enumeration and keyword/category filtering |
| `qq_vinfo.py` | `vinfo_proxy` wrapper (fetches `coverInfo`) |
| `startup_config.json` | Player version configuration |
| `cookie.txt.example` | Netscape cookie format template |
| `references/en/flow-and-signing.md` | Request chain, cKey signing, HTTP/2 burst mechanics, lossless muxing |
| `references/en/ruled-out-paths.md` | Empirically ruled-out paths |
| `references/en/troubleshooting.md` | Error symptom → fix lookup table |
| `references/en/standardized-muxing.md` | **Section 8 full spec**: fMP4 box trees, implicit IV, end-to-end commands, troubleshooting matrix |
| `references/en/drm-support-matrix.md` | **Capability matrix**: supported scenarios, strategy fallback order, CLI flags, `manifest.json` schema, known limits |

## 7. Operational Discipline

- Real `cookie.txt` and `.wvd` credentials are user-supplied local secrets: never commit them to version control, write them into docs/logs, or print them to output.
- Never randomize `guid` or retry concurrently across platforms; always reuse `video_guid` from `cookie.txt` (prevents `em=94`).
- Abort immediately on `em=94` / `em=93` / expired cookie (`login <= 0`); never spin in retry loops.
- `<wvd>` and `<src>/content_keys.json` are local-only secrets/caches; `qq_decrypt.py` masks `-decryption_key` / `--key` values when logging commands.
- Standardized muxing operates strictly on locally downloaded media and standard playback authorization flows without modifying servers or content protection mechanisms.
- FairPlay and PlayReady license endpoints are not built in; provide `--key KID:KEY` or `--license-url` with `--wrapper` for those systems (see [`references/en/drm-support-matrix.md`](./references/en/drm-support-matrix.md) §6).

## 8. Protected Distribution & Universal HLS/DRM Support

Full specifications live in [`references/en/standardized-muxing.md`](./references/en/standardized-muxing.md) and [`references/en/drm-support-matrix.md`](./references/en/drm-support-matrix.md). This section is an actionable summary.

### 8.1 Entry Triggers

Triggered when `getvinfo`'s `vl.vi[0].ul.m3u8` is a master playlist, or any playlist contains `#EXT-X-KEY` / `#EXT-X-SESSION-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` / `KEYID=0x` / `skd://` / `data:...base64` / DRM system UUID, or `getvinfo` returns `ckc`.
`qq_dl.build_tasks()` checks `qq_drm.is_protected()` and raises `ProtectedStream`, which `qq_batch.py` catches across all four subcommands (`url` / `vid` / `list` / `album`) before HEVC enforcement.

Covers: `AES-128` / `SAMPLE-AES` / `SAMPLE-AES-CTR` / `SAMPLE-AES-CBC`, Widevine / FairPlay / PlayReady / ClearKey, fMP4 & TS, multi-variant master playlists, multi-audio/subtitle tracks, key rotation, `#EXT-X-BYTERANGE`, `#EXT-X-DISCONTINUITY`, multi-PSSH / multi-KID, and clear streams.

### 8.2 Automatic Branching (Recommended)

```powershell
cd "<skill-dir>"
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "<out-dir>"
```
`download_one()` catches `ProtectedStream` → `qq_protected.run_pipeline(vid, cid, out=final, defn, **OPTS)` → `verify(..., require_hevc=False)` → returns `ok` and cleans temporary caches; state is stored in `batch_state.json` under the local SSD cache (never in `<out-dir>`). `--variant` / `--audio` / `--subtitle` / `--all-audio` / `--key` / `--license-url` / `--pssh` / `--wvd` / `--wrapper` / `--strategy` are forwarded automatically via `OPTS`.

### 8.3 Manual Commands

```powershell
cd "<skill-dir>"

# A. Full pipeline for any vid (shards default to %LOCALAPPDATA%\qq_dl_cache\protected_<vid>)
py -3 -u qq_protected.py --vid <VID> [--cid <CID>] --out "<output.mp4>"

# B. Any local or remote m3u8 (bypasses getvinfo, supports non-Tencent HLS)
py -3 -u qq_protected.py --m3u8 "<m3u8-path-or-URL>" --out "<output.mp4>"
py -3 -u qq_batch.py vid placeholder --m3u8 "<m3u8>" --out "<output.mp4>"

# C. Multi-variant / explicit audio & subtitle selection
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle zh --out "<output.mp4>"
py -3 -u qq_protected.py --vid <VID> --variant hevc --all-audio --out "<output.mp4>"

# D. Generate manifest.json and local playlists only
py -3 -u qq_protected.py --vid <VID> --plan-only

# E. Download shards only, mux later
py -3 -u qq_protected.py --vid <VID> --download-only

# F. Reuse existing shard directory (fully offline if content_keys.json exists)
py -3 -u qq_protected.py --src "<shards-dir>" --out "<output.mp4>"
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>" [--wvd <device.wvd>] [--keys <content_keys.json>]

# G. Explicit keys / custom license endpoint / forced strategy
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>" --key <KID>:<KEY>
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>" --license-url "<url>" --wrapper json_challenge
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>" --strategy mp4decrypt

# H. Offline capability matrix self-test
py -3 -u qq_drm_selftest.py
```

### 8.4 Pipeline Overview

1. `qq_protected.build_manifest()`: `q.getvinfo(defn)` or `--m3u8` → `qq_drm.parse_master()` → `choose_variant()` / `choose_rendition()` → `parse_media()` → writes `<src>/manifest.json`, `keys_timeline.json`, and per-track `playlist_local.m3u8` (localizing AES-128 keys as `key_NN.bin`).
2. `download_shards()`: concurrent `httpx.AsyncClient(http2=True, trust_env=False)` (default 32 workers, configurable via `QQ_PROT_WORKERS` / `QQ_PROT_TIMEOUT` for low-bandwidth connections) downloads shards to `<src>/<track>/NNNN.<ext>`, verifying `expect` byte sizes and recording `progress.json` for resume.
3. `qq_drm.classify()` & `choose_strategy()`: infers `mode` (`clear`/`aes128`/`cenc`/`cbcs`), `container` (`fmp4`/`ts`), `systems`, `kids`, `psshs`, and builds the strategy fallback chain.
4. `qq_decrypt.resolve_keys()`: resolves KID→key in order **explicit `--key` > `manifest.explicit_keys` > `content_keys.json` cache > Widevine license request** (auto-refreshing `getvinfo` `ckc` on expiry).
5. `concat_tracks()` & `run_strategy()`: concatenates tracks in `manifest.items` order and runs `ffmpeg_key` (`-decryption_key`), `mp4decrypt`, `builtin` (CENC/CBCS box decryptor), `ffmpeg_hls`, or `clear_copy` with automatic fallback.

Tencent protected fMP4 streams use **implicit CENC AES-CTR** (`schm=cenc`, 8-byte IV in `tenc`, no `senc` box), which `ffmpeg -decryption_key` supports natively in a single lossless `-c copy` pass:
```bash
ffmpeg -hide_banner -v warning -y \
  -decryption_key <video_key> -i video_enc.mp4 \
  -decryption_key <audio_key> -i audio_enc.mp4 \
  -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart "<output.mp4>"
```

### 8.5 Verification

`qq_decrypt.py` verifies `qq_drm.classify` metadata, `ffprobe` duration vs `manifest.duration` (`< 5%` delta), `width >= 1280` (adjusted per `defn`), stream presence, file size `> 1 MiB`, and decodes the first 10 seconds. Manual multi-point spot check:

```powershell
ffprobe -v error -show_entries "stream=codec_name,codec_type,width,height:format=duration,size" -of json "<output.mp4>"
foreach ($T in 600,2000,3500,4440) { ffmpeg -v error -ss $T -i "<output.mp4>" -t 5 -f null - }
```

### 8.6 Strategy Priority & Fallback

| Protection / Container | Primary | Fallback |
|---|---|---|
| Clear (unencrypted) | `clear_copy` | — |
| AES-128 | `ffmpeg_hls` | `clear_copy` |
| `cenc` (`SAMPLE-AES-CTR`) / fMP4 | `ffmpeg_key` | `mp4decrypt` (if available) → `builtin` |
| `cbcs` (`SAMPLE-AES`) / fMP4 | `mp4decrypt` (if available), else `ffmpeg_key` | `builtin` |
| `SAMPLE-AES` / TS | `builtin` (when explicit `senc` present) | — |
| Single-file CENC MP4 / PIFF | `mp4decrypt` or `builtin` | `ffmpeg_key` |

`--strategy` forces a specific strategy without fallback. Built-in decryption supports AES-CTR / AES-CBC / pattern encryption / subsamples / constant IV, **not implicit IV** (handled by `ffmpeg_key`).

### 8.7 Quick Troubleshooting

| Symptom | Fix |
|---|---|
| `Cookie 已失效或非 VIP 态 (login=-2)` | Re-export Netscape `cookie.txt` (`v_vusession` + `video_guid`); offline muxing still works if `<src>/content_keys.json` or `--key` exists |
| `code=-1005` | Device credential rejected; provide a valid `.wvd` via `--wvd` or `QQ_WVD_FILE` (do not alter challenge wrapper) |
| `em=94` / `ret=5001` | Simultaneous playback device limit reached; remove extra devices in account settings and retry |
| `getvinfo 未返回 ckc` | Missing login state or `ckc` URL; verify `cookie.txt` and `--defn`, or pass `--license-url` |
| `缺少对应 KID 的媒体参数` | Returned KID does not match `KEYID`; delete `content_keys.json` to refetch or inject `--key KID:KEY` |
| `没有可用的 PSSH 或 KID` | Supply `--pssh <base64>` or `--key`; KID-only streams auto-construct Widevine PSSH |
| `主播放列表未解析出视频/音频子播放列表` | Non-standard master playlist; pass sub-playlist via `--m3u8` or pick via `--variant` / `--audio` |
| `分片长度不符` / `分片下载失败` | Expired `token` or transient shard error; rerun `qq_protected.py` to resume |
| `内置解封装未找到显式 IV（senc）信息` | Implicit-IV stream; switch to `--strategy ffmpeg_key` |
| `全部封装策略失败` | Inspect per-strategy errors; check keys, KID alignment, container, and shard order |
| `Invalid NAL unit` / corrupted video | Key/KID mismatch, wrong shard order, or incomplete concatenation; check `content_keys.json` & `manifest.items` |
