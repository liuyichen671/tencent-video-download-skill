# 腾讯视频通用下载与标准化封装工具（v3 极速版 / Agent Skill）

> **简体中文** | [English](./README.en.md)

**主 Skill 说明见 [`SKILL.md`](./SKILL.md)。** 让 AI 下载任意腾讯视频链接或专辑时，可将本仓库安装为 Agent Skill（例如复制到 `~/.agents/skills/tencent-video-download/`），或直接把本仓库目录路径告诉 AI 并说明需求。

## 安装与环境准备

1. 安装 Python 依赖（建议 Python 3.10+）：

```bash
pip install -r requirements.txt
```

2. 确保 `ffmpeg` 与 `ffprobe` 已加入系统 `PATH`（或通过环境变量 `FFMPEG_BIN` / `FFPROBE_BIN` 指定可执行文件路径）。
3. 将已登录腾讯视频 VIP 的 Netscape 格式 Cookie 保存为本目录 `cookie.txt`（参考 [`cookie.txt.example`](./cookie.txt.example)，**切勿提交个人凭据**）。
4. 若需处理 Widevine 受保护分发（`SAMPLE-AES-CTR` / fMP4），请自行准备合法合规的客户端设备凭据 `.wvd` 文件放到 `cdm/device.wvd`（或通过 `--wvd` / `QQ_WVD_FILE` 指定；本仓库不包含任何 `.wvd` 凭据）。

## 常用命令

```powershell
cd "<skill-dir>"

# 1. 探测单集 VIP 状态、清晰度、编码（默认 best 最高画质 + H.264；加 --hevc 可切 H.265）
py -3 qq_getvinfo.py probe "https://v.qq.com/x/cover/<cid>/<vid>.html"

# 2. 下载单集（默认 best 自动最高画质 + H.264；可用 --defn 指定 uhd/fhd/shd/hd/sd，--hevc 优先 H.265）
py -3 -u qq_batch.py url "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "./downloads"

# 3. 自动枚举整部专辑并按关键词筛选后批量下载
py -3 -u qq_batch.py album "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "./downloads/<剧名>" --include "纯享" --exclude "预告,花絮"

# 4. 仅枚举筛选生成清单 JSON，再按清单批量下载
py -3 qq_series.py --url "https://v.qq.com/x/cover/<cid>/<vid>.html" --out "episodes.json" --category "正片"
py -3 -u qq_batch.py list "episodes.json" --out "./downloads/<剧名>"

# 5. 受保护分发（AES-128 / SAMPLE-AES / SAMPLE-AES-CTR / fMP4 / master）：qq_batch 自动分支
py -3 -u qq_batch.py vid <VID> --cid <CID> --out "./downloads/<剧名>"
py -3 -u qq_protected.py --vid <VID> [--cid <CID>] --out "./downloads/output.mp4"

# 6. 任意本地/远端 m3u8；选变体/音轨/字幕；显式参数或自定义授权端点
py -3 -u qq_protected.py --m3u8 "<m3u8>" --out "./downloads/output.mp4"
py -3 -u qq_protected.py --vid <VID> --variant 1080p --audio en --subtitle 中文 --out "./downloads/output.mp4"
py -3 -u qq_decrypt.py --src "<分片目录>" --out "./downloads/output.mp4" --key <KID>:<KEY>
py -3 -u qq_decrypt.py --src "<分片目录>" --out "./downloads/output.mp4" --license-url "<端点>" --wrapper json_challenge

# 7. 已有本机分片目录，只需标准化封装（有 content_keys.json 时完全离线）
py -3 -u qq_decrypt.py --src "<分片目录>" --out "./downloads/output.mp4"

# 8. 离线能力矩阵自检（62 项）
py -3 -u qq_drm_selftest.py
```

| 参考文档 | 内容 |
|---|---|
| `SKILL.md` | AI 完整执行手册 |
| `references/troubleshooting.md` | 常见报错排查（Cookie 失效、`em=94` 设备超限、标准化封装错误码等） |
| `references/flow-and-signing.md` | 取流接口、cKey 签名、`video_guid` 复用、HTTP/2 加速原理 |
| `references/ruled-out-paths.md` | 已实测排除的路径清单 |
| `references/标准化封装方法.md` | 受保护分发的完整规范（见 `SKILL.md` 第 8 节）：原理、端到端命令、排错矩阵 |
| `references/DRM支持矩阵.md` | 支持场景、策略降级、参数全表、manifest 结构、已知边界 |
| `qq_drm.py` / `qq_drm_selftest.py` | 通用 HLS/DRM 能力层与离线自检 |
| `cookie.txt.example` | Netscape 格式 Cookie 示例 |
| `browser_extension/` | Chrome/Edge 免点击自动同步 Cookie 扩展与 Native Messaging 宿主（见 `browser_extension/README.md`） |

## 性能与容错特性

- **多 HTTP/2 连接池 + 弱网自适应**：默认 `6 连接 × 48 并发` 并按延迟优选 CDN；若开下探速 `< 1.0 MiB/s` 自动降并发至 `4–6` 并放宽读取超时至 `90s`（可通过 `QQ_PROT_CONNS` / `QQ_PROT_WORKERS` / `QQ_PROT_TIMEOUT` / `QQ_FAST_CONNS` / `QQ_FAST_WORKERS` 覆盖）。
- **多集流水线并行**：`qq_batch.py` 批量下载多集时自动开启「下载 + 后台封装/拷贝」流水线（加 `--no-pipeline` 可关闭）。
- **默认无 `+faststart` 重写**：`qq_decrypt.py` 默认跳过 `-movflags +faststart` 省去整片二次搬移（按需加 `--faststart`）。

## 声明与协议

- 本项目以 [MIT License](./LICENSE) 开源，仅供个人学习、技术研究与合法拥有的本地媒体兼容性归档使用；请遵守相关平台服务条款与版权法律法规。
- 仓库不包含任何真实账号 `cookie.txt` 或设备凭据 `.wvd` 文件，所有凭据均需由用户在本机自行准备且严禁对外分发。
