---
name: tencent-video-download
description: 下载腾讯视频（v.qq.com）会员正片、剧集、综艺或整部专辑，或用会员 cookie 续跑/批量下载腾讯视频时使用。默认自动选择最高可用画质（best）与 H.264/AVC（可选 --defn 指定画质、--hevc 优先 H.265），支持 platform=4100201 高速整段 HTTP/2 引擎（含 8000 B 突发兜底）、本地 SSD 缓存封装、ffprobe 验收；检测到受保护分发（AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / fMP4 / Widevine / FairPlay / PlayReady / master 多变体）时自动转通用标准化封装流程。触发词：腾讯视频下载、v.qq.com、续跑整季、qq_batch、cookie 下载视频、加密流、DRM、标准化封装、qq_protected、qq_decrypt、qq_drm。This skill should be used when the user supplies a Tencent Video page URL, vid, or HLS playlist and asks for a full-length MP4 output.
agent_created: true
---

# 腾讯视频通用下载与标准化封装（默认最高画质 H.264 / v3 极速引擎）

> **简体中文** | [English](./SKILL.en.md)

## 1. 目标与固定约束

把任意 `v.qq.com` 的会员正片 / 剧集 / 综艺下载为标准 **MP4（默认自动最高可用画质 + H.264/AVC + AAC）** 并保存到指定目录（默认 `./downloads`）。普通 TS 流走高速 HTTP/2 引擎；受保护分发（AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / SAMPLE-AES-CBC / fMP4 / master 多变体 / Widevine / FairPlay / PlayReady）自动转第 8 节的通用标准化封装流程。

| 项 | 默认值 |
|---|---|
| 清晰度与编码 | 默认 `defn = "best"`（自动按分辨率/码率选择账号与片源可用的最高画质，也可通过 `--defn` 指定 `uhd`/`fhd`/`shd`/`hd`/`sd`）；默认编码 **H.264/AVC**（`hevclv=0`），如需 H.265 可加 `--hevc`（优先）或 `--require-hevc`（严格）。禁止改用 yt-dlp / Parabolic / FetchV |
| 工具目录 | `<skill-dir>`（本仓库所在目录） |
| 统一入口 | `qq_batch.py`（`url` / `vid` / `list` / `album` 四个通用子命令） |
| 底层引擎 | `qq_dl.py` v3 Async HTTP/2（`platform=4100201` 整段 24 并发，实测 20–44 MiB/s；限速自动切换 8×256 `H2_CHUNK=8000 B` 突发兜底） |
| 受保护分发 | `qq_drm.py`（通用能力层）→ `qq_protected.py`（任意 HLS 落盘）→ `qq_decrypt.py`（多策略封装），由 `qq_batch.py` 自动分支；支持矩阵见 `references/DRM支持矩阵.md` |
| 设备指纹 | 固定复用 `cookie.txt` 中的 `video_guid`（严禁随机生成 `guid`） |
| 缓存策略 | 临时分片、`ffmpeg` 封装与 `batch_state.json` 均走本机 SSD（`%LOCALAPPDATA%\qq_dl_cache`，可用 `QQ_TMP_DIR` 覆盖），校验通过后原子写入目标目录；不在成片输出目录创建 `batch_state.json` |

## 2. 根据用户诉求选子命令

| 用户给出 | 使用命令 |
|---|---|
| 单集播放页 URL | `py -3 -u qq_batch.py url "<URL>" --out "<输出目录>" [--defn best] [--hevc]` |
| 裸 11 位 `vid` | `py -3 -u qq_batch.py vid <VID> [--cid <CID>] --out "<输出目录>" [--defn best] [--hevc]` |
| 整部剧 / 综艺 URL（可选按关键词筛选） | `py -3 -u qq_batch.py album "<URL>" --out "<输出目录>" [--defn best] [--include 词1,词2] [--exclude 词1,词2] [--category 栏目名]` |
| 已有自定义清单 JSON（`episodes.json`） | `py -3 -u qq_batch.py list "<episodes.json>" --out "<输出目录>" [--defn best]` |
| 仅探测清晰度与是否带 DRM / 编码 | `py -3 qq_getvinfo.py probe "<URL或VID>"`（默认 `best`；或 `all` 查看全部可用画质） |
| 仅枚举专辑全部分集清单（不下载） | `py -3 qq_series.py --url "<URL>" --out "<episodes.json>" [--include ...] [--exclude ...] [--category ...]` |
| 已有本机分片目录，只需标准化封装 | `py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片路径>"` |
| 指定 vid 全链路跑受保护分发 | `py -3 -u qq_protected.py --vid <VID> [--cid <CID>] [--defn best] --out "<成片路径>"` |
| 直接给任意本地/远端 m3u8（绕开 getvinfo） | `py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "<成片路径>"`（或 `qq_batch.py ... --m3u8`） |
| 能力矩阵离线自检 | `py -3 -u qq_drm_selftest.py` |

从播放页 URL 提取规则：`https://v.qq.com/x/cover/<cid>/<vid>.html` 或 `https://v.qq.com/x/page/<vid>.html`。

## 3. 执行前检查

### 3.1 检查依赖与语法
建议统一用 `py -3`（Windows）或 `python3` 运行；先检查第三方依赖与离线能力自检：
```powershell
cd "<skill-dir>"
py -3 -m py_compile qq_*.py
py -3 -c "import Crypto, httpx, h2, pywidevine, google.protobuf; print('deps OK')"
py -3 -u qq_drm_selftest.py
```
缺依赖时：`py -3 -m pip install pycryptodome "httpx[http2]" pywidevine protobuf`。

### 3.2 安装并验证会员 Cookie
Cookie 必须为 Netscape 7 列格式、已登录腾讯视频 VIP 后导出（含 `v_vusession` 与 `video_guid`）：
- 放到本目录 `cookie.txt`，或设环境变量 `QQ_COOKIE_FILE=<绝对路径>`。
- **自检命令**：
```powershell
py -3 qq_getvinfo.py probe "<目标URL或VID>" --defn fhd
```
通过判据：
- `login > 0`（通常为 `1` 或 `3`）
- `em == 0`
- 可用清晰度含 `fhd`，`hevc == 1`（或 `vcodec == 2`）
- 内嵌或远端播放列表总时长接近 `vi.td`（非 300 秒试看）
- 若主播放列表为 master / 含任意 `#EXT-X-KEY` / `#EXT-X-MAP` / `#EXT-X-SESSION-KEY` 或 `getvinfo` 返回 `ckc`，说明是受保护分发，**直接转第 8 节**，不走 HEVC 校验；`qq_batch.py` 已自动完成该分支（判定信号全集见 `references/DRM支持矩阵.md` 第 1.1 节）

### 3.3 ffmpeg / ffprobe 与网络环境
- `ffmpeg` / `ffprobe` 默认从系统 `PATH` 查找，也可通过 `FFMPEG_BIN` / `FFPROBE_BIN` 覆盖；`mp4decrypt`（可选）通过 `MP4DECRYPT_BIN` 指定。
- 下载前建议暂停或关闭浏览器中的腾讯视频播放页，避免额外占用 SVIP 同时播放设备名额；脚本内部已禁用系统 HTTP 代理（`trust_env=False` / `ProxyHandler({})`）。

## 4. 批量、筛选与断点续传

1. **`album` 一键整部下载**：
   - 先调用 `qq_series.enumerate_album()` 枚举全部 `video_ids` 并筛选，将清单保存为 `<输出目录>\episodes.json`，随后按集串行下载。
   - 如需自定义子目录分类，可先用 `qq_series.py` 生成 `episodes.json`，为条目添加 `"subdir": "子目录名"` 字段，再用 `qq_batch.py list` 执行。
2. **断点续传**：
   - **重跑完全相同的命令即可**。已通过 `ffprobe` 校验的成片自动 `[跳过]`；本地 SSD 缓存中已完成的分片（长度与 `0x47` TS 同步字节吻合）自动跳过；`token` 过期重跑自动刷新 `getvinfo`。
3. **编码选择（H.264 / H.265）**：
   - 默认请求 **H.264/AVC**（`hevclv=0`），兼容性最好，且不会因为片源无 H.265 而跳过。
   - 若用户明确要 H.265/HEVC，可追加 `--hevc`（优先请求 H.265，无则兼容 H.264）或 `--require-hevc`（严格校验 H.265，非 HEVC 立即跳过）。
   - **判定优先级**：`qq_dl.build_tasks()` 先判受保护分发（抛 `ProtectedStream`）再做 HEVC 校验，避免受保护 H.264 流在 `--require-hevc` 下被误判。
4. **受保护分发断点续传**：分片落在 `%LOCALAPPDATA%\qq_dl_cache\protected_<vid>\<track>\NNNN.mp4`（track 可为 `video` / `audio` / `audio2` / `subtitle` 等任意轨），按 `manifest.items[].expect` 长度判定完成；重跑 `qq_protected.py` 或同一条 `qq_batch.py` 命令即可跳过已完成分片。`--variant` / `--audio` / `--subtitle` / `--all-audio` 可指定变体与辅轨，`--key` / `--license-url` / `--pssh` / `--wvd` 可指定参数来源与授权端点。

## 5. 验收与汇报

`qq_batch.py` 每集自动执行 `ffprobe` 校验：存在视频与音频流、`width >= 1280`（按 `defn` 调整）、仅传 `--require-hevc` 时强制 `codec_name == "hevc"`、时长与预期偏差 `< 5%`、文件 `> 1 MiB`，通过后才清理该集本地 SSD 缓存。
标准化封装分支用 `require_hevc=False` 验收（产物为 H.264/AVC + AAC），`qq_decrypt.py` 另做 `manifest.duration` 比对 + 前 10 秒解码抽检，并按 `qq_drm.classify` 的模式/容器/系统/轨数动态调整验收判据（允许单视频轨、多音轨、字幕轨）。

向用户汇报：成片目录与路径、分辨率 / 编码 / 时长 / 体积、成功与跳过/失败数、磁盘剩余空间与续跑命令。

## 6. 目录索引

| 文件 | 用途 |
|---|---|
| `SKILL.md` | 本通用执行手册 |
| `qq_batch.py` | 通用入口：`url` / `vid` / `list` / `album` 调度、校验、清理；受保护分发参数透传 |
| `qq_dl.py` | v3 Async HTTP/2 下载引擎（`fast` / `h2_burst` 自动切换）与 `ffmpeg` 封装；受保护分发抛 `ProtectedStream` |
| `qq_drm.py` | **通用能力层**：HLS master/media 全特性解析、DRM 信号分类、PSSH/KID 提取、密钥来源、封装策略、内置 CENC/CBCS 解封装、验收 |
| `qq_protected.py` | **第 8 节入口**：任意 vid / 任意 m3u8 的播放列表解析、manifest 生成、32 并发分片落盘，并调用 `qq_decrypt.py` |
| `qq_decrypt.py` | 多来源媒体参数解析 → 任意轨拼接 → 多策略标准化封装与自动降级 → 验收 |
| `qq_drm_selftest.py` | 离线能力矩阵自检（62 项，不联网、不读凭据） |
| `cdm/device.wvd` | 用户自备客户端设备凭据（`qq_decrypt.py` 默认读取此路径，也可由 `QQ_WVD_FILE` 或 `--wvd` 覆盖；不纳入仓库） |
| `qq_getvinfo.py` | 会员态 `getvinfo` + cKey 签名 + `video_guid` 复用 + VIP/格式探测 |
| `qq_series.py` | 通用专辑 `video_ids` 枚举与关键词/栏目筛选 |
| `qq_vinfo.py` | `vinfo_proxy` 请求封装（获取 `coverInfo`） |
| `startup_config.json` | 播放器版本请求配置 |
| `cookie.txt.example` | Cookie 文件格式示例 |
| `references/flow-and-signing.md` | 协议链路、cKey 签名、HTTP/2 突发原理、封装链路与无损合并 |
| `references/ruled-out-paths.md` | 已实测排除的无效路径 |
| `references/troubleshooting.md` | 常见错误排查表 |
| `references/标准化封装方法.md` | **第 8 节完整规范**：原理、fMP4 box 树、隐式 IV、端到端命令、排错矩阵、错误码速查 |
| `references/DRM支持矩阵.md` | **能力矩阵**：支持场景、策略与降级顺序、参数全表、manifest 结构、已知边界、自检结论 |

## 7. 操作纪律

- 真实 `cookie.txt` 与设备凭据 `.wvd` 均由用户在本机自行准备，不纳入仓库版本控制；只从本机路径读取，禁止写入文档、日志或对外输出。
- 严禁随机生成 `guid` 或双平台并发重试，必须固定复用 `cookie.txt` 中的 `video_guid`（防 `em=94` 设备超限）。
- 遇到 `em=94` / `em=93` / `Cookie 已失效` 立即中止，不死循环重试。
- `<wvd>` 与 `<src>/content_keys.json` 属本机设备凭据与媒体参数缓存：只在本机读取，禁止写入文档、日志或对外输出；`qq_decrypt.py` 打印命令时会把 `-decryption_key` / `--key` 的值遮蔽。
- 标准化封装只处理本机已有/已落盘的媒体文件，不改动服务端、不改写内容保护机制；产物与既有 HEVC 成片用不同文件名，互不覆盖。
- FairPlay / PlayReady 授权端点未内置实现，涉及这两类系统时须由用户提供 `--key KID:KEY` 或 `--license-url` 并按需指定 `--wrapper`；能力边界详见 `references/DRM支持矩阵.md` 第 6 节。

## 8. 受保护分发与 DRM 通用支持

完整规范见 `references/标准化封装方法.md`（fMP4 box 树、隐式 IV、实测排错矩阵）与
`references/DRM支持矩阵.md`（能力矩阵、策略降级、参数全表、已知边界）。本节是可直接执行的操作摘要。

### 8.1 何时进入本节

`getvinfo` 的 `vl.vi[0].ul.m3u8` 是 master 播放列表，或任意播放列表中出现
`#EXT-X-KEY` / `#EXT-X-SESSION-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` /
`KEYID=0x` / `skd://` / `data:...base64` / DRM system UUID，或 `getvinfo` 返回 `ckc`。
`qq_dl.build_tasks()` 用 `qq_drm.is_protected()` 判定并抛 `ProtectedStream`，
`qq_batch.py` 自动转本节流程；`url` / `vid` / `list` / `album` 四个子命令都适用。
判定优先于 HEVC 校验，避免受保护 H.264 流被误判为「非 H.265」跳过。

覆盖：AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / SAMPLE-AES-CBC、Widevine / FairPlay /
PlayReady / ClearKey KEYFORMAT、fMP4 与 TS、master 多变体与多音轨/字幕轨、
key rotation、`#EXT-X-BYTERANGE`、`#EXT-X-DISCONTINUITY`、多 PSSH / 多 KID、明文流。

### 8.2 自动分支（推荐，无需人工干预）

```powershell
cd "<skill-dir>"
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "<输出目录>"
```
`download_one()` 捕获 `ProtectedStream` → `qq_protected.run_pipeline(vid, cid, out=final, defn, **OPTS)`
→ `verify(..., require_hevc=False)` → 返回 `ok` 并清理临时缓存；状态统一写入本地 SSD 缓存的 `batch_state.json`（不写入输出目录）。
`--variant` / `--audio` / `--subtitle` / `--all-audio` / `--key` / `--license-url` / `--pssh` /
`--wvd` / `--wrapper` / `--strategy` 等参数由 `OPTS` 自动透传。

### 8.3 手动分步命令

```powershell
cd "<skill-dir>"

# A. 任意 vid 全链路（落盘 + 封装），分片默认进 %LOCALAPPDATA%\qq_dl_cache\protected_<vid>
py -3 -u qq_protected.py --vid <VID> [--cid <CID>] --out "<成片绝对路径>"

# B. 任意本地/远端 m3u8（绕开 getvinfo，覆盖非腾讯 HLS）
py -3 -u qq_protected.py --m3u8 "<m3u8路径或URL>" --out "<成片绝对路径>"
py -3 -u qq_batch.py vid placeholder --m3u8 "<m3u8>" --out "<成片路径>"

# C. master 多变体 / 指定音轨 / 字幕轨
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle 中文 --out "<成片>"
py -3 -u qq_protected.py --vid <VID> --variant hevc --all-audio --out "<成片>"

# D. 只生成 manifest.json 与本地播放列表（不下载、不封装）
py -3 -u qq_protected.py --vid <VID> --plan-only

# E. 只落盘分片，之后自行封装
py -3 -u qq_protected.py --vid <VID> --download-only

# F. 复用已有分片目录（有 content_keys.json 时完全离线）
py -3 -u qq_protected.py --src "<分片目录>" --out "<成片绝对路径>"
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片绝对路径>" [--wvd <设备凭据.wvd>] [--keys <content_keys.json>]

# G. 显式媒体参数 / 自定义授权端点 / 强制策略
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片>" --key <KID>:<KEY>
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片>" --license-url "<端点>" --wrapper json_challenge
py -3 -u qq_decrypt.py --src "<分片目录>" --out "<成片>" --strategy mp4decrypt

# H. 离线能力矩阵自检
py -3 -u qq_drm_selftest.py
```

`qq_protected.py` 参数：`--vid` / `--cid` / `--m3u8` / `--out` / `--src` / `--defn`（默认 `best`）/
`--hevc` / `--h264` / `--variant` / `--audio` / `--subtitle` / `--all-audio` / `--allow-clear` /
`--wvd`（可重复）/ `--key`（可重复）/ `--pssh`（可重复）/ `--license-url` / `--wrapper` /
`--privacy-mode` / `--service-cert` / `--strategy` / `--plan-only` / `--download-only` / `--keep-tmp`。
`qq_decrypt.py` 参数：`--src`（必需）/ `--out` / `--wvd`（默认同级 `cdm/device.wvd`，支持 `QQ_WVD_FILE`）/
`--keys`（默认 `<src>/content_keys.json`）/ `--key` / `--pssh` / `--license-url` / `--wrapper` /
`--privacy-mode` / `--service-cert` / `--strategy` / `--tmp` / `--keep-tmp` / `--no-decode-check`。

### 8.4 链路与关键实现

1. `qq_protected.build_manifest()`：`q.getvinfo(defn)` 或 `--m3u8` → `qq_drm.parse_master()`
   提取全部变体与 `#EXT-X-MEDIA` 辅轨 → `choose_variant()` / `choose_rendition()` 选轨 →
   `parse_media()` 按 `#EXT-X-MAP`、`index=N`、`brs/bre`、`#EXT-X-BYTERANGE`、
   key rotation 生成 `items` → 写 `<src>/manifest.json`、`keys_timeline.json` 与每轨 `playlist_local.m3u8`
   （AES-128 的远端 key 会落盘为 `key_NN.bin` 并改写 URI）。
2. `download_shards()`：32 并发 `httpx.AsyncClient(http2=True, trust_env=False)` 原样落盘到
   `<src>/<track>/NNNN.<ext>`，支持 Range 请求、备用 CDN 轮换、本地分片复制，
   按 `expect` 校验长度，`progress.json` 记录进度，失败可重跑续传。
3. `qq_drm.classify()`：从 `tracks[].key` / `items[].key` / `session_keys` 反推
   `mode`（clear / aes128 / cenc / cbcs）、`container`（fmp4 / ts）、`systems`、`kids`、`psshs`；
   `choose_strategy()` 选定封装策略并给出降级链。
4. `qq_decrypt.resolve_keys()`：按 **显式 `--key` > `manifest.explicit_keys` > `content_keys.json` 缓存 >
   Widevine 在线授权** 汇总 KID→key。授权请求由 `qq_drm.widevine_keys()` 完成，支持多 PSSH
   （只有 KID 时用 `PSSH.new` 构造）、多 `.wvd` 轮换、`STREAMING`、隐私模式 + 服务证书、
   四种请求体封装、`{code,ckc}` / 裸 license / 多字段 JSON 响应；失败自动刷新 `getvinfo` 取新 `ckc`。
   已有缓存或 `--key` 时全流程完全离线。
5. `concat_tracks()`：按 `manifest.items` 顺序、按 `track` 分组拼接任意轨为 `<tmp>/<track>_enc.<ext>`。
6. `run_strategy()`：`ffmpeg_key`（`-decryption_key`，隐式/显式 CENC）、`mp4decrypt`、`builtin`
   （内置 cenc/cbcs 解封装，处理 `tenc`/`schm`/`senc`/`uuid-senc`/`saiz`/`saio`/`trun`/`tfhd`）、
   `ffmpeg_hls`（本地 playlist + 本地 key 文件）、`clear_copy`；首选失败按降级链自动重试。

腾讯这批分片是**隐式 CENC AES-CTR**（`schm=cenc`、`tenc` 的 IV 长度 8、无 `senc` 箱），
`ffmpeg -decryption_key` 原生支持，双输入一次完成标准化与无损合并：

```bash
ffmpeg -hide_banner -v warning -y \
  -decryption_key <视频key> -i video_enc.mp4 \
  -decryption_key <音频key> -i audio_enc.mp4 \
  -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart "<成片路径>"
```
不需要 `mp4decrypt` / Bento4，也不需要自行实现 CENC 解封装；`-c copy` 不重编码，
临时拼接文件默认在验收后清理。其它保护方式按 8.6 的策略表走不同命令。

### 8.5 验收

`qq_decrypt.py` 自动做：`qq_drm.classify` 分类打印、ffprobe 比对 `format.duration` 与
`manifest.duration`（偏差 `< 5%`）、`width >= 1280`（按 `defn` 调整）、视频/音轨/字幕齐备、
体积 `> 1 MiB`；再抽样解码前 10 秒。手动复检与多点抽检：

```powershell
ffprobe -v error -show_entries "stream=codec_name,codec_type,width,height:format=duration,size" -of json "<成片路径>"
foreach ($T in 600,2000,3500,4440) { ffmpeg -v error -ss $T -i "<成片路径>" -t 5 -f null - }
```
实例基准：899 片 / 1021 MiB → H.264 1920×1080 + AAC、4459.33 s（`manifest.duration` 4459.32 s）、1019.9 MiB。
离线自检 `qq_drm_selftest.py` 覆盖 62 项能力点，含合成 cenc/cbcs fMP4 内置解封装还原。

### 8.6 策略优先级与降级

| 保护方式 / 容器 | 首选 | 降级 |
|---|---|---|
| 明文 | `clear_copy` | — |
| AES-128 | `ffmpeg_hls` | `clear_copy` |
| cenc（SAMPLE-AES-CTR）/ fMP4 | `ffmpeg_key` | `mp4decrypt`（若可用）→ `builtin` |
| cbcs（SAMPLE-AES）/ fMP4 | `mp4decrypt`（若可用），否则 `ffmpeg_key` | `builtin` |
| SAMPLE-AES / TS | `builtin`（显式 senc 时） | — |
| 单文件 CENC MP4 / PIFF | `mp4decrypt` 或 `builtin` | `ffmpeg_key` |

`--strategy` 强制指定可跳过自动降级。内置解封装支持 AES-CTR / AES-CBC / pattern encryption /
subsample / 常量 IV，但**不处理隐式 IV**（腾讯 fMP4 交给 `ffmpeg_key`）。
FairPlay / PlayReady 授权未内置，需 `--key` 或 `--license-url` 配合 `--wrapper`。

### 8.7 现象速查

| 现象 | 处理 |
|---|---|
| `Cookie 已失效或非 VIP 态 (login=-2)` | 重新导出 Netscape `cookie.txt`（含 `v_vusession` + `video_guid`）；已有 `<src>/content_keys.json` 或 `--key` 时可完全离线完成封装 |
| `code=-1005` | 设备凭据校验未通过，换有效 `.wvd`（`--wvd` 可给目录轮换）；不要改请求体封装 |
| `em=94` / `ret=5001` | 账号同时播放设备超限，移除多余设备后重跑 |
| `getvinfo 未返回 ckc` | 登录态或 `ckc` 授权地址缺失，检查 Cookie 与 `defn`；也可直接 `--license-url` |
| `缺少对应 KID 的媒体参数` | 授权响应的 KID 与 `tracks[].key` 的 `KEYID` 不匹配；清掉 `content_keys.json` 重取，或 `--key KID:KEY` 显式注入 |
| `没有可用的 PSSH 或 KID` | 补 `--pssh <base64>` 或 `--key`；只有 KID 时脚本会自动构造 Widevine PSSH |
| `主播放列表未解析出视频/音频子播放列表` | 该 master 结构非标准；用 `--m3u8` 直接给子列表，或 `--variant` / `--audio` 指定 |
| `分片长度不符` / `分片下载失败` | `token` 过期或分片损坏，重跑 `qq_protected.py` 断点续传 |
| `内置解封装未找到显式 IV（senc）信息` | 该流为隐式 IV，改 `--strategy ffmpeg_key` |
| `全部封装策略失败` | 查看各策略错误信息；确认参数、KID 对齐、容器与分片顺序 |
| 解码报 `Invalid NAL unit` / 花屏 | 参数与 KID 对错位、分片顺序错或拼接不完整，检查 `content_keys.json` 与 `manifest.items` |
