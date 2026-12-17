# 现象 → 处理对照表

主流程见 `../SKILL.md`。报错处理后**重跑同一条命令**即可断点续传。

| 现象 | 处理 |
|---|---|
| `未找到 Cookie 文件` / `login <= 0` / `仅试看片段` | Cookie 缺失、过期或非会员。在浏览器登录 VIP 后导出 Netscape `cookies.txt` → 放本目录 `cookie.txt`（或设 `QQ_COOKIE_FILE`）；先跑 `python qq_getvinfo.py probe "<URL>"` 自检通过再下 |
| `em=94` / `ret=5001` /「同时播放设备已超限」 | SVIP 同时播放设备占满。在微信/手机腾讯视频「设备管理」移除多余设备（或等待约 10 分钟自动超时），暂停浏览器播放页后再续跑；确认未随机改写 `video_guid` |
| `em=93`（账号限制播放） | 立即停用异常 `platform`（如禁用 `10902`），等待恢复并在浏览器确认播放正常 |
| `当前视频流为非 H.265/HEVC (hevc=0)` | 该视频目前只下发了 H.264/AVC 流；若接受 H.264 可在 `qq_batch.py` 追加 `--allow-h264` |
| 主播放列表为 master / 子列表带 `#EXT-X-KEY` / `SAMPLE-AES*` / `#EXT-X-MAP` / `KEYFORMAT` / `ckc` | 受保护分发：`qq_drm.is_protected()` 判定 → `qq_dl.build_tasks()` 抛 `ProtectedStream` → `qq_batch.py` 自动转 `qq_protected.py` → `qq_decrypt.py` 多策略标准化封装；支持 AES-128 / cenc / cbcs / Widevine / FairPlay / PlayReady / 多变体多轨，详见 `../SKILL.md` 第 8 节与 `DRM支持矩阵.md` |
| `Cookie 已失效或非 VIP 态 (login=-2)` | 重新导出 Netscape `cookie.txt`（含 `v_vusession` + `video_guid`）；若 `<src>/content_keys.json` 已缓存，标准化封装可完全离线完成 |
| `code=-1005` | 设备凭据校验未通过，换有效 `.wvd`（`qq_decrypt.py --wvd`）；不要改请求体封装 |
| `getvinfo 未返回 ckc` | 登录态或播放授权地址缺失，检查 Cookie 与 `--defn` |
| `缺少对应 KID 的媒体参数` | 授权响应的 KID 与 `tracks[].key` 的 `KEYID` 不匹配，清掉 `<src>/content_keys.json` 重取，或 `--key KID:KEY` 显式注入 |
| `没有可用的 PSSH 或 KID` | 补 `--pssh <base64>` / `--key`；仅有 KID 时脚本会用 `PSSH.new` 构造 Widevine PSSH |
| `主播放列表未解析出视频/音频子播放列表` | master 结构非标准；用 `--m3u8` 直接给子列表，或 `--variant` / `--audio` 指定 |
| `内置解封装未找到显式 IV（senc）信息` | 该流为隐式 IV，改 `--strategy ffmpeg_key`；内置解封装只处理显式 `senc`/`saiz`/`saio` |
| `全部封装策略失败` | 查各策略错误；`--strategy` 强制指定，`MP4DECRYPT_BIN` 可指定外部 mp4decrypt |
| `分片长度不符` / `分片下载失败` | `token` 过期或分片损坏，重跑 `qq_protected.py` 断点续传（按 `manifest.items[].expect` 跳过已完成分片） |
| 解码报 `Invalid NAL unit` / 花屏 | 参数与 KID 对错位、分片顺序错或拼接不完整，检查 `content_keys.json` 与 `manifest.items` |
| `ModuleNotFoundError: httpx` / `pywidevine` | 用 `py -3` 跑，或 `py -3 -m pip install "httpx[http2]" pywidevine protobuf pycryptodome` |
| `ffmpeg 不是内部或外部命令` | 设 `FFMPEG_BIN` / `FFPROBE_BIN` 指向实际 exe，或安装 ffmpeg 到 PATH |
| 引擎显示 `mode=h2_burst` | 节点触发了 `LEGO_LMT` 限速并自动切换到 8KB HTTP/2 突发模式（保持 `H2_CHUNK=8000` 勿超过 8100） |
| `Errno 11004 getaddrinfo failed`（个别边缘节点） | 正常现象，引擎会自动切换下一个 CDN base 重试 |
| 分片大面积 403 | `token` 时效过期（数小时）。重跑同命令会重新拉取 `getvinfo` 刷新 URL，已下分片保留 |
| 本地 SSD 缓存空间不足 | 默认在 `%LOCALAPPDATA%\qq_dl_cache`，可设环境变量 `QQ_TMP_DIR=<其他本地盘路径>` |

## Cookie 自检标准输出

```
platform=4100201
login > 0 (通常为 1 或 3)
em=0
hevc=1 (若需 H.265)
fl.fi 含 fhd
播放列表时长 >= 0.85 * vi.td
```

## 验收复核

```powershell
ffprobe -v error -show_entries "format=duration,size:stream=codec_type,codec_name,width,height" -of json "<成片绝对路径>"
```

判据：`width >= 1280`（目标 `1920x1080`）、`video` 为 `hevc`、`audio` 为 `aac`、`duration` 与预期偏差 `< 5%`、文件 `> 1 MiB`。
标准化封装分支（`SKILL.md` 第 8 节）用 `require_hevc=False` 验收，产物 `video` 为 `h264`，额外比对 `manifest.duration` 并抽检前 10 秒解码。
