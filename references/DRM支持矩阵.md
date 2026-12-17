# 受保护分发 / DRM 支持矩阵（通用能力说明）

本文是 `SKILL.md` 第 8 节的能力底稿，描述 `qq_drm.py` + `qq_protected.py` + `qq_decrypt.py` 覆盖的
播放列表形态、保护方式、密钥来源与封装策略，以及未覆盖的边界与自检方式。

**适用范围**：仅处理本机已有媒体文件与标准播放授权流程，不改动服务端、不改写内容保护机制；
设备凭据与媒体参数缓存只在本机读取，不写入文档、日志或对外输出。

---

## 1. 支持矩阵

| 维度 | 覆盖 | 实现位置 |
|---|---|---|
| 播放列表来源 | 腾讯 `getvinfo`（`--vid`）、任意本地/远端 m3u8（`--m3u8`）、已有 `manifest.json` 的分片目录（`--src`） | `qq_protected.resolve_playlists` / `run_pipeline` |
| master 播放列表 | `#EXT-X-STREAM-INF` 多变体、`#EXT-X-MEDIA` 的 AUDIO / VIDEO / SUBTITLES / CLOSED-CAPTIONS、`#EXT-X-SESSION-KEY`、`#EXT-X-I-FRAME-STREAM-INF` 属性解析 | `qq_drm.parse_master` |
| 变体选择 | `best`（最高带宽）、按带宽数字、按 `1080p`/`720p`/`fhd`/`shd`/`uhd`、按 `hevc`/`avc` 编码、按 `#N` 序号、dict 形式的 `min_bandwidth`/`max_bandwidth`/`max_height`/`codec` | `qq_drm.choose_variant` |
| 辅轨选择 | `DEFAULT=YES` 优先；按 NAME / LANGUAGE / GROUP-ID / `#N` 选择；`--all-audio` 保留全部音轨；多音轨与字幕轨任意数量 | `qq_drm.choose_rendition` / `qq_protected.track_kind` |
| media 播放列表 | `#EXT-X-MAP`（可多次）、`#EXT-X-KEY` key rotation、`#EXT-X-BYTERANGE`（Range 请求）、`#EXT-X-DISCONTINUITY`、`#EXTINF`、相对/绝对 URL、`data:` URI、`skd://` URI | `qq_drm.parse_media` |
| 保护方式 | `NONE`（明文）、`AES-128`、`SAMPLE-AES`（FairPlay / cbcs）、`SAMPLE-AES-CTR`（Widevine / cenc）、`SAMPLE-AES-CBC`、PlayReady KEYFORMAT、`org.w3.clearkey`、任意 `KEYFORMAT` / `KEYFORMATVERSIONS` 组合 | `qq_drm.parse_key_line` / `classify` |
| DRM 系统识别 | Widevine / PlayReady / FairPlay / Common / Marlin / ClearKey（按 KEYFORMAT urn:uuid 与 PSSH system id） | `qq_drm.KEYFORMAT_SYSTEM` / `pssh_system_ids` |
| 容器 | fMP4（init + moof/mdat）、MPEG-TS、单文件 CENC MP4/PIFF（内置解封装回退） | `qq_drm.classify` / `decrypt_fragmented_mp4` |
| 分片落盘 | 32 并发 HTTP/2、断点续传、备用 CDN base 轮换、`#EXT-X-BYTERANGE` Range 请求、本地 m3u8 分片直接复制、`brs/bre` 长度强校验、`progress.json` | `qq_protected.download_shards` |
| 密钥来源 | 本地 `content_keys.json`（三种 JSON 格式）、`--key KID:KEY` 显式注入、`--keys` 指定缓存、AES-128 key URI（http/data）、Widevine 在线授权 | `qq_decrypt.resolve_keys` / `qq_drm.widevine_keys` |
| 授权协议 | 多 PSSH（含从 KID 构造 Widevine PSSH）、多 `.wvd` 设备凭据轮换、`STREAMING`/`OFFLINE` 授权类型、隐私模式 + 服务证书、`raw`/`json_b64`/`json_challenge`/`form` 请求体封装、`{code,ckc}` 与裸 license 及多字段 JSON 响应 | `qq_drm.widevine_keys` / `_post_license` / `_license_bytes` |
| 封装策略 | `ffmpeg_key`（`-decryption_key`，隐式/显式 CENC）、`mp4decrypt`、`builtin`（内置 cenc/cbcs 解封装）、`ffmpeg_hls`（原生 AES-128）、`clear_copy`（明文），失败自动降级 | `qq_drm.choose_strategy` / `qq_decrypt.run_strategy` |
| 验收 | ffprobe 比对时长/分辨率/编码/音轨/字幕/体积、前 10 秒解码抽检、多点抽检工具 | `qq_drm.ffprobe_verify` / `decode_spot_check` |

### 1.1 自动分支信号

`qq_dl.build_tasks()` 用 `qq_drm.is_protected(text)` + `getvinfo` 层的 `ckc` / `drm` / `encrypt` / `drm_type`
字段判定，命中即抛 `ProtectedStream`，`qq_batch.py` 转 `qq_protected.run_pipeline()`。
信号集合包含：`#EXT-X-KEY`、`#EXT-X-SESSION-KEY`、`SAMPLE-AES*`、`#EXT-X-MAP`、
`#EXT-X-STREAM-INF`、`KEYFORMAT=`、`KEYID=0x`、`skd://`、`data:text/plain;base64`、
`data:application/octet-stream;base64`、各 DRM system UUID。
判定在 `REQUIRE_HEVC` 之前，避免受保护 H.264 流被误判为「非 H.265」跳过。

---

## 2. 封装策略与降级顺序

| 保护方式 / 容器 | 首选策略 | 自动降级 |
|---|---|---|
| 明文 / 任意容器 | `clear_copy`（`-c copy`） | — |
| AES-128 / TS 或 fMP4 | `ffmpeg_hls`（本地 playlist + 本地 `key_NN.bin`） | `clear_copy` |
| cenc（SAMPLE-AES-CTR）/ fMP4 | `ffmpeg_key`（`-decryption_key`） | `mp4decrypt`（若可用）→ `builtin` |
| cbcs（SAMPLE-AES）/ fMP4 | `mp4decrypt`（若可用），否则 `ffmpeg_key` | `builtin` |
| SAMPLE-AES / TS（FairPlay） | `builtin`（显式 senc 时）；需 FairPlay 授权参数 | — |
| 单文件 CENC MP4 / PIFF | `mp4decrypt` 或 `builtin` | `ffmpeg_key` |

`--strategy` 可强制指定任一策略（跳过自动降级链）。
`mp4decrypt` 未安装时可用 `MP4DECRYPT_BIN` 指定，或走内置解封装回退；
内置解封装解析 `tenc` / `schm` / `senc` / `uuid-senc` / `saiz` / `saio` / `trun` / `tfhd`，
支持 AES-CTR（cenc）、AES-CBC（cbcs）与 `crypt_byte_block:skip_byte_block` pattern encryption、
subsample 加密区间与常量 IV。**隐式 IV（无 senc）不在内置解封装能力内**，由 ffmpeg 处理
（腾讯的 SAMPLE-AES-CTR fMP4 正是这种形态：`schm=cenc`、`tenc` 的 IV 长度 8、无 `senc` 箱）。

---

## 3. 参数全表

### `qq_protected.py`（落盘 + 调用封装）

| 参数 | 说明 |
|---|---|
| `--vid` / `--cid` | 腾讯 getvinfo 取流 |
| `--m3u8` | 本地或远端 m3u8，绕开 getvinfo |
| `--src` | 已有分片目录（含 `manifest.json`），跳过下载 |
| `--out` | 成片绝对路径 |
| `--defn` | `best`（默认）/ `uhd` / `fhd` / `shd` / `hd` / `sd` |
| `--hevc` | 优先请求 H.265 |
| `--variant` | master 变体：`best`/`1080p`/`fhd`/带宽数字/`hevc`/`avc`/`#N` |
| `--audio` / `--subtitle` | 辅轨：`default`/NAME/LANGUAGE/`#N` |
| `--all-audio` | 保留全部音轨 |
| `--allow-clear` | 明文列表也允许落盘 |
| `--wvd` | 设备凭据 `.wvd`（可重复，可给目录） |
| `--key` | 显式 `KID:KEY`（可重复，可给 JSON 文件） |
| `--pssh` | 额外 PSSH base64（可重复） |
| `--license-url` | 自定义播放授权端点 |
| `--wrapper` | 请求体封装 `raw`/`json_b64`/`json_challenge`/`form` |
| `--privacy-mode` / `--service-cert` | Widevine 隐私模式与服务证书 |
| `--strategy` | 强制封装策略 |
| `--plan-only` / `--download-only` / `--keep-tmp` | 只出清单 / 只落盘 / 保留临时文件 |

### `qq_decrypt.py`（封装）

`--src`（必需）、`--out`、`--wvd`（可重复）、`--keys`、`--key`（可重复）、`--pssh`（可重复）、
`--license-url`、`--wrapper`、`--privacy-mode`、`--service-cert`、`--strategy`、
`--tmp`、`--keep-tmp`、`--no-decode-check`。

### `qq_batch.py`（自动分支）

`url` / `vid` / `list` / `album` 四个子命令均可附加上述全部受保护分发参数；
`--m3u8` 会直接走单文件全链路（输出单集 MP4）。

---

## 4. 典型命令

```powershell
cd "<skill-dir>"

# 自动分支（覆盖全部受保护信号）
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "<输出目录>"

# 直接给任意 m3u8（本地或远端）
py -3 -u qq_batch.py vid placeholder --m3u8 "<m3u8路径或URL>" --out "<成片路径>"
py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "<成片路径>"

# master 多变体 + 指定音轨/字幕
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle 中文 --out "<成片路径>"

# 离线：已有分片目录 + 已有参数缓存（不联网）
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>"

# 显式注入媒体参数（完全离线，不走授权端点）
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>" --key <KID>:<KEY>

# 自定义授权端点 / 隐私模式 / 服务证书
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>" ^
  --license-url "<端点>" --wrapper json_challenge --privacy-mode --service-cert "<证书>"

# 强制策略与自检
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>" --strategy mp4decrypt
py -3 -u qq_drm_selftest.py
```

---

## 5. `manifest.json` 结构（新格式，兼容旧格式）

```jsonc
{
  "vid": "...", "cid": "...", "defn": "fhd", "hevc": false,
  "title": "...", "duration": 4459.32, "width": 1920, "height": 1080,
  "ckc": "<播放授权地址>",
  "encrypted": true, "method": "SAMPLE-AES-CTR",
  "mode": "cenc", "container": "fmp4", "scheme": "cenc",
  "source": "getvinfo",          // 或 "m3u8"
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

旧格式（`vid/cid/title/duration/tracks[].key/items[]`）完全兼容：`qq_drm.classify` 会从
`tracks[].key` 反推 mode / container / systems / kids，`qq_decrypt.concat_tracks` 用
`it["kind"]` 分组，产出与原流程逐字节一致。

---

## 6. 已知边界

1. **FairPlay / PlayReady 授权**：能力层能识别 KEYFORMAT 与 PSSH、能落盘与归类，
   但内容密钥获取仅实现 Widevine CDM 协议；FairPlay `skd://` 与 PlayReady 授权需外部提供
   `--key KID:KEY` 或 `--license-url` 配合 `--wrapper` 手工适配。
2. **隐式 IV 的 TS 容器**：ffmpeg 的 `-decryption_key` 只支持 CENC MP4；
   AES-128 TS 走 `ffmpeg_hls`，FairPlay SAMPLE-AES TS 需显式参数与内置解封装。
3. **内置解封装**：仅处理显式 senc（或 uuid-senc + saiz/saio）的 fMP4；
   隐式 IV（腾讯 fMP4）必须由 `ffmpeg_key` 处理。
4. **L1/L2 设备凭据**：只支持 L3 `.wvd`；服务端要求 L1 时会返回 `code=-1005`，需换有效凭据。
5. **字幕编码**：MP4 容器里 WebVTT/SRT 字幕轨会转成 `mov_text`，其余音视频仍为 `-c copy` 无损。
6. **在线授权前置条件**：Cookie 需有效 VIP 登录态且固定复用 `video_guid`；
   已有 `content_keys.json` 或 `--key` 时全流程可完全离线。

---

## 7. 自检与实测结论

`qq_drm_selftest.py` 为纯离线自检（不联网、不读真实凭据或媒体参数），覆盖：
master 多变体/多轨选择、AES-128 key rotation、BYTERANGE、DISCONTINUITY、
Widevine/FairPlay/PlayReady/clearkey KEYFORMAT 归类、分类与策略矩阵、三种密钥缓存格式、
多 KID PSSH 构造、cenc 与 cbcs 内置解封装还原、自动分支判定、本地 m3u8 清单与落盘。
**实测 62 项全部通过**（2026-12-12）。

旧分片目录端到端回归（`_加密原始流_j4103f4drqa`，899 片 / 1021 MiB）：
`cenc` + `fmp4` + `widevine` 分类 → 离线命中 2 组媒体参数缓存 → `ffmpeg_key` 策略 →
H.264 1920×1080 + AAC、4459.33 s（`manifest.duration` 4459.32 s）、1019.9 MiB，
前 10 秒与 600/2000/3500/4440 s 多点解码抽检通过；与扩展前结果一致。

`qq_drm.parse_tenc` 已从真实 init 分片解析出
`kid`、`iv_size=8`、`is_protected=1`、`scheme=cenc`，与 m3u8 的 `KEYID` 一致。
