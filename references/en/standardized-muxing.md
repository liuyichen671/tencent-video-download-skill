# Standardized Muxing Specification for Protected fMP4 Streams (fMP4 → Standard MP4)

> [简体中文](../标准化封装方法.md) | **English**

> This document records the complete end-to-end architecture for locally downloaded protected fMP4 streams (`SAMPLE-AES-CTR` / Widevine `cenc` / **implicit IV**): **shard staging → playback authorization parameter resolution → concatenation → `ffmpeg` standardized muxing → lossless merge → verification**.
> **Scope**: Operates strictly on locally stored media files and standard playback authorization flows without modifying servers, bypassing content protection mechanisms, or logging plaintext keys or cookies.
> **Note**: Historical references to `dl_encrypted.py` have been superseded by `qq_protected.py` + `qq_drm.py` + `qq_decrypt.py`. Current CLI flags are documented in [`../../SKILL.en.md`](../../SKILL.en.md) §8 and [`drm-support-matrix.md`](./drm-support-matrix.md).

---

## 0. Benchmark Reference & Prerequisites

| Item | Value |
|---|---|
| Input Shards | `<shards-dir>` (e.g., 449 video shards + 450 audio shards including init segments = 899 shards / 1021 MiB) |
| Protection | HLS `#EXT-X-KEY:METHOD=SAMPLE-AES-CTR`, Widevine `cenc` (AES-128-CTR), **implicit IV** |
| Video / Audio | H.264/AVC 1920×1080 + AAC |
| Verification | H.264 1920×1080 + AAC, `4459.33s` (`manifest.duration` = `4459.32s`), `1019.9 MiB`, first-10s & multi-point decode checks clean |
| Script | `qq_decrypt.py` |

Prerequisites:
1. Valid VIP account cookies (`cookie.txt` in Netscape format, containing `v_vusession` and `video_guid`);
2. A valid client device credential file (`.wvd` containing `client_id` and device private key);
3. Complete shards on disk with `manifest.json` (or `playlist_local.m3u8`);
4. `ffmpeg` with `-decryption_key` support (verified with FFmpeg 8.0).

---

## 1. Environment & Dependencies

### 1.1 Components

| Component | Role | Installation / Location |
|---|---|---|
| Python | Script runtime | Python 3.10+ |
| `pywidevine` | Widevine L3 CDM (`Device` / `Cdm` / `PSSH` / `license_protocol_pb2`) | `pip install pywidevine` |
| `protobuf` | Protobuf structures (`SignedMessage`, etc.) | Installed with `pywidevine` |
| `pycryptodome` | `getvinfo` cKey AES-CBC signing (`qq_getvinfo.py`) | `pip install pycryptodome` |
| `httpx[http2]` / `h2` | Async HTTP/2 shard downloading (`qq_protected.py` / `qq_dl.py`) | `pip install "httpx[http2]"` |
| `ffmpeg` / `ffprobe` | CENC standardization + dual-input lossless mux + verification | System `PATH` or `FFMPEG_BIN` / `FFPROBE_BIN` |
| `cdm/device.wvd` | User-supplied Android L3 `.wvd` credential (not in repo) | `<skill-dir>/cdm/device.wvd` |

### 1.2 Environment Variables

| Variable | Default | Description |
|---|---|---|
| `FFMPEG_BIN` | `ffmpeg` on `PATH` | Explicit `ffmpeg` executable path |
| `FFPROBE_BIN` | `ffprobe` on `PATH` | Explicit `ffprobe` executable path |
| `QQ_WVD_FILE` | `<skill-dir>/cdm/device.wvd` | Default `.wvd` credential path |
| `QQ_COOKIE_FILE` | `<skill-dir>/cookie.txt` | VIP cookie file path |
| `QQ_PLATFORM` | `4100201` | `getvinfo` platform ID |
| `QQ_TMP_DIR` / `LOCALAPPDATA` | `%LOCALAPPDATA%\qq_dl_cache` | Local SSD directory for temporary mux files |

---

## 2. Directory Layout

```
<shards-dir>/
├── manifest.json            Metadata + ordered list of all track shards / URLs / expected sizes
├── progress.json            Download checkpoint state
├── content_keys.json        Cached KID->key pairs (local-only, never share)
├── video/
│   ├── playlist_local.m3u8  Local playlist (#EXT-X-KEY preserved verbatim)
│   ├── 0000.mp4             Init segment (ftyp + moov with sinf/tenc/pssh)
│   └── 0001.mp4 ...         Media segments (moof + mdat)
└── audio/
    ├── playlist_local.m3u8
    ├── 0000.mp4             Init segment
    └── 0001.mp4 ...
```

---

## 3. Protocol & Container Internals

### 3.1 `getvinfo` DRM Behavior

`qq_getvinfo.py` queries `https://h5vv6.video.qq.com/getvinfo` with fixed `video_guid` + AES-CBC `cKey` (`encryptVer=8.1`, `sphls=2`, `dtype=3`, `drm=40`, `platform=4100201`):

| `drm` | `em` | Observed Result |
|---|---|---|
| `0` / `1` / `8` | `69` | Rejected (`em=69`), no playlist |
| `16` | `0` | FairPlay `ckc` (`.../vod/fairplay/v1/getckc`), H.264 1080P |
| `32` / `40` | `0` | Widevine `ckc` (`https://fairplay.l.qq.com/vod/widevine/v1/getlicense?key=...`), H.264 1080P |

The returned `vi.ul.m3u8` is a master playlist referencing video & audio sub-playlists. Each sub-playlist carries `#EXT-X-MAP` (init segment) and `#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI="data:text/plain;base64,<PSSH>",KEYID=0x<KID>,KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"`.
Note that the PSSH contains only `{provider: "tencent", content_id: "<vid>"}` — the actual per-track KIDs live in `#EXT-X-KEY` `KEYID` and the init segment's `tenc.default_KID`.

### 3.2 ISO BMFF / fMP4 + Implicit CENC Box Tree

- Init segment (`ftyp` + `moov`): `stbl.stsd` contains `encv` (or `enca`) → `sinf` → `frma` (`avc1` / `mp4a`), `schm` (`scheme_type='cenc'`, `scheme_version=0x00010000`), and `schi` → `tenc` (`default_IsEncrypted=1`, `default_Per_Sample_IV_Size=8`, `default_KID=<track KID>`).
- Media segments (`moof` + `mdat`): contain `mfhd`, `traf` (`tfhd`, `tfdt`, `trun`). **There are no `senc`, `saiz`, `saio`, or `seig` boxes** — IVs are implicit (derived from HLS SAMPLE-AES segment/sample timing).

### 3.3 License Exchange & Why `ffmpeg -decryption_key` Works

```
PSSH (base64 from m3u8) ──► Cdm.open()
                          │
                          ├─ get_license_challenge(session, pssh,
                          │      license_type="STREAMING", privacy_mode=False)
                          ▼
POST vi.ckc (Content-Type: application/octet-stream, body = raw challenge bytes)
                          │
                          ▼  JSON {"code": 0, "ckc": "<base64 license>"}
Cdm.parse_license(session, base64decode(ckc))
                          ▼
Cdm.get_keys(session) → [Key{kid, key, type="CONTENT"}, ...]
```

- **Request body must be raw challenge bytes** (`Content-Type: application/octet-stream`) with VIP `Cookie`, `Referer`, `Origin`, and `ProxyHandler({})`.
- **Standardized muxing**: `ffmpeg`'s `mov`/`mp4` demuxer natively implements implicit-IV `cenc` (`SAMPLE-AES-CTR`) derivation when given `-decryption_key <32-hex-key>` before each `-i`:

```bash
ffmpeg -hide_banner -v warning -y \
  -decryption_key "<VIDEO_KEY>" -i "$TMP/video_enc.mp4" \
  -decryption_key "<AUDIO_KEY>" -i "$TMP/audio_enc.mp4" \
  -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart "<output.mp4>"
```

- Do **not** add `-fflags +genpts`, `concat` demuxer, or `-bsf:a aac_adtstoasc` here (those belong to TS concatenation only).

---

## 4. End-to-End Usage (`qq_decrypt.py`)

```bash
cd "<skill-dir>"

# Standard online key fetch -> concat -> mux -> verify -> cleanup
python -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>"

# Fully offline (when content_keys.json already exists)
python -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>"

# Custom .wvd device file or keep temp encrypted files
python -u qq_decrypt.py --src "<shards-dir>" --out "<output.mp4>" --wvd "<other.wvd>" --keep-tmp
```

`qq_decrypt.py` masks `-decryption_key` values with `<content-key>` in console logs so plaintext keys are never printed.

---

## 5. Empirical Troubleshooting Matrix

| Attempt | Observed Result | Conclusion |
|---|---|---|
| Locally self-generated RSA + `DrmCertificate` test CDM | `HTTP 200 {"code": -1005}` across `STREAMING`/`AUTOMATIC`/`OFFLINE` | `-1005` = device credential rejected; requires a valid L3 `.wvd` |
| Varying headers or challenge wrappers (`json`, `b64`, `form`, etc.) | All `-1005` (except service cert request) | **Format must be raw challenge bytes** |
| Varying `drm=0/1/8` / `sphls` / `dtype` / `encryptVer` | `em=69` or still encrypted | No parameter bypass exists for unencrypted `fhd` |
| Brute-forcing AES-CTR IV derivations in Python | 0 valid H.264 matches | Implicit IV is not stored in containers; use `ffmpeg -decryption_key` |
| Valid Android L3 `.wvd` + `STREAMING` raw challenge | `code=0`, 2 `CONTENT` keys matching `KEYID` | **Verified working path** |

---

## 6. Error Codes Quick Reference

| Error / Symptom | Meaning | Resolution |
|---|---|---|
| `em=94` / `ret=5001` | Simultaneous playback device limit exceeded | Remove extra devices or wait ~10 min; ensure `video_guid` is fixed |
| `em=93` | Account playback restriction | Disable anomalous `platform` and verify playback in browser |
| `em=69` | Unsupported `drm` parameter combination | Use `drm=40` + `platform=4100201` |
| `code=-1005` | Device credential validation failed | Provide a valid `.wvd` via `--wvd` or `QQ_WVD_FILE` |
| Widespread shard HTTP 403 | `token` / `ckc` ticket expired | Rerun command to refresh `getvinfo` while preserving downloaded shards |
| `Invalid NAL unit` / artifacts | Key/KID mismatch or shard ordering error | Verify `content_keys.json` `kid` vs `KEYID` and `manifest.items` |
| `ffmpeg` lacks `-decryption_key` | Old or stripped build | Upgrade to FFmpeg 8.0+ |
