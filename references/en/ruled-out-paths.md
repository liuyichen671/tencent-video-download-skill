# Ruled-Out Paths (Troubleshooting Reference — Do Not Retry)

> [简体中文](../ruled-out-paths.md) | **English**

Main workflow: [`../../SKILL.en.md`](../../SKILL.en.md). This document records approaches verified to fail or degrade performance so they are not re-tested.

## 1. Ruled-Out Download Paths

| Attempt | Observed Result |
|---|---|
| Direct `yt-dlp` / `Parabolic` / `FetchV` | Receives only low-res 300s preview (cookie domain matching + extractor mismatch) |
| Rewriting cookie domain to `.qq.com` for `yt-dlp` | Ineffective |
| Randomizing `guid` per request or concurrent multi-platform retries | Rapidly exhausts SVIP device slots and triggers `em=94` |
| `platform=10902` | Triggers `em=93` (account playback restriction); **never use** |
| `platform=10101` / `330201` / `4830201` | Returns `em=69` / `em=80` (region/file errors) |
| `platform=10901` with `sphttps=0` / `sphls=1` / `dtype=1,2` / `drm=0` / `sdtfrom` | All fall into `LEGO_LMT` 920 B/s throttling |
| `platform=10801` / `10201` / legacy `vv.video.qq.com/getinfo` | Also throttled to ~920 B/s |
| `platform=11` | Returns HTTP 80 + H.264 with occasional stalls; less stable than `4100201` |
| `curl_cffi` spoofing Chrome 131 TLS/H2 fingerprints | Still stalls at `8,183 B` on `10901`; throttling is not TLS-fingerprint driven |
| Dropping `brs` / `bre` or widening `bre` across segments | `403 (yunzhou_p3)`; `token` is strictly bound to `brs`/`bre` |
| Increasing `h2_burst` chunk size to `8192 B` or `32 KiB` | Exceeds the `8100 B` burst window; single-request time jumps from `0.036s` to `7.06s` |
| `urllib` 640-thread small-chunk writes directly to exFAT USB | Heavy TLS + USB small-file I/O overhead (~550 KiB/s) |
| High concurrency through a system HTTP proxy | Caps concurrent connections (~255) and drops speed; must use `trust_env=False` / `ProxyHandler({})` |

## 2. Working Solution (Built into `qq_dl.py` v3)

1. **Fixed `video_guid` + `platform=4100201` + `sphttps=1` + 24-way full-segment HTTP/2**: bypasses throttling at **20–44 MiB/s**.
2. **Fallback `h2_burst` (12 H2 connections × 256 streams × `8000 B`)**: sustains **3.8–4.85 MiB/s** even against `LEGO_LMT` nodes.
3. **Local SSD cache + muxing without `+faststart` on TS concat**: eliminates USB small-file churn and double full-file copies.

## 3. Ruled-Out Paths for Protected Streams ([`../../SKILL.en.md`](../../SKILL.en.md) §8)

| Attempt | Observed Result |
|---|---|
| Varying `drm` parameters in `getvinfo` to obtain an unencrypted `fhd` stream | No clear-stream bypass exists; `fhd` still returns master m3u8 + fMP4 |
| Locally generated test device certs (self-signed RSA + `DrmCertificate`) | Server rejects with `code=-1005` regardless of content ID |
| Changing challenge wrappers (raw / JSON / base64 / text), PSSH variants, or privacy mode | Identical results; issue is solely the device credential — **do not alter challenge format** |
| Extracting CDM from local desktop browser binaries | No direct export path; use a valid `.wvd` file |
| Brute-forcing AES-CTR IV derivations in Python | Implicit IV depends on segment timing; `ffmpeg -decryption_key` natively handles it |
| Using `mp4decrypt` / Bento4 on Tencent implicit-IV fMP4 | Unnecessary; dual-input `ffmpeg -decryption_key ... -c copy` handles both decryption and lossless muxing |
| Explicit `senc` / `cbcs` / single-file CENC PIFF cases | Supported via `mp4decrypt` (when available) and `qq_drm.decrypt_fragmented_mp4` built-in fallback; only **implicit IV** requires `ffmpeg_key` |
