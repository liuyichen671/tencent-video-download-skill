# Protected Distribution / DRM Support Matrix

> [简体中文](../DRM支持矩阵.md) | **English**

This document is the detailed specification behind [`../../SKILL.en.md`](../../SKILL.en.md) §8, covering playlist formats, protection schemes, key sources, muxing strategies, CLI flags, known boundaries, and self-test coverage for `qq_drm.py`, `qq_protected.py`, and `qq_decrypt.py`.

**Scope**: Operates strictly on locally downloaded media files and standard playback authorization flows without modifying servers or content protection mechanisms. Device credentials and key caches are read locally only and never written to docs, logs, or external output.

---

## 1. Support Matrix

| Dimension | Coverage | Implementation |
|---|---|---|
| Playlist sources | Tencent `getvinfo` (`--vid`), any local/remote m3u8 (`--m3u8`), existing shard dir with `manifest.json` (`--src`) | `qq_protected.resolve_playlists` / `run_pipeline` |
| Master playlists | `#EXT-X-STREAM-INF` multi-variant, `#EXT-X-MEDIA` (`AUDIO` / `VIDEO` / `SUBTITLES` / `CLOSED-CAPTIONS`), `#EXT-X-SESSION-KEY`, `#EXT-X-I-FRAME-STREAM-INF` | `qq_drm.parse_master` |
| Variant selection | `best` (highest bandwidth), bandwidth integer, `1080p`/`720p`/`fhd`/`shd`/`uhd`, `hevc`/`avc`, `#N` index, dict (`min_bandwidth`/`max_bandwidth`/`max_height`/`codec`) | `qq_drm.choose_variant` |
| Rendition selection | `DEFAULT=YES` preferred; filter by `NAME` / `LANGUAGE` / `GROUP-ID` / `#N`; `--all-audio` keeps all audio tracks; arbitrary audio & subtitle counts | `qq_drm.choose_rendition` / `qq_protected.track_kind` |
| Media playlists | `#EXT-X-MAP` (multiple supported), `#EXT-X-KEY` key rotation, `#EXT-X-BYTERANGE`, `#EXT-X-DISCONTINUITY`, `#EXTINF`, relative/absolute URLs, `data:` URI, `skd://` URI | `qq_drm.parse_media` |
| Protection schemes | `NONE` (clear), `AES-128`, `SAMPLE-AES` (FairPlay / cbcs), `SAMPLE-AES-CTR` (Widevine / cenc), `SAMPLE-AES-CBC`, PlayReady KEYFORMAT, `org.w3.clearkey`, arbitrary `KEYFORMAT`/`KEYFORMATVERSIONS` | `qq_drm.parse_key_line` / `classify` |
| DRM identification | Widevine / PlayReady / FairPlay / Common / Marlin / ClearKey (via `KEYFORMAT` UUID & PSSH system ID) | `qq_drm.KEYFORMAT_SYSTEM` / `pssh_system_ids` |
| Containers | fMP4 (`init` + `moof/mdat`), MPEG-TS, single-file CENC MP4/PIFF (built-in decryptor fallback) | `qq_drm.classify` / `decrypt_fragmented_mp4` |
| Shard downloading | Concurrent HTTP/2 (`QQ_PROT_WORKERS`, default 32), resume, CDN rotation, `#EXT-X-BYTERANGE` Range requests, local m3u8 shard copying, `brs/bre` byte-length check, `progress.json` | `qq_protected.download_shards` |
| Key sources | Local `content_keys.json` (3 JSON schemas), explicit `--key KID:KEY`, `--keys`, AES-128 URI (`http`/`data`), Widevine license exchange | `qq_decrypt.resolve_keys` / `qq_drm.widevine_keys` |
| License protocol | Multi-PSSH (plus constructing PSSH from KID), multi-`.wvd` rotation, `STREAMING`/`OFFLINE`, privacy mode + service cert, `raw`/`json_b64`/`json_challenge`/`form` wrappers, `{code,ckc}` / raw / multi-field JSON | `qq_drm.widevine_keys` / `_post_license` / `_license_bytes` |
| Muxing strategies | `ffmpeg_key` (`-decryption_key`, implicit/explicit CENC), `mp4decrypt`, `builtin` (CENC/CBCS box decryptor), `ffmpeg_hls` (native AES-128), `clear_copy`, with auto-fallback | `qq_drm.choose_strategy` / `qq_decrypt.run_strategy` |
| Verification | `ffprobe` (duration/resolution/codec/tracks/size), first-10s decode check, multi-point spot check | `qq_drm.ffprobe_verify` / `decode_spot_check` |

### 1.1 Auto-Branch Signals

`qq_dl.build_tasks()` inspects `qq_drm.is_protected(text)` and `getvinfo` fields (`ckc` / `drm` / `encrypt` / `drm_type`), raising `ProtectedStream` on any match so `qq_batch.py` transitions to `qq_protected.run_pipeline()`.
Signals include: `#EXT-X-KEY`, `#EXT-X-SESSION-KEY`, `SAMPLE-AES*`, `#EXT-X-MAP`, `#EXT-X-STREAM-INF`, `KEYFORMAT=`, `KEYID=0x`, `skd://`, `data:text/plain;base64`, `data:application/octet-stream;base64`, and DRM system UUIDs.
This check runs *before* `REQUIRE_HEVC` so protected H.264 streams are never skipped as "non-HEVC".

---

## 2. Strategy Selection & Fallback Order

| Protection / Container | Primary | Fallback Chain |
|---|---|---|
| Clear / any container | `clear_copy` (`-c copy`) | — |
| AES-128 / TS or fMP4 | `ffmpeg_hls` (local playlist + `key_NN.bin`) | `clear_copy` |
| `cenc` (`SAMPLE-AES-CTR`) / fMP4 | `ffmpeg_key` (`-decryption_key`) | `mp4decrypt` (if available) → `builtin` |
| `cbcs` (`SAMPLE-AES`) / fMP4 | `mp4decrypt` (if available), else `ffmpeg_key` | `builtin` |
| `SAMPLE-AES` / TS (FairPlay) | `builtin` (with explicit `senc`); requires FairPlay keys | — |
| Single-file CENC MP4 / PIFF | `mp4decrypt` or `builtin` | `ffmpeg_key` |

`--strategy` forces a single strategy without fallback.
`mp4decrypt` can be pointed to via `MP4DECRYPT_BIN`; otherwise the built-in decryptor parses `tenc` / `schm` / `senc` / `uuid-senc` / `saiz` / `saio` / `trun` / `tfhd` and supports AES-CTR (`cenc`), AES-CBC (`cbcs`), `crypt_byte_block:skip_byte_block` pattern encryption, subsamples, and constant IVs. **Implicit IV (no `senc`) is outside the built-in decryptor's scope** and is handled by `ffmpeg_key` (which matches Tencent's `SAMPLE-AES-CTR` fMP4 format: `schm=cenc`, 8-byte IV size in `tenc`, no `senc` box).

---

## 3. CLI Reference

### `qq_protected.py` (Shard Download + Muxing)

| Flag | Description |
|---|---|
| `--vid` / `--cid` | Fetch stream via Tencent `getvinfo` |
| `--m3u8` | Local or remote m3u8 path/URL (bypasses `getvinfo`) |
| `--src` | Existing shard directory containing `manifest.json` (skips download) |
| `--out` | Output MP4 path |
| `--defn` | `best` (default) / `uhd` / `fhd` / `shd` / `hd` / `sd` |
| `--hevc` / `--h264` | Prefer H.265 / force H.264 (default H.264) |
| `--variant` | Master variant selector: `best` / `1080p` / `fhd` / bandwidth / `hevc` / `avc` / `#N` |
| `--audio` / `--subtitle` | Rendition selector: `default` / NAME / LANGUAGE / `#N` |
| `--all-audio` | Keep all audio tracks |
| `--allow-clear` | Allow downloading & muxing unencrypted HLS playlists |
| `--wvd` | Device credential `.wvd` file or directory (repeatable) |
| `--key` | Explicit `KID:KEY` pair or JSON file (repeatable) |
| `--pssh` | Additional base64 PSSH (repeatable) |
| `--license-url` | Custom license server URL |
| `--wrapper` | Challenge wrapper: `raw` / `json_b64` / `json_challenge` / `form` |
| `--privacy-mode` / `--service-cert` | Widevine privacy mode & service certificate |
| `--strategy` | Force muxing strategy |
| `--plan-only` / `--download-only` / `--keep-tmp` | Plan only / download shards only / retain intermediate files |

### `qq_decrypt.py` (Muxing)

`--src` (required), `--out`, `--wvd` (repeatable), `--keys`, `--key` (repeatable), `--pssh` (repeatable), `--license-url`, `--wrapper`, `--privacy-mode`, `--service-cert`, `--strategy`, `--tmp`, `--keep-tmp`, `--no-decode-check`.

### `qq_batch.py` (Auto-Branch)

`url`, `vid`, `list`, and `album` accept all protected-stream options above; `--m3u8` triggers the single-file pipeline directly.

---

## 4. Example Commands

```powershell
cd "<skill-dir>"

# Automatic branching for any protected Tencent Video stream
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "./downloads"

# Direct local or remote m3u8
py -3 -u qq_batch.py vid placeholder --m3u8 "<m3u8-path-or-URL>" --out "./downloads/output.mp4"
py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "./downloads/output.mp4"

# Master playlist variant + explicit audio/subtitle tracks
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle zh --out "./downloads/output.mp4"

# Offline muxing from existing shards + cached keys
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4"

# Fully offline with explicit KID:KEY
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4" --key <KID>:<KEY>

# Custom license endpoint + privacy mode
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4" ^
  --license-url "<url>" --wrapper json_challenge --privacy-mode --service-cert "<cert>"

# Force strategy & run offline self-test
py -3 -u qq_decrypt.py --src "<shards-dir>" --out "./downloads/output.mp4" --strategy mp4decrypt
py -3 -u qq_drm_selftest.py
```

---

## 5. `manifest.json` Schema (Backward-Compatible)

```jsonc
{
  "vid": "...", "cid": "...", "defn": "fhd", "hevc": false,
  "title": "...", "duration": 4459.32, "width": 1920, "height": 1080,
  "ckc": "<license-url>",
  "encrypted": true, "method": "SAMPLE-AES-CTR",
  "mode": "cenc", "container": "fmp4", "scheme": "cenc",
  "source": "getvinfo",          // or "m3u8"
  "systems": ["widevine"], "kids": ["<32hex>"], "psshs": ["<base64>"],
  "license_url": "", "session_keys": [], "bases": ["<CDN base>"],
  "variant": "#EXT-X-STREAM-INF:...",
  "tracks": [
    {"kind": "video", "type": "VIDEO", "sub_url": "...", "segments": 449,
     "bytes": 1016930449, "key": "#EXT-X-KEY:...", "keys": [{...}],
     "duration": 4459.28, "has_map": true, "has_byterange": false,
     "has_discontinuity": false}
  ],
  "items": [
    {"index": 0, "name": "0000.mp4", "url": "...", "expect": 1145,
     "range": null, "key": {...}, "kind": "video", "track": "video",
     "duration": 0, "discontinuity": false, "init_name": "", "is_init": true}
  ],
  "keys_timeline": [], "key_rotation": false,
  "explicit_keys": {}, "has_map": true, "has_byterange": false,
  "has_discontinuity": false, "generated": "..."
}
```

Legacy manifests (`vid`/`cid`/`title`/`duration`/`tracks[].key`/`items[]`) remain fully supported via `qq_drm.classify` and `qq_decrypt.concat_tracks`.

---

## 6. Known Boundaries

1. **FairPlay / PlayReady licensing**: Parsing and classification are built in, but automated license exchange is only implemented for Widevine CDM. FairPlay (`skd://`) and PlayReady streams require external `--key KID:KEY` or `--license-url` + `--wrapper`.
2. **Implicit-IV TS containers**: `ffmpeg -decryption_key` only supports CENC MP4; AES-128 TS uses `ffmpeg_hls`, while FairPlay `SAMPLE-AES` TS requires explicit keys + built-in decryption.
3. **Built-in decryptor scope**: Only handles fMP4 with explicit `senc` (or `uuid-senc` + `saiz`/`saio`); implicit-IV fMP4 (Tencent) must use `ffmpeg_key`.
4. **L1/L2 device credentials**: Only L3 `.wvd` credentials are used; if an endpoint enforces L1, `code=-1005` is returned.
5. **Subtitle tracks**: WebVTT/SRT subtitles in MP4 are muxed as `mov_text`, while video and audio remain lossless `-c copy`.
6. **Online authorization prerequisites**: Requires valid VIP cookies with fixed `video_guid`; when `content_keys.json` or `--key` is provided, muxing runs completely offline.

---

## 7. Self-Test Summary

`qq_drm_selftest.py` runs 100% offline (no network access, no real credentials) covering: master multi-variant/multi-track selection, AES-128 key rotation, `BYTERANGE`, `DISCONTINUITY`, Widevine/FairPlay/PlayReady/ClearKey classification, strategy matrix, 3 key-cache formats, multi-KID PSSH construction, synthetic `cenc` & `cbcs` fMP4 decryption round-trips, auto-branch detection, and local m3u8 manifest & shard staging (**62 / 62 checks passing**).
