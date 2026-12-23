const HOST_NAME = "com.qqdl.cookie_sync";
const ALARM_NAME = "qqdl_periodic_cookie_sync";
const KEY_COOKIES = new Set([
  "v_vusession",
  "video_guid",
  "v_vuserid",
  "main_login",
  "v_main_login",
  "qq_domain_video_guid_verify",
]);

let debounceTimer = null;

function toNetscape(cookies) {
  const lines = [
    "# Netscape HTTP Cookie File",
    "# Generated automatically by Tencent Video Cookie Auto-Sync",
  ];
  for (const c of cookies) {
    const domain = c.domain || "";
    const includeSub = domain.startsWith(".") ? "TRUE" : "FALSE";
    const path = c.path || "/";
    const secure = c.secure ? "TRUE" : "FALSE";
    const expiry = c.expirationDate ? Math.floor(c.expirationDate) : 0;
    const name = c.name || "";
    const value = c.value || "";
    if (!name) continue;
    lines.push([domain, includeSub, path, secure, expiry, name, value].join("\t"));
  }
  return lines.join("\n") + "\n";
}

async function fnv1aHash(str) {
  let hash = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    hash ^= str.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}

async function getConfig() {
  const data = await chrome.storage.local.get({ autoSync: true, lastHash: "" });
  return data;
}

async function saveStatus(patch) {
  await chrome.storage.local.set(patch);
}

async function syncCookies(reason = "auto", force = false) {
  const cfg = await getConfig();
  if (!force && !cfg.autoSync) {
    return { ok: false, skipped: true, reason: "autoSync disabled" };
  }

  let cookies;
  try {
    cookies = await chrome.cookies.getAll({ domain: "qq.com" });
  } catch (err) {
    const msg = `读取 Cookie 失败: ${err?.message || err}`;
    await saveStatus({ status: "error", lastError: msg, lastAttemptTime: Date.now() });
    return { ok: false, error: msg };
  }

  const names = new Set(cookies.map((c) => c.name));
  const hasSession = names.has("v_vusession");
  const hasGuid = names.has("video_guid") || names.has("qq_domain_video_guid_verify");

  if (!hasSession || !hasGuid) {
    const missing = [];
    if (!hasSession) missing.push("v_vusession");
    if (!hasGuid) missing.push("video_guid");
    const msg = `未检测到完整登录态（缺少 ${missing.join(", ")}），请先在浏览器登录腾讯视频 VIP`;
    await saveStatus({
      status: "waiting_login",
      lastError: msg,
      cookieCount: cookies.length,
      lastAttemptTime: Date.now(),
    });
    return { ok: false, error: msg };
  }

  const netscape = toNetscape(cookies);
  const hash = await fnv1aHash(netscape);
  if (!force && hash === cfg.lastHash) {
    await saveStatus({ lastAttemptTime: Date.now() });
    return { ok: true, skipped: true, cookieCount: cookies.length };
  }

  return new Promise((resolve) => {
    chrome.runtime.sendNativeMessage(
      HOST_NAME,
      {
        action: "sync",
        reason,
        netscape,
        cookie_count: cookies.length,
      },
      async (resp) => {
        if (chrome.runtime.lastError) {
          const msg = `Native Host 连接失败: ${chrome.runtime.lastError.message}`;
          await saveStatus({
            status: "host_error",
            lastError: msg,
            lastAttemptTime: Date.now(),
          });
          resolve({ ok: false, error: msg });
          return;
        }
        if (!resp || !resp.ok) {
          const msg = resp?.error || "宿主写入失败";
          await saveStatus({
            status: "error",
            lastError: msg,
            lastAttemptTime: Date.now(),
          });
          resolve({ ok: false, error: msg });
          return;
        }
        await saveStatus({
          status: "synced",
          lastError: "",
          lastHash: hash,
          lastSyncTime: Date.now(),
          lastAttemptTime: Date.now(),
          cookieCount: resp.cookie_count ?? cookies.length,
          writtenPaths: resp.written || [],
          skippedPaths: resp.skipped || [],
          lastReason: reason,
        });
        resolve(resp);
      }
    );
  });
}

function scheduleSync(reason) {
  if (debounceTimer) clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => {
    debounceTimer = null;
    syncCookies(reason, false);
  }, 3000);
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 15 });
  scheduleSync("installed");
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 15 });
  scheduleSync("startup");
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM_NAME) {
    syncCookies("alarm", false);
  }
});

chrome.cookies.onChanged.addListener((changeInfo) => {
  const c = changeInfo.cookie;
  if (!c || !c.domain || !c.domain.includes("qq.com")) return;
  if (changeInfo.removed && !KEY_COOKIES.has(c.name)) return;
  if (KEY_COOKIES.has(c.name) || c.domain.includes("v.qq.com")) {
    scheduleSync("cookie_changed");
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.action === "sync_now") {
    syncCookies("manual", true).then(sendResponse);
    return true;
  }
  if (msg?.action === "get_status") {
    chrome.storage.local.get(null).then((data) => {
      sendResponse({ ...data, extensionId: chrome.runtime.id });
    });
    return true;
  }
  return false;
});
