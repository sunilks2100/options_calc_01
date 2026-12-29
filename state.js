let activeContracts = new Array();
let lastUpdatedAtIst = "";
let activeMarketSide = "EQUITY";
let sortField = "maxProfit";
let sortDir = "desc";
let currentPage = 1;
let viewMode = "PAGING"; // "PAGING" | "SCROLL"
let noticeHideTimer = null;
let userModifiedVolume = false;

const STATE_KEY = "scannerFilterState_v9";
const DATA_CACHE_KEY = "scannerLastPayload_v1";

const FILTER_IDS = [
  "capitalInput",
  "equityExchangeFilter",
  "commodityExchangeFilter",
  "symbolFilter",
  "expiryTypeFilter",
  "expiryDateFilter",
  "optionTypeFilter",
  "minVolumeInput",
  "minOtmInput"
];

const DEFAULT_SYMBOLS_BY_EXCHANGE = {
  NSE: ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"],
  BSE: ["SENSEX", "BANKEX"],
  MCX: ["CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI", "GOLD", "GOLDM", "SILVER", "SILVERM"],
  NCO: new Array()
};

const MIN_PAGE_SIZE = 8;
const DEFAULT_PAGE_SIZE = 16;

function getDefaultVolumeForSide(side) {
  return side === "COMMODITY" ? 1 : 1000;
}

function formatINR(num) {
  return "₹" + Math.round(num).toLocaleString("en-IN");
}

function formatLtpChange(c) {
  if (typeof c.ltpChangePct !== "number" || isNaN(c.ltpChangePct)) return "";
  const roundedPct = Math.round(c.ltpChangePct);
  if (roundedPct === 0) return "";
  const sign = roundedPct > 0 ? "+" : "";
  const cls = roundedPct > 0 ? "pos" : "neg";
  return ` <span class="ltp-chg ${cls}">(${sign}${roundedPct}%)</span>`;
}

function contractLabel(c) {
  return `${c.symbol} ${c.strike} ${c.type} ( Current Level: ${c.spot.toLocaleString("en-IN")})`;
}

function isWithinOneMonth(expiryStr) {
  if (!expiryStr || !/^\d{4}-\d{2}-\d{2}$/.test(expiryStr)) return false;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diffDays = (new Date(expiryStr + "T00:00:00") - today) / (1000 * 60 * 60 * 24);
  return diffDays >= 0 && diffDays <= 31;
}

function getDaysUntilExpiry(expiryStr) {
  if (!expiryStr || !/^\d{4}-\d{2}-\d{2}$/.test(expiryStr)) return -1;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return Math.round((new Date(expiryStr + "T00:00:00") - today) / (1000 * 60 * 60 * 24));
}

function hasValidLiquidity(c) {
  if (typeof c.oi === "number" && c.oi <= 0) return false;
  if (c.exchange === "MCX" || c.exchange === "NCO") {
    if ((c.volume || 0) < 15) return false;
    if (typeof c.oi === "number" && c.oi < 5) return false;
  }
  return true;
}

function saveFilterState() {
  const state = { activeMarketSide, sortField, sortDir, currentPage, viewMode, userModifiedVolume };
  for (const id of FILTER_IDS) {
    const el = document.getElementById(id);
    if (el) state[id] = el.value;
  }
  try {
    sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch (_) {}
}

function loadCachedPayload() {
  try {
    const raw = localStorage.getItem(DATA_CACHE_KEY);
    if (!raw) return false;
    const payload = JSON.parse(raw);
    if (payload.contracts && payload.contracts.length > 0) {
      activeContracts = payload.contracts;
      lastUpdatedAtIst = payload.updated_at_ist || "";
      return true;
    }
  } catch (_) {}
  return false;
}

function saveCachedPayload(payload) {
  try {
    localStorage.setItem(DATA_CACHE_KEY, JSON.stringify(payload));
  } catch (_) {}
}

function showAutoNotice(msg) {
  const banner = document.getElementById("autoNoticeBanner");
  if (noticeHideTimer) {
    clearTimeout(noticeHideTimer);
    noticeHideTimer = null;
  }
  if (!msg) {
    banner.classList.remove("visible");
    return;
  }
  banner.textContent = msg;
  banner.classList.remove("visible");
  void banner.offsetWidth;
  banner.classList.add("visible");
  noticeHideTimer = setTimeout(() => {
    banner.classList.remove("visible");
  }, 4550);
}
