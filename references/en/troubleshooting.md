# Troubleshooting Quick Reference

> [简体中文](../troubleshooting.md) | **English**

Main workflow: [`../../SKILL.en.md`](../../SKILL.en.md). After fixing an error, **rerun the exact same command** to resume from checkpoint.

| Symptom | Fix |
|---|---|
| `未找到 Cookie 文件` / `login <= 0` / `仅试看片段` | Missing, expired, or non-VIP cookies. Log in with VIP in browser, export Netscape `cookies.txt` → save as `cookie.txt` (or set `QQ_COOKIE_FILE`); verify with `py -3 qq_getvinfo.py probe "<URL>"`. |
| `em=94` / `ret=5001` / simultaneous-device limit | SVIP simultaneous device slots full. Remove unused devices in Tencent Video device management (or wait ~10 min), close browser playback tabs, and verify `video_guid` was not randomized. |
| `em=93` (account playback restriction) | Stop using abnormal `platform` values (e.g., `10902`), wait for cooldown, and confirm normal playback in browser. |
| `当前视频流为非 H.265/HEVC (hevc=0)` | Title only serves H.264/AVC; omit `--require-hevc` (or add `--allow-h264`). |
| Master playlist / `#EXT-X-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` / `ckc` | Protected stream: `qq_drm.is_protected()` → `ProtectedStream` → `qq_batch.py` automatically runs `qq_protected.py` → `qq_decrypt.py`. See [`../../SKILL.en.md`](../../SKILL.en.md) §8 & [`drm-support-matrix.md`](./drm-support-matrix.md). |
| `Cookie 已失效或非 VIP 态 (login=-2)` | Re-export Netscape `cookie.txt` (`v_vusession` + `video_guid`). If `<src>/content_keys.json` already exists, standardized muxing can still finish offline. |
| `code=-1005` | Device credential rejected by license server; supply a valid `.wvd` via `qq_decrypt.py --wvd` or `QQ_WVD_FILE`. Do not change challenge wrapping. |
| `getvinfo 未返回 ckc` | Login state or license URL missing; verify cookies and `--defn`. |
| `缺少对应 KID 的媒体参数` | Returned KID does not match `tracks[].key` `KEYID`; delete `<src>/content_keys.json` to re-fetch, or pass `--key KID:KEY`. |
| `没有可用的 PSSH 或 KID` | Pass `--pssh <base64>` / `--key`; KID-only streams auto-build a Widevine PSSH. |
| `主播放列表未解析出视频/音频子播放列表` | Non-standard master layout; pass sub-playlist via `--m3u8` or select via `--variant` / `--audio`. |
| `内置解封装未找到显式 IV（senc）信息` | Implicit-IV stream; use `--strategy ffmpeg_key` (built-in decryptor only handles explicit `senc`/`saiz`/`saio`). |
| `全部封装策略失败` | Inspect per-strategy errors; force with `--strategy` or set `MP4DECRYPT_BIN` to Bento4 `mp4decrypt`. |
| `分片长度不符` / `分片下载失败` | Expired `token` or corrupted shard; rerun `qq_protected.py` to resume completed shards (`manifest.items[].expect`). |
| `Invalid NAL unit` / corrupted video | Key/KID mismatch, wrong shard order, or incomplete concat; inspect `content_keys.json` and `manifest.items`. |
| `ModuleNotFoundError: httpx` / `pywidevine` | Run with `py -3`, or `py -3 -m pip install -r requirements.txt`. |
| `ffmpeg` not found | Add `ffmpeg` / `ffprobe` to `PATH` or set `FFMPEG_BIN` / `FFPROBE_BIN`. |
| Engine shows `mode=h2_burst` | Edge hit `LEGO_LMT` throttling and switched to 8KB HTTP/2 burst mode automatically (keep `H2_CHUNK=8000`, never above `8100`). |
| `Errno 11004 getaddrinfo failed` on one edge | Normal; engine automatically rotates to the next CDN base. |
| Widespread HTTP 403 on shards | `token` expired after several hours; rerun the exact same command to refresh `getvinfo` URLs while keeping completed shards. |
| Insufficient local SSD cache space | Default `%LOCALAPPDATA%\qq_dl_cache`; override with `QQ_TMP_DIR=<path>`. |

## Expected VIP Probe Output

```
platform=4100201
login > 0 (typically 1 or 3)
em=0
hevc=1 (when --hevc is passed and title supports HEVC)
fl.fi includes fhd
playlist duration >= 0.85 * vi.td
```

## Manual Verification

```powershell
ffprobe -v error -show_entries "format=duration,size:stream=codec_type,codec_name,width,height" -of json "<output.mp4>"
```

Pass criteria: `width >= 1280` (for `1080p`), `video` is `h264` (or `hevc` when `--require-hevc` is used), `audio` is `aac`, `duration` within `< 5%` of expected, file `> 1 MiB`. For protected/standardized-mux outputs, also verify against `manifest.duration` and decode-check the first 10 seconds.
