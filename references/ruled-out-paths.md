# 已实测排除的路径（异常排查参考，主流程不要重试）

主流程见 `../SKILL.md`。本文件记录已实测证实无效或负优化的路径，避免重复试验。

## 1. 无效路径汇总

| 尝试 | 实测结果 |
|---|---|
| `yt-dlp` / `Parabolic` / `FetchV` 直接下载 | 仅拿到低清 300s 试看（Cookie 域匹配 + 提取器兼容问题） |
| 把 cookie 域改 `.qq.com` 交给 `yt-dlp` | 无效 |
| 每次请求随机生成 `guid` 或双端并发重试 | 快速占满 SVIP 同时播放设备名额，触发 `em=94` |
| `platform=10902` | 报错 `em=93`（账号风控提示），**禁用** |
| `platform=10101` / `330201` / `4830201` | 报错 `em=69` / `em=80`（地区版权或文件错误） |
| `platform=10901` 配合 `sphttps=0` / `sphls=1` / `dtype=1,2` / `drm=0` / `sdtfrom` | 一律落入 `LEGO_LMT` 920 B/s 限速 |
| `platform=10801` / `10201` / 老接口 `vv.video.qq.com/getinfo` | 同样 ~920 B/s 限速 |
| `platform=11` | 返回 HTTP 80 + H.264，且偶发卡死，不如 `4100201` 稳定 |
| `curl_cffi` 伪装 Chrome 131 TLS/H2 指纹 | 在 `10901` 下仍在 `8,183 B` 卡死，非 TLS 指纹触发 |
| 去掉 `brs` / `bre` 取物理 ts，或扩大 `bre` 跨段请求 | `403 (yunzhou_p3)`，`token` 与 `brs`/`bre` 强绑定 |
| 在 `h2_burst` 下把块大小设为 `8192 B` 或 `32 KiB` | `8192 B` 越过 `8100 B` 突发窗口，单请求从 `0.036s` 暴跌至 `7.06s` |
| 用 `urllib` 640 线程把上万 `.bin` 块直接写到 exFAT U 盘 | TLS 握手与 U 盘碎文件 I/O 开销极大，仅 ~550 KiB/s |
| 走系统代理跑高并发 | 并发连接被压到 ~255，速度大幅下降；必须 `trust_env=False` / `ProxyHandler({})` |

## 2. 正确解法（已内置于 `qq_dl.py` v3）

1. **固定 `video_guid` + `platform=4100201` + `sphttps=1` + 24 并发整段 HTTP/2**：绕开滴水限速，实测 **20–44 MiB/s**。
2. **兜底 `h2_burst`（8 条 H2 连接 × 256 流 × `8000 B`）**：即使落入 `LEGO_LMT` 也能利用首包突发跑 **3.8–4.85 MiB/s**。
3. **本机 SSD 缓存 + 无 `+faststart` 封装**：消除 U 盘碎文件与二次全片拷贝。

## 3. 标准化封装链路已排除路径（见 `../SKILL.md` 第 8 节）

| 尝试 | 实测结果 |
|---|---|
| 用不同 `drm` 参数组合请求 `getvinfo`，期望得到可直接封装的分发格式 | 不存在直接获取无保护分发的参数组合；`fhd` 下仍只下发 master m3u8 + fMP4 |
| 本地构造的测试设备标识（自生成 RSA + `DrmCertificate`，浏览器 CDM 指纹）+ 标准请求 | 服务端恒定 `code=-1005`（设备凭据校验未通过），与内容标识无关 |
| 枚举请求体封装（原始二进制 / JSON / base64 / 文本）、PSSH 内容标识变体、服务证书与隐私模式 | `code` 无差异，问题始终在设备凭据，**不要改请求体封装** |
| 复用本机浏览器组件中的设备凭据 | 组件未提供可直接使用的凭据导出路径，改用可用的 `.wvd` |
| 取得参数后自行实现 AES-CTR / 穷举 IV 派生组合 | 隐式 IV 由分片时序派生，穷举无稳定解；`ffmpeg -decryption_key` 原生支持该模式 |
| 对腾讯 fMP4 用 `mp4decrypt` / Bento4 / 自行实现 CENC 解封装 | 该形态不需要；双输入 `ffmpeg -c copy` 一次完成标准化与无损合并 |
| （扩展后）显式 `senc` / cbcs / 单文件 CENC PIFF 场景 | 不再一律排除：`qq_drm.decrypt_fragmented_mp4` 提供内置解封装回退，`mp4decrypt` 可用时优先；仅「隐式 IV」仍必须交给 `ffmpeg_key` |
