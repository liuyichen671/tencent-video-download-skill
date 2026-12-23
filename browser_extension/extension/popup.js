const STATUS_LABELS = {
  synced: "已同步",
  waiting_login: "未登录 VIP",
  host_error: "未安装宿主",
  error: "同步异常",
};

function fmtTime(ts) {
  if (!ts) return "从未";
  const d = new Date(ts);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function render(state) {
  const badge = document.getElementById("statusBadge");
  const st = state.status || "";
  badge.textContent = STATUS_LABELS[st] || "待同步";
  badge.className = "badge " + (st || "");

  const autoOn = state.autoSync !== false;
  document.getElementById("autoSyncToggle").checked = autoOn;
  document.getElementById("autoSyncText").textContent = autoOn ? "已开启" : "已暂停";

  document.getElementById("lastSync").textContent = fmtTime(state.lastSyncTime);
  document.getElementById("cookieCount").textContent =
    typeof state.cookieCount === "number" ? `${state.cookieCount} 条` : "—";
  document.getElementById("extId").textContent = state.extensionId || chrome.runtime.id;

  const pathsEl = document.getElementById("writtenPaths");
  if (Array.isArray(state.writtenPaths) && state.writtenPaths.length > 0) {
    pathsEl.style.display = "block";
    pathsEl.textContent = "已写入:\n" + state.writtenPaths.join("\n");
  } else {
    pathsEl.style.display = "none";
  }

  const errEl = document.getElementById("errorBox");
  if (state.lastError) {
    errEl.style.display = "block";
    errEl.textContent = state.lastError;
  } else {
    errEl.style.display = "none";
  }
}

async function refresh() {
  const resp = await chrome.runtime.sendMessage({ action: "get_status" });
  render(resp || {});
}

document.getElementById("autoSyncToggle").addEventListener("change", async (e) => {
  await chrome.storage.local.set({ autoSync: Boolean(e.target.checked) });
  await refresh();
});

document.getElementById("copyIdBtn").addEventListener("click", async () => {
  const id = chrome.runtime.id;
  await navigator.clipboard.writeText(id);
  const btn = document.getElementById("copyIdBtn");
  btn.textContent = "已复制";
  setTimeout(() => { btn.textContent = "复制 ID"; }, 1500);
});

document.getElementById("syncBtn").addEventListener("click", async () => {
  const btn = document.getElementById("syncBtn");
  btn.disabled = true;
  btn.textContent = "同步中…";
  try {
    await chrome.runtime.sendMessage({ action: "sync_now" });
  } finally {
    btn.disabled = false;
    btn.textContent = "立即同步";
    await refresh();
  }
});

refresh();
