# 取流链路、签名与 v3 HTTP/2 加速原理

主流程见 `../SKILL.md`。本文件记录协议细节与实测调优结论。

## 1. 为什么必须走会员态 `getvinfo`

常规工具（如 yt-dlp `vqq:video`）请求 `h5vv6.video.qq.com/getvinfo` 时，`.v.qq.com` 域的会员 cookie 不会发往 `h5vv6.video.qq.com`，服务端按游客处理（`login <= 0`、`preview=300`，仅返回低分辨率 5 分钟试看）。

- **会员态生效的关键**：把 cookie 文件全部字段拼成一个 `Cookie` 头发送，**不做域匹配**。
- **有效标志**：`login > 0`（通常为 `1` 或 `3`）、`em == 0`、`fl.fi` 含 `fhd`（1920×1080）、完整播放列表时长与 `vi.td` 一致。

## 2. `vinfo_proxy` 与 `getvinfo`

1. `POST https://vd6.l.qq.com/vinfo_proxy`（`qq_vinfo.py`）：把整个 `document.cookie` 放进 body 的 `vqqcookie` 字段，用于获取专辑 `data.coverInfo`（`cid` / `title` / `video_ids`）及单条 `videoInfo`（标题、时长、栏目分类）。
2. `GET https://h5vv6.video.qq.com/getvinfo`（`qq_getvinfo.py`）：
   - **cKey 签名**：`AES-CBC` 加密 payload，密钥/IV 为 `KEY`/`IV`；明文空格填充到 16 倍数，密文大写 hex。
   - **设备指纹 `guid`**：**必须固定复用 `cookie.txt` 中的 `video_guid`**（`get_device_guid()`），严禁随机生成 16 位 `guid` 或双端重试，否则每个新 `guid` 都会消耗 SVIP 同时播放设备名额，很快触发 `em=94`（「同时播放设备已超限」）。
   - **平台参数 `platform`**：默认 **`4100201`**（可通过环境变量 `QQ_PLATFORM` 覆盖为 `10901`），调度到 `omexts.tc.qq.com` / `*.v.smtcdns.com`，可绕开 `920 B/s` 滴水限速，24 并发 HTTP/2 整段下载达 **20–44 MiB/s**。
   - **关键参数**：`vid cid cKey encryptVer=8.1 sphls=2 dtype=3 defn=fhd appVer=3.5.57 otype=json sphttps=1 hevclv=28 drm=40`。

## 3. 分片结构与两种传输模式

无 DRM 保护的 TS 流按约 12 秒用 `brs` / `bre` 做字节区间切片：
```
...ts?index=0&start=0&end=12040&brs=0&bre=4860175&ver=4&token=...
```
- **直出节点优先**：优先使用直出 `200/206` 的节点，把常先返回 `302` 的 `apdcdn` 放在重试末尾。
- **模式自动切换**：开下前用双节点测试首段前 64 KiB（`timeout=5s`，耗时 `< 4.5s` 为通畅）：
  - **`fast` 模式**：24 并发 HTTP/2 整段下载（通常 15–44 MiB/s）。
  - **`h2_burst` 兜底模式**：当命中 `Server: LEGO_LMT` 920 B/s 限速网关时，利用其 HTTP/2 单流前 `≤ 8,100 B` 无延迟突发窗口（超过 `8,191 B` 会休眠 7 秒），采用 **`8` 条 H2 连接 × `256` 并发流 × `H2_CHUNK = 8000 B`** 在内存中拼完整段后再原子写盘，可达 **3.8–4.85 MiB/s**。

## 4. 编码校验与分发分支

- 若启用默认 H.265 要求且 `vi.hevc == 0`（仅 H.264），立即跳过（传 `--allow-h264` 可放开）。
- `qq_dl.build_tasks()` 用 `qq_drm.is_protected()`（master / `#EXT-X-KEY` / `#EXT-X-SESSION-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` / `KEYID=0x` / `skd://` / `data:...base64` / DRM system UUID）与 `getvinfo` 层的 `ckc` / `drm` / `encrypt` / `drm_type` 字段判定，命中即抛 `ProtectedStream`，`qq_batch.py` 自动转第 6 节通用链路。**该判定必须早于 HEVC 校验**：受保护分发通常只下发 H.264，顺序颠倒会误判为「非 H.265」而漏掉后续流程。

## 5. 本地 SSD 缓存与无损合并

1. 临时分片与 `ffmpeg` 封装全部落在本地 SSD（`%LOCALAPPDATA%\qq_dl_cache\...`），避免直接在 U 盘随机写或二次拷贝。
2. 合并命令：
```bash
ffmpeg -y -hide_banner -loglevel warning -fflags +genpts -f concat -safe 0 -i concat.txt \
  -c copy -bsf:a aac_adtstoasc _mux_tmp.mp4
```
去掉 `-movflags +faststart` 避免对整部 MP4 二次搬移重写；`ffprobe` 通过后原子移动/替换到最终目标路径。

## 6. 受保护分发的标准化封装链路（`SKILL.md` 第 8 节）

`getvinfo` 下发 master m3u8（视频 `#EXT-X-STREAM-INF` + 音频 `#EXT-X-MEDIA:TYPE=AUDIO`）时，分发形态是 **fMP4 + `#EXT-X-KEY:METHOD=SAMPLE-AES-CTR`**，与第 3 节的 TS 字节区间切片完全不同：

1. `qq_protected.py` 解析两条子播放列表，`#EXT-X-MAP` 是 init 片（`moov` 含 `sinf/schi/tenc`），其后每片是 `moof+mdat`；按 `index` 编号原样落盘并生成 `manifest.json`。
2. `qq_decrypt.py` 用 `vi.ckc` 的播放授权地址与 `Device.load(.wvd)` 生成标准请求，解析响应得到两条轨道的 KID→key（KID 与 `KEYID=0x...` 对应），缓存到 `<src>/content_keys.json`。
3. 这批分片是**隐式 CENC AES-CTR**（`tenc` 的 IV 长度 8、无 `senc` 箱，IV 由分片时序派生），`ffmpeg -decryption_key` 原生支持：
```bash
ffmpeg -y -decryption_key <视频key> -i video_enc.mp4 \
       -decryption_key <音频key> -i audio_enc.mp4 \
       -map 0:v:0 -map 1:a:0 -c copy -movflags +faststart "<成片>"
```
4. `ffprobe` 比对 `manifest.duration` + 前 10 秒解码抽检；临时拼接文件验收后清理。

完整原理（fMP4 box 树、隐式 IV、PSSH/授权协议数据流）与实测排错矩阵见 `references/标准化封装方法.md`。

## 7. 通用能力层（扩展后）

`qq_drm.py` 把上述腾讯专有形态抽象成通用 HLS / DRM 能力：

| 层 | 能力 |
|---|---|
| 解析 | `parse_master`（多变体 + AUDIO/VIDEO/SUBTITLES/CLOSED-CAPTIONS + SESSION-KEY）、`choose_variant` / `choose_rendition`、`parse_media`（MAP / BYTERANGE / key rotation / DISCONTINUITY / 相对与本地 URL） |
| 分类 | `parse_key_line` 判 `method` 与 `KEYFORMAT` → `system`；`classify` 汇总 `mode`（clear/aes128/cenc/cbcs）、`container`、`systems`、`kids`、`psshs` |
| 参数 | `parse_key_specs` / `load_key_cache` / `save_key_cache` / `fetch_aes128_key` / `widevine_keys`（多 PSSH、多 `.wvd`、隐私模式、服务证书、四种请求体封装、多种授权响应） |
| 封装 | `choose_strategy` + 自动降级；内置 `decrypt_fragmented_mp4` 解析 `tenc`/`schm`/`senc`/`uuid-senc`/`saiz`/`saio`/`trun`/`tfhd`，支持 cenc AES-CTR、cbcs AES-CBC、pattern encryption、subsample、常量 IV |
| 验收 | `ffprobe_verify` / `decode_spot_check` / `atomic_move` |

`manifest.json` 新增 `mode` / `container` / `systems` / `kids` / `psshs` / `license_url` /
`session_keys` / `keys_timeline` / `track` 等字段，旧格式完全兼容（`classify` 从
`tracks[].key` 反推分类，`concat_tracks` 用 `it["kind"]` 分组）。
能力矩阵、策略降级顺序与已知边界见 `references/DRM支持矩阵.md`；离线自检 `qq_drm_selftest.py` 共 62 项。
