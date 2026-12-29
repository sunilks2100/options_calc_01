const WORKFLOW_FILE = "update-chain.yml"; // <-- Match your exact .github/workflows/<filename>.yml
const GH_PAT_KEY = "gh_actions_trigger_pat_v2";
const GH_API_BASE = ["https://", "api.", "github", ".com"].join("");

async function fetchFreshData() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const res = await fetch("./data.json?t=" + Date.now(), {
      cache: "no-store",
      signal: controller.signal
    });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const payload = await res.json();
    if (!payload.contracts || payload.contracts.length === 0) {
      throw new Error("No contracts in data.json");
    }
    activeContracts = payload.contracts;
    lastUpdatedAtIst = payload.updated_at_ist || "";
    saveCachedPayload(payload);
  } finally {
    clearTimeout(timer);
  }
}

async function initData() {
  const hadCache = loadCachedPayload();
  if (!restoreFilterState()) {
    syncDependentFilters("init");
  }
  if (hadCache) {
    renderScanner();
    refreshUpcomingExpiriesTicker();
  }

  try {
    await fetchFreshData();
    if (!restoreFilterState()) {
      syncDependentFilters("init");
    }
    renderScanner();
    refreshUpcomingExpiriesTicker();
  } catch (_) {
    if (!hadCache) {
      activeContracts = new Array();
      lastUpdatedAtIst = "";
      renderScanner();
      refreshUpcomingExpiriesTicker();
    }
  }
}

async function silentBackgroundRefresh() {
  try {
    const savedSym = document.getElementById("symbolFilter").value;
    const savedExpDate = document.getElementById("expiryDateFilter").value;
    await fetchFreshData();
    populateSymbolDropdown();
    if ([...document.getElementById("symbolFilter").options].some(o => o.value === savedSym)) {
      document.getElementById("symbolFilter").value = savedSym;
    }
    populateExpiryDateDropdown(false);
    if ([...document.getElementById("expiryDateFilter").options].some(o => o.value === savedExpDate)) {
      document.getElementById("expiryDateFilter").value = savedExpDate;
    }
    renderScanner();
    refreshUpcomingExpiriesTicker();
  } catch (_) {}
}

async function resolveWorkflowId(owner, repo, token) {
  const wfResp = await fetch(`${GH_API_BASE}/repos/${owner}/${repo}/actions/workflows`, {
    headers: {
      "Authorization": `Bearer ${token}`,
      "Accept": "application/vnd.github+json"
    }
  });
  if (wfResp.status === 401 || wfResp.status === 403) {
    try { localStorage.removeItem(GH_PAT_KEY); } catch (_) {}
    throw new Error("Invalid or expired GitHub token. Click Refresh Data again to re-enter.");
  }
  if (!wfResp.ok) {
    throw new Error(`Could not list workflows (HTTP ${wfResp.status}).`);
  }
  const data = await wfResp.json();
  const wfList = data.workflows || new Array();
  const activeWf = wfList.find(w => w.state === "active");
  if (!activeWf) {
    throw new Error("No active GitHub Actions workflow found in this repository.");
  }
  return activeWf.id;
}

async function triggerWorkflowRefresh() {
  const btn = document.getElementById("manualRefreshBtn");
  const host = window.location.hostname;
  const owner = host.endsWith(".github.io") ? host.split(".").at(0) : "";
  const repo = host.endsWith(".github.io") ? window.location.pathname.split("/").filter(Boolean).at(0) : "";

  if (!owner || !repo) {
    showAutoNotice("Manual workflow trigger works when hosted on GitHub Pages (*.github.io).");
    return;
  }

  let token = "";
  try { token = (localStorage.getItem(GH_PAT_KEY) || "").replace(/\s+/g, ""); } catch (_) {}
  if (!token) {
    const entered = window.prompt("Enter your Fine-Grained GitHub Token (Actions: Read & Write for this repo only):");
    if (!entered) return;
    token = entered.replace(/\s+/g, "");
    try { localStorage.setItem(GH_PAT_KEY, token); } catch (_) {}
  }

  const previousTimestamp = lastUpdatedAtIst;
  btn.disabled = true;
  btn.textContent = "⏳ Triggering...";

  try {
    const workflowId = await resolveWorkflowId(owner, repo, token);
    const dispatchUrl = `${GH_API_BASE}/repos/${owner}/${repo}/actions/workflows/${workflowId}/dispatches`;
    const resp = await fetch(dispatchUrl, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        ref: "main",
        inputs: { force_refresh: "true" }
      })
    });

    if (resp.status === 401 || resp.status === 403) {
      try { localStorage.removeItem(GH_PAT_KEY); } catch (_) {}
      throw new Error("Token rejected (401/403). Click Refresh Data again to re-enter.");
    }
    if (!resp.ok) {
      throw new Error(`GitHub dispatch error (HTTP ${resp.status}).`);
    }

    for (let attempt = 1; attempt <= 12; attempt++) {
      btn.textContent = `⏳ Updating (${attempt * 5}s)...`;
      await new Promise(r => setTimeout(r, 5000));
      await silentBackgroundRefresh();
      if (lastUpdatedAtIst && lastUpdatedAtIst !== previousTimestamp) {
        showAutoNotice(`Live data refreshed (${lastUpdatedAtIst})!`);
        return;
      }
    }
    showAutoNotice("Workflow triggered — data will appear shortly.");
  } catch (err) {
    const msg = (err && err.message) || "Failed to trigger workflow.";
    if (msg.toLowerCase().includes("failed to fetch")) {
      try { localStorage.removeItem(GH_PAT_KEY); } catch (_) {}
      showAutoNotice("Network/CORS error calling GitHub API — check ad-blocker or re-enter token.");
    } else {
      showAutoNotice(msg);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "↻ Refresh Data";
  }
}

document.addEventListener("click", e => {
  const pagingBtn = e.target.closest("#pagingModeBtn");
  if (pagingBtn) {
    viewMode = "PAGING";
    currentPage = 1;
    renderScanner();
    return;
  }
  const scrollBtn = e.target.closest("#scrollModeBtn");
  if (scrollBtn) {
    viewMode = "SCROLL";
    renderScanner();
  }
});

document.querySelectorAll(".step-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    const targetId = btn.dataset.target;
    const delta = parseFloat(btn.dataset.delta) || 0;
    const minVal = parseFloat(btn.dataset.min);
    const maxVal = btn.dataset.max ? parseFloat(btn.dataset.max) : Infinity;
    const inputEl = document.getElementById(targetId);
    let nextVal = (parseFloat(inputEl.value) || 0) + delta;
    if (!isNaN(minVal)) nextVal = Math.max(minVal, nextVal);
    if (!isNaN(maxVal)) nextVal = Math.min(maxVal, nextVal);
    inputEl.value = targetId === "minOtmInput" ? nextVal.toFixed(1) : Math.round(nextVal);
    currentPage = 1;
    renderScanner();
  });
});

["equityExchangeFilter", "commodityExchangeFilter", "symbolFilter", "expiryTypeFilter", "expiryDateFilter"].forEach(id => {
  document.getElementById(id).addEventListener("change", () => {
    currentPage = 1;
    syncDependentFilters(id);
    renderScanner();
  });
});

document.getElementById("contractHeader").addEventListener("click", () => {
  currentPage = 1;
  if (sortField === "strike") {
    sortDir = sortDir === "asc" ? "desc" : "asc";
  } else {
    sortField = "strike";
    sortDir = "asc";
  }
  renderScanner();
});

document.getElementById("expiryHeader").addEventListener("click", () => {
  currentPage = 1;
  if (sortField === "expiry") {
    sortDir = sortDir === "asc" ? "desc" : "asc";
  } else {
    sortField = "expiry";
    sortDir = "asc";
  }
  renderScanner();
});

document.getElementById("otmHeader").addEventListener("click", () => {
  currentPage = 1;
  if (sortField === "otm") {
    sortDir = sortDir === "asc" ? "desc" : "asc";
  } else {
    sortField = "otm";
    sortDir = "asc";
  }
  renderScanner();
});

document.getElementById("maxProfitHeader").addEventListener("click", () => {
  currentPage = 1;
  if (sortField === "maxProfit") {
    sortDir = sortDir === "desc" ? "asc" : "desc";
  } else {
    sortField = "maxProfit";
    sortDir = "desc";
  }
  renderScanner();
});

document.getElementById("prevPageBtn").addEventListener("click", () => {
  if (currentPage > 1) {
    currentPage--;
    renderScanner();
  }
});

document.getElementById("nextPageBtn").addEventListener("click", () => {
  currentPage++;
  renderScanner();
});

document.getElementById("optionTypeFilter").addEventListener("change", () => {
  currentPage = 1;
  renderScanner();
});

document.getElementById("minVolumeInput").addEventListener("input", () => {
  userModifiedVolume = true;
  currentPage = 1;
  renderScanner();
});
document.getElementById("minVolumeInput").addEventListener("change", () => {
  userModifiedVolume = true;
  currentPage = 1;
  renderScanner();
});

["capitalInput", "minOtmInput"].forEach(id => {
  const el = document.getElementById(id);
  el.addEventListener("input", () => {
    currentPage = 1;
    renderScanner();
  });
  el.addEventListener("change", () => {
    currentPage = 1;
    renderScanner();
  });
});

const helpModal = document.getElementById("helpModal");
document.getElementById("openHelpBtn").addEventListener("click", () => helpModal.classList.add("open"));
document.getElementById("closeHelpBtn").addEventListener("click", () => helpModal.classList.remove("open"));
helpModal.addEventListener("click", e => {
  if (e.target === helpModal) helpModal.classList.remove("open");
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && helpModal.classList.contains("open")) helpModal.classList.remove("open");
});

let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    renderScanner();
  }, 150);
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) silentBackgroundRefresh();
});

document.getElementById("manualRefreshBtn").addEventListener("click", triggerWorkflowRefresh);

initData();
setInterval(silentBackgroundRefresh, 60000);
