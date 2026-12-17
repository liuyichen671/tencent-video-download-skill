# Stream Acquisition, cKey Signing & v3 HTTP/2 Acceleration

> [简体中文](../flow-and-signing.md) | **English**

Main execution workflow: [`../../SKILL.en.md`](../../SKILL.en.md). This document covers protocol internals and empirical tuning notes.

## 1. Why Authenticated `getvinfo` Is Required

Standard tools (e.g., `yt-dlp` `vqq:video`) requesting `h5vv6.video.qq.com/getvinfo` do not send `.v.qq.com` domain cookies to `h5vv6.video.qq.com`, so the server treats the request as an anonymous guest (`login <= 0`, `preview=300`, low-resolution 5-minute preview only).

- **Key to activating VIP state**: Join all cookie fields into a single `Cookie` request header **without domain matching**.
- **Validity indicators**: `login > 0` (usually `1` or `3`), `em == 0`, `fl.fi` includes `fhd` (1920×1080), and total playlist duration matches `vi.td`.

## 2. `vinfo_proxy` and `getvinfo`

1. `POST https://vd6.l.qq.com/vinfo_proxy` (`qq_vinfo.py`): Places the full `document.cookie` into the JSON body's `vqqcookie` field to retrieve album `data.coverInfo` (`cid` / `title` / `video_ids`) and per-episode `videoInfo` (title, duration, category tags).
2. `GET https://h5vv6.video.qq.com/getvinfo` (`qq_getvinfo.py`):
   - **cKey signing**: `AES-CBC` encrypts the payload using `KEY`/`IV`; plaintext is space-padded to a 16-byte multiple, output as uppercase hex.
   - **Device fingerprint `guid`**: **Must reuse `video_guid` from `cookie.txt`** (`get_device_guid()`). Never randomize 16-char `guid` values or retry across platforms simultaneously, or each new `guid` consumes an SVIP concurrent-device slot and quickly triggers `em=94`.
   - **Platform parameter `platform`**: Defaults to **`4100201`** (overridable via `QQ_PLATFORM`, with automatic fallback to `10901` when movie titles return only a 180s preview on `4100201`). Routes to `omexts.tc.qq.com` / `*.v.smtcdns.com` for 20–44 MiB/s across 24 concurrent HTTP/2 streams.
   - **Core query fields**: `vid`, `cid`, `cKey`, `encryptVer=8.1`, `sphls=2`, `dtype=3`, `defn`, `appVer=3.5.57`, `otype=json`, `sphttps=1`, `hevclv=0` (or `28` with `--hevc`), `drm=40`.

## 3. Segment Structure & Dual Transport Modes

Unencrypted TS streams are sliced into ~12-second byte ranges using `brs` / `bre`:
```
...ts?index=0&start=0&end=12040&brs=0&bre=4860175&ver=4&token=...
```
- **Direct edge priority**: Prefer nodes returning `200`/`206` directly, deferring `apdcdn` (`302` redirect) nodes to retries.
- **Automatic mode switching**: Before downloading, probes the first 64 KiB of segment 0 (`timeout=5s`, `< 4.5s` = clear):
  - **`fast` mode**: 24 concurrent full-segment HTTP/2 downloads (typically 15–44 MiB/s).
  - **`h2_burst` fallback**: When encountering `Server: LEGO_LMT` 920 B/s throttling, exploits the unthrottled initial burst window (`<= 8,100 B`; requests `> 8,191 B` stall for 7 seconds) using **`12` H2 connections × `256` concurrent streams × `H2_CHUNK = 8000 B`** assembled in memory before atomic disk write, achieving **3.8–4.85 MiB/s**.

## 4. Codec Checks & Protected-Stream Branching

- When `--require-hevc` is active and `vi.hevc == 0` (H.264 only), the episode is skipped.
- `qq_dl.build_tasks()` checks `qq_drm.is_protected()` (master playlist / `#EXT-X-KEY` / `#EXT-X-SESSION-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` / `KEYID=0x` / `skd://` / `data:...base64` / DRM system UUID) and `getvinfo` fields (`ckc` / `drm` / `encrypt` / `drm_type`), raising `ProtectedStream` so `qq_batch.py` routes to Section 6. **This check must precede HEVC enforcement** because protected streams often ship H.264 only.

## 5. Local SSD Caching & Lossless Muxing

1. Temporary shards and `ffmpeg` intermediate outputs stay on local SSD (`%LOCALAPPDATA%\qq_dl_cache\...`), avoiding random writes or double copies on removable USB drives.
2. Concatenation command:
```bash
ffmpeg -y -hide_banner -loglevel warning -fflags +genpts -f concat -safe 0 -i concat.txt \
  -c copy -bsf:a aac_adtstoasc _mux_tmp.mp4
```
Omitting `-movflags +faststart` on TS concat avoids rewriting the full MP4; after `ffprobe` passes, the file is atomically moved/replaced to the target path.

## 6. Standardized Muxing Pipeline for Protected Streams ([`SKILL.en.md`](../../SKILL.en.md) §8)

When `getvinfo` delivers a master m3u8 (`#EXT-X-STREAM-INF` video + `#EXT-X-MEDIA:TYPE=AUDIO` audio), streams use **fMP4 + `#EXT-X-KEY:METHOD=SAMPLE-AES-CTR`**:

1. `qq_protected.py` parses sub-playlists (`#EXT-X-MAP` init segment `moov` containing `sinf/schi/tenc`, followed by `moof+mdat` media segments), downloads them verbatim, and writes `manifest.json`.
2. `qq_decrypt.py` exchanges the Widevine challenge with `vi.ckc` using `Device.load(.wvd)`, caches track KID→key mappings in `<src>/content_keys.json`.
3. Because Tencent fMP4 shards use **implicit CENC AES-CTR** (8-byte IV in `tenc`, no `senc` box), `ffmpeg -decryption_key` natively handles decryption + lossless dual-input muxing:
```bash
ffmpeg -y -decryption_key <video_key> -i video_enc.mp4 \
       -decryption_key <audio_key> -i audio_enc.mp4 \
       -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart "<output.mp4>"
```
4. `ffprobe` verifies duration against `manifest.duration` and decodes the first 10 seconds; temporary concatenated files are cleaned after verification.

Full box-tree and protocol details: [`standardized-muxing.md`](./standardized-muxing.md).

## 7. Universal Capability Layer (`qq_drm.py`)

| Layer | Capabilities |
|---|---|
| Parsing | `parse_master` (multi-variant + AUDIO/VIDEO/SUBTITLES/CLOSED-CAPTIONS + SESSION-KEY), `choose_variant` / `choose_rendition`, `parse_media` (MAP / BYTERANGE / key rotation / DISCONTINUITY / relative & local URLs) |
| Classification | `parse_key_line` (`method` + `KEYFORMAT` → `system`), `classify` (`mode`, `container`, `systems`, `kids`, `psshs`) |
| Key Resolution | `parse_key_specs` / `load_key_cache` / `save_key_cache` / `fetch_aes128_key` / `widevine_keys` (multi-PSSH, multi-`.wvd`, privacy mode, service cert, 4 challenge wrappers, multiple license response shapes) |
| Muxing | `choose_strategy` + auto-fallback; built-in `decrypt_fragmented_mp4` (`tenc`/`schm`/`senc`/`uuid-senc`/`saiz`/`saio`/`trun`/`tfhd`, CENC AES-CTR, CBCS AES-CBC, pattern encryption, subsamples, constant IV) |
| Verification | `ffprobe_verify` / `decode_spot_check` / `atomic_move` |

See [`drm-support-matrix.md`](./drm-support-matrix.md) for the full compatibility matrix and 62-item offline self-test (`qq_drm_selftest.py`).
