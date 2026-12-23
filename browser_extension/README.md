# Tencent Video Cookie Auto-Sync (Chrome / Edge MV3 Extension)

自动在后台监听并同步浏览器中的腾讯视频（`qq.com`）VIP Cookie 到本机 `cookie.txt`，**全程无需手动点击导出**。

- **安全机制**：仅通过 Chrome/Edge 原生 **Native Messaging** 在本机进程间通信，不走公网、不开启任何本地 HTTP 端口；仅在检测到完整登录态（`v_vusession` + `video_guid`）时原子写入。
- **双目标同步**：同时写入 `%LOCALAPPDATA%\qq_dl_cache\cookie.txt` 与工具目录 `cookie.txt`（若 U 盘暂未插入，会自动跳过并仅更新本地 SSD 缓存，`qq_getvinfo.py` 自动选用最新一份）。
- **自动触发**：浏览器启动、Cookie 更新（3 秒防抖）、以及每 15 分钟定时检查变化并自动同步。

## 3 步安装 / 3-Step Setup

1. **加载扩展（Load Unpacked Extension）**
   - 打开 Chrome `chrome://extensions/` 或 Edge `edge://extensions/`
   - 开启右上角 **开发者模式（Developer mode）**
   - 点击 **加载已解压的扩展程序（Load unpacked）**，选择本目录下的 `extension` 文件夹
2. **复制扩展 ID（Copy Extension ID）**
   - 点击扩展图标打开弹窗，点击 **复制 ID**（或直接在扩展卡片查看 `ID:`）
3. **注册 Native Messaging 宿主（Register Native Host，无需管理员权限）**
   ```powershell
   cd "<skill-dir>\browser_extension"
   powershell -ExecutionPolicy Bypass -File .\install_native_host.ps1 -ExtensionId "<你的扩展ID>"
   ```
   可选参数：`-Browser Chrome|Edge|Both`（默认 `Both`）、`-TargetCookiePath "<自定义cookie.txt路径>"`。

完成后即可保持正常使用腾讯视频；Cookie 刷新时会自动同步到本机，也可随时打开扩展弹窗查看状态或手动点 **立即同步**。

---

## English Quick Setup

1. Open `chrome://extensions/` or `edge://extensions/`, enable **Developer mode**, click **Load unpacked**, and select `browser_extension/extension`.
2. Copy the assigned **Extension ID** from the extension card or popup.
3. Run `install_native_host.ps1 -ExtensionId "<YOUR_EXT_ID>"` (HKCU only, no admin required).

The extension automatically syncs `qq.com` cookies via stdio Native Messaging to `%LOCALAPPDATA%\qq_dl_cache\cookie.txt` and `<skill-dir>\cookie.txt` whenever auth cookies change or every 15 minutes. No network ports are opened and raw cookie values are never logged or committed.
