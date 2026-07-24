/* ═══════════════════════════════════════════
   B站下载器 – App Logic (Compact UI)
   ═══════════════════════════════════════════ */

const form = document.querySelector("#download-form");
const statusEl = document.querySelector("#status");
const logEl = document.querySelector("#log");
const startButton = document.querySelector("#start-button");
const stopButton = document.querySelector("#stop-button");
const clearLogButton = document.querySelector("#clear-log");
const toolTip = document.querySelector("#tool-tip");
const toolTipMessage = document.querySelector("#tool-tip-message");
const toolRecheckButton = document.querySelector("#tool-recheck");
const downloadList = document.querySelector("#download-list");
const downloadCount = document.querySelector("#download-count");
const downloadPagination = document.querySelector("#download-pagination");
const pagePrevButton = document.querySelector("#page-prev");
const pageNextButton = document.querySelector("#page-next");
const pageStatus = document.querySelector("#page-status");
const themeToggle = document.querySelector("#theme-toggle");
const donateBtn = document.querySelector("#donate-btn");
const donateModal = document.querySelector("#donate-modal");
const donateClose = document.querySelector("#donate-close");
const logHeader = document.querySelector("#log-header");
const logCard = document.querySelector(".log-card");

const loginStatus = document.querySelector("#login-status");
const loginBtn = document.querySelector("#login-btn");
const logoutBtn = document.querySelector("#logout-btn");
const qrModal = document.querySelector("#qr-modal");
const qrClose = document.querySelector("#qr-close");
const qrContainer = document.querySelector("#qr-container");
const qrHint = document.querySelector("#qr-hint");
const qrStatus = document.querySelector("#qr-status");

const outputInput = document.querySelector("#output");
const outputBrowse = document.querySelector("#output-browse");
const outputClear = document.querySelector("#output-clear");

const urlInput = document.querySelector("#url");
const fetchMetaBtn = document.querySelector("#fetch-meta");
const episodeInput = document.querySelector("#episodes");
const episodeList = document.querySelector("#episode-list");
const episodeInfo = document.querySelector("#episode-info");
const episodeSelectAll = document.querySelector("#episode-select-all");
const episodeSelectNone = document.querySelector("#episode-select-none");
const episodeBtns = document.querySelector("#episode-btns");
const episodeField = document.querySelector("#episode-field");

let pollTimer = null;
let activeJobId = null;
let currentJobId = null;
let fallbackItems = [];
let currentPage = 1;
let currentRenderedItems = [];
let currentRenderedJobId = "";
let toolTipTimer = null;
let qrPollTimer = null;
let episodeCheckboxes = [];

const DOWNLOAD_PAGE_SIZE = 6;

const STATUS_LABELS = {
  pending: "等待中",
  downloading: "下载中",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
};

/* ── Theme Toggle ── */
(function initTheme() {
  const saved = localStorage.getItem("bili-dl-theme");
  if (saved === "light") {
    document.documentElement.dataset.theme = "light";
    themeToggle.textContent = "☀️";
  }
})();

themeToggle.addEventListener("click", () => {
  const current = document.documentElement.dataset.theme;
  const next = current === "light" ? "" : "light";
  document.documentElement.dataset.theme = next;
  themeToggle.textContent = next === "light" ? "☀️" : "🌙";
  localStorage.setItem("bili-dl-theme", next || "dark");
});

/* ── Log Collapse ── */
logHeader.addEventListener("click", () => {
  logCard.classList.toggle("collapsed");
});

/* ── Status ── */
function setStatus(text, state) {
  statusEl.textContent = text;
  statusEl.dataset.state = state || "idle";
  if (state === "idle") {
    statusEl.textContent = "就绪";
  }
}

function setLog(lines) {
  logEl.textContent = Array.isArray(lines) ? lines.join("\n") : lines;
  logEl.scrollTop = logEl.scrollHeight;
}

function appendLog(line) {
  logEl.textContent += (logEl.textContent ? "\n" : "") + line;
  logEl.scrollTop = logEl.scrollHeight;
}

/* ── Tool Check ── */
function hideToolTip() {
  toolTip.hidden = true;
}

function showToolTip(message, state) {
  if (toolTipTimer) { clearTimeout(toolTipTimer); toolTipTimer = null; }
  toolTip.hidden = false;
  toolTip.dataset.state = state || "";
  toolTipMessage.textContent = message;
}

function handleToolResult(result) {
  if (result.ok) {
    showToolTip("✅ 前置工具就绪", "ok");
    toolTipTimer = setTimeout(hideToolTip, 3000);
    return;
  }
  const missing = (result.missing || []).map(n => ({python:"Python", ffmpeg:"FFmpeg"}[n] || n)).join("、");
  showToolTip(`⚠ 缺少：${missing}`, "error");
}

async function checkTools() {
  toolRecheckButton.disabled = true;
  showToolTip("检测中…", "checking");
  try {
    const resp = await fetch("/api/tools");
    const result = await resp.json();
    if (!resp.ok) throw new Error(result.error || "检测失败");
    handleToolResult(result);
  } catch (e) {
    showToolTip(e.message, "error");
  } finally {
    toolRecheckButton.disabled = false;
  }
}

/* ── Episode Parsing ── */
function parseEpisodeSeeds(selection) {
  const text = String(selection || "").trim();
  if (!text || text.toLowerCase() === "all") return [1];
  const episodes = new Set();
  text.split(",").forEach(raw => {
    const part = raw.trim();
    if (!part) return;
    if (part.includes("-")) {
      const [s, e] = part.split("-", 2);
      const start = Number(s), end = Number(e);
      if (Number.isInteger(start) && Number.isInteger(end) && start > 0 && end >= start) {
        for (let i = start; i <= end; i++) episodes.add(i);
      }
      return;
    }
    const n = Number(part);
    if (Number.isInteger(n) && n > 0) episodes.add(n);
  });
  return Array.from(episodes).sort((a, b) => a - b);
}

/* ── Fallback Items ── */
function seedItemsFromPayload(payload) {
  if (/\/audio\/am/i.test(payload.url || "") && !String(payload.episodes || "").trim()) {
    return [{ id: "loading", episode: 1, name: "读取合集列表…", status: "downloading", progress: 0, error: null }];
  }
  const eps = parseEpisodeSeeds(payload.episodes);
  return (eps.length ? eps : [1]).map(ep => ({
    id: String(ep), episode: ep,
    name: `下载项 ${ep}`, status: "pending", progress: 0, error: null,
  }));
}

function finalizeFallbackItems(status) {
  if (!fallbackItems.length) return [];
  const final = status === "completed" ? "completed" : "failed";
  return fallbackItems.map(item => {
    if (item.status !== "pending" && item.status !== "downloading") return item;
    return { ...item, status: final, progress: final === "completed" ? 100 : item.progress, error: final === "failed" ? (item.error || "下载失败") : null };
  });
}

/* ── Render ── */
function getPageCount(items) { return Math.max(1, Math.ceil(items.length / DOWNLOAD_PAGE_SIZE)); }
function clampPage(p, total) { return Math.max(1, Math.min(p, total)); }
function getPageItems(items, page) {
  const s = (page - 1) * DOWNLOAD_PAGE_SIZE;
  return items.slice(s, s + DOWNLOAD_PAGE_SIZE);
}

function updatePagination(items) {
  const total = getPageCount(items);
  currentPage = clampPage(currentPage, total);
  downloadPagination.hidden = items.length <= DOWNLOAD_PAGE_SIZE;
  pageStatus.textContent = `${currentPage}/${total}`;
  pagePrevButton.disabled = currentPage <= 1;
  pageNextButton.disabled = currentPage >= total;
}

function clearItems() {
  downloadCount.textContent = "0";
  downloadList.innerHTML = '<div class="empty-state">提交任务后在此查看进度</div>';
  downloadPagination.hidden = true;
  currentPage = 1;
  currentRenderedItems = [];
  currentRenderedJobId = "";
}

function renderItems(items, jobId) {
  currentRenderedItems = items;
  currentRenderedJobId = jobId;
  downloadCount.textContent = String(items.length);
  downloadList.innerHTML = "";

  if (!items.length) { clearItems(); return; }

  updatePagination(items);
  getPageItems(items, currentPage).forEach(item => {
    const status = item.status || "pending";
    const progress = Number(item.progress || 0);
    const pct = progress.toFixed(progress % 1 ? 1 : 0);

    const row = document.createElement("article");
    row.className = `download-item download-item--${status}`;

    const main = document.createElement("div");
    main.className = "download-main";

    const nameEl = document.createElement("div");
    nameEl.className = "download-name";
    nameEl.textContent = item.name || `Item ${item.id}`;
    main.appendChild(nameEl);

    const metaEl = document.createElement("div");
    metaEl.className = "download-meta";
    const parts = [STATUS_LABELS[status] || status, `${pct}%`];
    if (item.error) parts.push(item.error);
    metaEl.textContent = parts.join(" · ");
    main.appendChild(metaEl);

    const bar = document.createElement("div");
    bar.className = "progress-bar";
    const fill = document.createElement("div");
    fill.className = "progress-fill";
    fill.style.width = `${Math.max(0, Math.min(100, progress))}%`;
    bar.appendChild(fill);
    main.appendChild(bar);
    row.appendChild(main);

    const action = document.createElement("button");
    action.type = "button";
    action.className = "retry-btn";
    action.dataset.itemId = item.id;
    action.dataset.jobId = jobId;
    if (status === "failed") {
      action.textContent = "重试";
    } else {
      action.textContent = STATUS_LABELS[status] || status;
      action.disabled = true;
    }
    row.appendChild(action);
    downloadList.appendChild(row);
  });
}

/* ── Polling ── */
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

async function pollJob(jobId) {
  const resp = await fetch(`/api/jobs/${jobId}`);
  if (!resp.ok) throw new Error(`读取失败：${resp.status}`);
  const job = await resp.json();
  setLog(job.logs || []);
  let items = job.items || [];
  if (!items.length && fallbackItems.length) {
    items = job.status === "running" ? fallbackItems : finalizeFallbackItems(job.status);
  }
  renderItems(items, job.id);

  if (job.status === "running") { setStatus("下载中", "running"); return; }

  stopPolling();
  activeJobId = null;
  startButton.disabled = false;
  stopButton.disabled = true;
  if (job.status === "completed") setStatus("已完成", "completed");
  else if (job.status === "stopped") setStatus("已停止", "failed");
  else setStatus("失败", "failed");
}

function startPolling(jobId) {
  stopPolling();
  activeJobId = jobId;
  currentJobId = jobId;
  pollTimer = setInterval(() => {
    if (activeJobId) {
      pollJob(activeJobId).catch(e => {
        stopPolling();
        activeJobId = null;
        startButton.disabled = false;
        setStatus("失败", "failed");
        appendLog(e.message);
      });
    }
  }, 1000);
  return pollJob(activeJobId);
}

/* ── API Calls ── */
async function startDownload(payload) {
  const resp = await fetch("/api/download", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || `启动失败：${resp.status}`);
  return data.job_id;
}

async function retryItem(jobId, itemId) {
  const resp = await fetch(`/api/jobs/${jobId}/items/${itemId}/retry`, { method: "POST" });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || `重试失败：${resp.status}`);
  return data.job_id;
}

async function stopJob(jobId) {
  const resp = await fetch(`/api/jobs/${jobId}/stop`, { method: "POST" });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || `停止失败：${resp.status}`);
  return data.job_id;
}

/* ── Form Submit ── */
form.addEventListener("submit", async e => {
  e.preventDefault();
  stopPolling();
  const data = new FormData(form);
  const payload = {
    url: String(data.get("url") || "").trim(),
    media: String(data.get("media") || "auto"),
    episodes: String(data.get("episodes") || "").trim(),
    output: String(data.get("output") || "").trim(),
  };

  startButton.disabled = true;
  stopButton.disabled = false;
  setStatus("启动中", "running");
  setLog([]);
  currentPage = 1;
  fallbackItems = seedItemsFromPayload(payload);
  renderItems(fallbackItems, currentJobId || "");

  try {
    currentJobId = await startDownload(payload);
    appendLog(`任务已启动: ${currentJobId}`);
    await startPolling(currentJobId);
  } catch (err) {
    startButton.disabled = false;
    stopButton.disabled = true;
    setStatus("失败", "failed");
    appendLog(err.message);
  }
});

/* ── Stop ── */
stopButton.addEventListener("click", async () => {
  if (!currentJobId) return;
  stopButton.disabled = true;
  setStatus("停止中", "running");
  try {
    await stopJob(currentJobId);
    appendLog("正在停止下载…");
    await pollJob(currentJobId);
  } catch (e) {
    appendLog(e.message);
    if (activeJobId) stopButton.disabled = false;
  }
});

/* ── Clear Log ── */
clearLogButton.addEventListener("click", () => setLog([]));
toolRecheckButton.addEventListener("click", () => checkTools());

/* ── Pagination ── */
pagePrevButton.addEventListener("click", () => {
  if (currentPage <= 1) return;
  currentPage--;
  renderItems(currentRenderedItems, currentRenderedJobId);
});

pageNextButton.addEventListener("click", () => {
  if (currentPage >= getPageCount(currentRenderedItems)) return;
  currentPage++;
  renderItems(currentRenderedItems, currentRenderedJobId);
});

/* ── Retry ── */
downloadList.addEventListener("click", async e => {
  const btn = e.target.closest(".retry-btn");
  if (!btn || btn.disabled) return;
  const jobId = btn.dataset.jobId || currentJobId;
  const itemId = btn.dataset.itemId;
  if (!jobId || !itemId) return;

  btn.disabled = true;
  btn.textContent = "…";
  setStatus("重试中", "running");
  startButton.disabled = true;
  try {
    const retryJobId = await retryItem(jobId, itemId);
    appendLog(`重试项目 ${itemId}`);
    stopButton.disabled = false;
    await startPolling(retryJobId);
  } catch (e) {
    startButton.disabled = false;
    stopButton.disabled = true;
    setStatus("失败", "failed");
    appendLog(e.message);
  }
});

/* ── Output Directory (Path Browser Modal) ── */
const pathModal = document.querySelector("#path-modal");
const pathClose = document.querySelector("#path-close");
const pathConfirm = document.querySelector("#path-confirm");
const pathCancel = document.querySelector("#path-cancel");
const pathUpBtn = document.querySelector("#path-up");
const pathNewFolderBtn = document.querySelector("#path-new-folder");
const pathBreadcrumb = document.querySelector("#path-breadcrumb");
const pathList = document.querySelector("#path-list");
let pathCurrentDir = "";
let pathSelected = "";

async function browsePath(target) {
  try {
    const url = "/api/browse" + (target ? `?path=${encodeURIComponent(target)}` : "");
    const resp = await fetch(url);
    const data = await resp.json();
    if (!resp.ok) {
      pathList.innerHTML = `<div class="path-empty">${data.error || "无法访问"}</div>`;
      pathBreadcrumb.textContent = target || "";
      return;
    }
    pathCurrentDir = data.current || "";
    pathBreadcrumb.textContent = pathCurrentDir || "我的电脑";
    pathList.innerHTML = "";
    if (!data.dirs || data.dirs.length === 0) {
      pathList.innerHTML = '<div class="path-empty">没有子目录</div>';
      return;
    }
    data.dirs.forEach(dir => {
      const btn = document.createElement("button");
      btn.className = "path-item";
      const name = dir.split(/[\\/]/).filter(Boolean).pop() || dir;
      btn.innerHTML = `<span class="path-item-icon">📁</span><span>${name}</span>`;
      btn.addEventListener("click", () => {
        document.querySelectorAll(".path-item").forEach(b => b.classList.remove("selected"));
        btn.classList.add("selected");
        pathSelected = dir;
        // Double-click to enter
        btn.addEventListener("dblclick", () => browsePath(dir), { once: true });
      });
      btn.addEventListener("dblclick", () => browsePath(dir));
      pathList.appendChild(btn);
    });
  } catch (e) {
    pathList.innerHTML = `<div class="path-empty">加载失败: ${e.message}</div>`;
  }
}

function openPathModal() {
  pathSelected = outputInput.value.trim();
  pathModal.hidden = false;
  const initPath = pathSelected || "";
  if (initPath) {
    browsePath(initPath);
  } else {
    browsePath("");
  }
}

function closePathModal() {
  pathModal.hidden = true;
}

outputBrowse.addEventListener("click", openPathModal);
pathClose.addEventListener("click", closePathModal);
pathCancel.addEventListener("click", closePathModal);
pathModal.querySelector(".modal-backdrop").addEventListener("click", closePathModal);

pathUpBtn.addEventListener("click", () => {
  const parent = pathBreadcrumb.textContent === "我的电脑" ? "" : pathCurrentDir.replace(/[\\/][^\\/]+[\\/]?$/, "");
  browsePath(parent || "");
});

pathConfirm.addEventListener("click", () => {
  // If a subfolder is selected, use it; otherwise use current browsing directory
  outputInput.value = pathSelected || pathCurrentDir || "";
  closePathModal();
});

pathNewFolderBtn.addEventListener("click", async () => {
  const name = prompt("新建文件夹名称：");
  if (!name) return;
  const newPath = pathCurrentDir ? pathCurrentDir.replace(/[\\/]+$/, "") + "\\" + name : name;
  try {
    const resp = await fetch("/api/browse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "mkdir", path: newPath }),
    });
    const data = await resp.json();
    if (resp.ok) {
      browsePath(pathCurrentDir);
    } else {
      alert(data.error || "创建失败");
    }
  } catch (e) {
    alert("创建失败: " + e.message);
  }
});

outputClear.addEventListener("click", () => {
  outputInput.value = "";
});

/* ── QR Login ── */
async function checkLoginStatus() {
  try {
    const resp = await fetch("/api/login/status");
    const data = await resp.json();
    if (data.logged_in) {
      loginStatus.textContent = data.username ? `已登录 (${data.username})` : "已登录";
      loginStatus.dataset.state = "ok";
      loginBtn.disabled = false;
      logoutBtn.disabled = false;
    } else {
      loginStatus.textContent = "未登录";
      loginStatus.dataset.state = "";
      loginBtn.disabled = false;
      logoutBtn.disabled = true;
    }
  } catch (_) {
    loginStatus.textContent = "检测失败";
  }
}

function closeQrModal() {
  qrModal.hidden = true;
  if (qrPollTimer) { clearInterval(qrPollTimer); qrPollTimer = null; }
}

qrClose.addEventListener("click", closeQrModal);
document.querySelector(".modal-backdrop").addEventListener("click", closeQrModal);

loginBtn.addEventListener("click", async () => {
  loginBtn.disabled = true;
  qrModal.hidden = false;
  qrHint.textContent = "生成中…";
  qrHint.hidden = false;
  qrStatus.textContent = "";
  qrStatus.dataset.state = "";

  try {
    const resp = await fetch("/api/login/qrcode", { method: "POST" });
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      const errMsg = data.error || "生成失败";
      if (errMsg.includes("10061") || errMsg.includes("拒绝")) {
        throw new Error("无法连接到 B站服务器，请检查网络或代理设置后重试");
      }
      throw new Error(errMsg);
    }

    qrHint.hidden = true;
    qrContainer.innerHTML = '<div id="qr-render"></div>';
    new QRCode(document.getElementById("qr-render"), {
      text: data.url, width: 200, height: 200,
      colorDark: "#fb7299", colorLight: "#1a1a2e",
      correctLevel: QRCode.CorrectLevel.M,
    });
    qrStatus.textContent = "请用 B站 App 扫码";
    qrStatus.dataset.state = "";

    qrPollTimer = setInterval(async () => {
      try {
        const pr = await fetch("/api/login/poll", { method: "POST" });
        const pd = await pr.json();
        if (pd.code === 0) {
          clearInterval(qrPollTimer); qrPollTimer = null;
          qrStatus.textContent = "✅ 登录成功！";
          qrStatus.dataset.state = "success";
          setTimeout(() => { closeQrModal(); checkLoginStatus(); }, 1500);
        } else if (pd.code === 86090) {
          qrStatus.textContent = "已扫描，请在手机上确认";
        } else if (pd.code === 86038) {
          clearInterval(qrPollTimer); qrPollTimer = null;
          qrStatus.textContent = "二维码已过期";
          qrStatus.dataset.state = "error";
        }
      } catch (_) {}
    }, 2000);
  } catch (err) {
    qrHint.textContent = err.message;
    qrHint.hidden = false;
  } finally {
    loginBtn.disabled = false;
  }
});

logoutBtn.addEventListener("click", async () => {
  logoutBtn.disabled = true;
  try {
    await fetch("/api/login/logout", { method: "POST" });
    appendLog("已退出 B站登录");
  } catch (e) {
    appendLog("退出失败: " + e.message);
  } finally {
    checkLoginStatus();
  }
});

/* ── Episode Metadata ── */
function isBilibiliLink(url) {
  return /bilibili\.com\/(video\/BV|bangumi\/play\/(ss|ep))/i.test(url);
}

async function fetchMetadata(url) {
  const resp = await fetch("/api/metadata?url=" + encodeURIComponent(url));
  return resp.json();
}

function formatDuration(sec) {
  if (!sec || sec <= 0) return "";
  const m = Math.floor(sec / 60), s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function renderEpisodeList(episodes) {
  episodeList.innerHTML = "";
  episodeCheckboxes = [];
  episodes.forEach(ep => {
    const row = document.createElement("label");
    row.className = "episode-item";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.value = ep.page;
    cb.dataset.page = ep.page; cb.checked = true;
    episodeCheckboxes.push(cb);
    const num = document.createElement("span");
    num.className = "episode-num";
    num.textContent = `P${ep.page}`;
    const name = document.createElement("span");
    name.className = "episode-name";
    name.textContent = ep.part || `P${ep.page}`;
    const dur = document.createElement("span");
    dur.className = "episode-dur";
    dur.textContent = formatDuration(ep.duration);
    row.appendChild(cb); row.appendChild(num); row.appendChild(name);
    if (ep.duration) row.appendChild(dur);
    episodeList.appendChild(row);
  });
}

function updateEpisodeInput() {
  const selected = episodeCheckboxes.filter(cb => cb.checked).map(cb => parseInt(cb.value, 10)).sort((a, b) => a - b);
  episodeInput.value = selected.length === episodeCheckboxes.length ? "" : selected.join(",");
}

function clearEpisodeList() {
  episodeList.hidden = true;
  episodeList.innerHTML = "";
  episodeCheckboxes = [];
  episodeInfo.hidden = true;
  episodeInfo.textContent = "";
  episodeBtns.hidden = true;
  episodeField.hidden = true;
}

fetchMetaBtn.addEventListener("click", () => {
  const url = urlInput.value.trim();
  if (!url) {
    episodeInfo.hidden = false;
    episodeInfo.textContent = "请输入链接";
    episodeInfo.dataset.state = "error";
    return;
  }
  fetchMetadataAndRender(url);
});

urlInput.addEventListener("keydown", e => {
  if (e.key === "Enter") { e.preventDefault(); const url = urlInput.value.trim(); if (url) fetchMetadataAndRender(url); }
});

urlInput.addEventListener("input", () => {
  if (episodeCheckboxes.length > 0 || episodeInfo.textContent) clearEpisodeList();
});

async function fetchMetadataAndRender(url) {
  if (!isBilibiliLink(url)) {
    episodeInfo.hidden = false;
    episodeInfo.textContent = "非 B站链接";
    episodeInfo.dataset.state = "error";
    clearEpisodeList();
    return;
  }
  fetchMetaBtn.disabled = true;
  episodeInfo.hidden = false;
  episodeInfo.textContent = "获取中…";
  episodeInfo.dataset.state = "";
  episodeField.hidden = true;
  clearEpisodeList();
  try {
    const meta = await fetchMetadata(url);
    if (meta.error) {
      episodeInfo.textContent = meta.error;
      episodeInfo.dataset.state = "error";
      return;
    }
    const eps = meta.episodes || [];
    episodeField.hidden = false;
    if (eps.length <= 1) {
      episodeInfo.textContent = meta.title ? `${meta.title}（单集）` : "单集视频";
      episodeInfo.dataset.state = "";
      return;
    }
    episodeInfo.textContent = `${meta.title} · ${eps.length}集`;
    episodeInfo.dataset.state = "";
    renderEpisodeList(eps);
    episodeList.hidden = false;
    episodeBtns.hidden = false;
    updateEpisodeInput();
  } catch (err) {
    episodeInfo.textContent = "获取失败: " + err.message;
    episodeInfo.dataset.state = "error";
  } finally {
    fetchMetaBtn.disabled = false;
  }
}

episodeSelectAll.addEventListener("click", () => {
  episodeCheckboxes.forEach(cb => (cb.checked = true));
  updateEpisodeInput();
});

episodeSelectNone.addEventListener("click", () => {
  episodeCheckboxes.forEach(cb => (cb.checked = false));
  updateEpisodeInput();
});

episodeList.addEventListener("change", updateEpisodeInput);

/* ── Donate Modal ── */
donateBtn.addEventListener("click", () => {
  donateModal.hidden = false;
});

donateClose.addEventListener("click", () => {
  donateModal.hidden = true;
});

donateModal.querySelector(".modal-backdrop").addEventListener("click", () => {
  donateModal.hidden = true;
});

/* ── Init ── */
checkTools();
checkLoginStatus();
