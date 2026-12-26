let activeContracts = [];
let lastUpdatedAtIst = "";
let sortField = "maxProfit"; // "maxProfit" | "strike"
let sortDir = "desc";        // "desc" | "asc"
let currentPage = 1;
let noticeHideTimer = null;
const STATE_KEY = "scannerFilterState_v2";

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
  NCO: []
};

const MIN_PAGE_SIZE = 8;
const DEFAULT_PAGE_SIZE = 17;

function getDynamicPageSize() {
  const tbody = document.getElementById("scannerBody");
  if (!tbody) return DEFAULT_PAGE_SIZE;

  const rect = tbody.getBoundingClientRect();
  // Account for pagination bar (~44px), upcoming expiries bar (~34px), and bottom body padding (~16px)
  const bottomChromeHeight = 94;
  const availableHeight = window.innerHeight - rect.top - bottomChromeHeight;
  if (availableHeight <= 0) return MIN_PAGE_SIZE;

  const sampleRow = tbody.querySelector("tr");
  const rowHeight = sampleRow && sampleRow.offsetHeight >= 18 ? sampleRow.offsetHeight : 25;
  const computedRows = Math.floor(availableHeight / rowHeight);

  return Math.max(MIN_PAGE_SIZE, computedRows);
}

function formatINR(num) {
  return "₹" + Math.round(num).toLocaleString("en-IN");
}

function formatLtpChange(c) {
  if (typeof c.ltpChangePct !== "number" || isNaN(c.ltpChangePct)) return "";
  const roundedPct = Math.round(c.ltpChangePct);
  const sign = roundedPct > 0 ? "+" : "";
  const cls = roundedPct > 0 ? "pos" : roundedPct < 0 ? "neg" : "";
  return ` <span class="ltp-chg ${cls}">(${sign}${roundedPct}%)</span>`;
}

function contractLabel(c) {
  return `${c.symbol} ${c.strike} ${c.type} ( Current Level: ${c.spot.toLocaleString("en-IN")})`;
}

function saveFilterState() {
  const state = { sortField, sortDir, currentPage };
  for (const id of FILTER_IDS) {
    const el = document.getElementById(id);
    if (el) state[id] = el.value;
  }
  try {
    sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch (_) {}
}

function restoreFilterState() {
  try {
    const raw = sessionStorage.getItem(STATE_KEY);
    if (!raw) return false;
    const state = JSON.parse(raw);

    if (state.equityExchangeFilter) {
      document.getElementById("equityExchangeFilter").value = state.equityExchangeFilter;
    }
    if (state.commodityExchangeFilter) {
      document.getElementById("commodityExchangeFilter").value = state.commodityExchangeFilter;
    }

    populateSymbolDropdown();
    if (
      state.symbolFilter &&
      [...document.getElementById("symbolFilter").options].some(o => o.value === state.symbolFilter)
    ) {
      document.getElementById("symbolFilter").value = state.symbolFilter;
    }

    if (state.expiryTypeFilter) {
      document.getElementById("expiryTypeFilter").value = state.expiryTypeFilter;
    }

    populateExpiryDateDropdown(false);
    if (
      state.expiryDateFilter &&
      [...document.getElementById("expiryDateFilter").options].some(o => o.value === state.expiryDateFilter)
    ) {
      document.getElementById("expiryDateFilter").value = state.expiryDateFilter;
    }

    for (const id of ["capitalInput", "optionTypeFilter", "minVolumeInput", "minOtmInput"]) {
      if (state[id] !== undefined) document.getElementById(id).value = state[id];
    }

    if (state.sortField === "maxProfit" || state.sortField === "strike") sortField = state.sortField;
    if (state.sortDir === "asc" || state.sortDir === "desc") sortDir = state.sortDir;
    if (typeof state.currentPage === "number" && state.currentPage >= 1) currentPage = state.currentPage;
    return true;
  } catch (_) {
    return false;
  }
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

function getWeeklySymbolSet() {
  const set = new Set();
  for (const c of activeContracts) {
    if (isWithinOneMonth(c.expiry) && hasValidLiquidity(c) && (c.expiryType || "MONTHLY") === "WEEKLY") {
      set.add(`${c.exchange}|${c.symbol}`);
    }
  }
  return set;
}

function matchesExpiryTypeFilter(c, selectedExpType, weeklySymbols) {
  const cType = c.expiryType || "MONTHLY";
  if (selectedExpType === "MONTHLY") {
    return cType === "MONTHLY";
  }
  // When WEEKLY is selected: include both WEEKLY and month-end MONTHLY expiries
  // for underlyings that trade weekly contracts (e.g., NIFTY, SENSEX).
  if (cType === "WEEKLY") return true;
  const symSet = weeklySymbols || getWeeklySymbolSet();
  return symSet.has(`${c.exchange}|${c.symbol}`);
}

function renderUpcomingExpiriesHtml() {
  const titleButtonHtml = `<span class="ticker-title-btn">Upcoming Expiries</span>`;
  if (!activeContracts || activeContracts.length === 0) {
    return `${titleButtonHtml} <span style="color:var(--muted);">None</span>`;
  }
  const seen = new Map();
  for (const c of activeContracts) {
    const dte = getDaysUntilExpiry(c.expiry);
    if (dte < 0 || dte > 7) continue;
    const key = `${c.expiry}|${c.exchange}|${c.symbol}|${c.expiryType || "MONTHLY"}`;
    if (!seen.has(key)) {
      seen.set(key, {
        expiry: c.expiry,
        exchange: c.exchange,
        symbol: c.symbol,
        expiryType: c.expiryType || "MONTHLY",
        dte
      });
    }
  }
  if (seen.size === 0) return `${titleButtonHtml} <span style="color:var(--muted);">None</span>`;

  const sortedItems = [...seen.values()].sort(
    (a, b) => a.dte - b.dte || a.exchange.localeCompare(b.exchange) || a.symbol.localeCompare(b.symbol)
  );
  const chipsHtml = sortedItems
    .map(item => {
      const isUrgent = item.dte <= 1;
      const dayBadge = item.dte === 0 ? "TODAY" : `${item.dte}d`;
      const displaySymbol = item.exchange === "MCX" ? `MCX ${item.symbol}` : item.symbol;
      return `<span class="expiry-chip ${isUrgent ? "urgent" : ""}" data-ex="${item.exchange}" data-sym="${item.symbol}" data-exptype="${item.expiryType}" data-expdate="${item.expiry}" title="Click to jump to ${displaySymbol} (${item.expiry})"><strong>${displaySymbol}</strong><span>${item.expiry}</span><span class="chip-days">${dayBadge}</span></span>`;
    })
    .join("");
  return `${titleButtonHtml} ${chipsHtml}`;
}

function bindExpiryChipClicks() {
  document.querySelectorAll(".expiry-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const ex = chip.dataset.ex;
      const sym = chip.dataset.sym;
      const expType = chip.dataset.exptype;
      const expDate = chip.dataset.expdate;
      const eqSelect = document.getElementById("equityExchangeFilter");
      const comSelect = document.getElementById("commodityExchangeFilter");
      if (ex === "NSE" || ex === "BSE") {
        eqSelect.value = ex;
        comSelect.value = "NONE";
      } else {
        comSelect.value = ex;
        eqSelect.value = "NONE";
      }
      populateSymbolDropdown();
      document.getElementById("symbolFilter").value = sym;
      document.getElementById("expiryTypeFilter").value = expType;
      populateExpiryDateDropdown(false);
      document.getElementById("expiryDateFilter").value = expDate;
      currentPage = 1;
      showAutoNotice("");
      renderScanner();
    });
  });
}

function refreshUpcomingExpiriesTicker(animateFade) {
  const tickerEl = document.getElementById("upcomingExpiriesTicker");
  const html = renderUpcomingExpiriesHtml();
  if (!animateFade) {
    tickerEl.innerHTML = html;
    bindExpiryChipClicks();
    return;
  }
  tickerEl.classList.add("fading");
  setTimeout(() => {
    tickerEl.innerHTML = html;
    bindExpiryChipClicks();
    tickerEl.classList.remove("fading");
  }, 650);
}

function hasValidLiquidity(c) {
  if (typeof c.oi === "number" && c.oi <= 0) return false;
  if (c.exchange === "MCX" || c.exchange === "NCO") {
    if ((c.volume || 0) < 15) return false;
    if (typeof c.oi === "number" && c.oi < 5) return false;
  }
  return true;
}

function getAllowedExchanges() {
  const eqVal = document.getElementById("equityExchangeFilter").value;
  const comVal = document.getElementById("commodityExchangeFilter").value;
  const allowed = new Set();
  if (eqVal === "ALL_EQ") {
    allowed.add("NSE");
    allowed.add("BSE");
  } else if (eqVal !== "NONE") {
    allowed.add(eqVal);
  }
  if (comVal === "ALL_COM") {
    allowed.add("MCX");
    allowed.add("NCO");
  } else if (comVal !== "NONE") {
    allowed.add(comVal);
  }
  return allowed;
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

function updateUnifiedStatusBadge(naCount, totalShown) {
  const badge = document.getElementById("dataModeBadge");
  if (!activeContracts || activeContracts.length === 0 || !lastUpdatedAtIst) {
    badge.className = "badge offline";
    badge.textContent = "DATA: N/A";
    return;
  }
  if (naCount > 0) {
    badge.className = "badge warn-na";
    badge.textContent = `⚠ UPDATED ${lastUpdatedAtIst} • Margin N/A for ${naCount}/${totalShown} strike(s) (off-hours)`;
  } else {
    badge.className = "badge live-ok";
    badge.textContent = `LIVE DATA • UPDATED ${lastUpdatedAtIst}`;
  }
}

function updatePaginationControls(totalRows, pageSize) {
  const totalPages = Math.max(1, Math.ceil(totalRows / pageSize));
  if (currentPage > totalPages) currentPage = totalPages;
  if (currentPage < 1) currentPage = 1;
  const startIdx = totalRows === 0 ? 0 : (currentPage - 1) * pageSize + 1;
  const endIdx = Math.min(totalRows, currentPage * pageSize);
  document.getElementById("pageRangeInfo").textContent = `Showing ${startIdx}–${endIdx} of ${totalRows} strike(s)`;
  document.getElementById("pageNumberInfo").textContent = `Page ${currentPage} of ${totalPages}`;
  document.getElementById("prevPageBtn").disabled = currentPage <= 1 || totalRows === 0;
  document.getElementById("nextPageBtn").disabled = currentPage >= totalPages || totalRows === 0;
}

function populateSymbolDropdown() {
  const allowedEx = getAllowedExchanges();
  const symbolSelect = document.getElementById("symbolFilter");
  const currentVal = symbolSelect.value;
  const baselineSymbols = [];
  for (const ex of allowedEx) {
    for (const sym of DEFAULT_SYMBOLS_BY_EXCHANGE[ex] || []) {
      if (!baselineSymbols.includes(sym)) baselineSymbols.push(sym);
    }
  }
  const dynamicSymbols = activeContracts
    .filter(c => allowedEx.has(c.exchange) && isWithinOneMonth(c.expiry) && hasValidLiquidity(c))
    .map(c => c.symbol);
  const symbols = [...new Set([...baselineSymbols, ...dynamicSymbols])];
  symbolSelect.innerHTML =
    `<option value="ALL">Contracts</option>` + symbols.map(s => `<option value="${s}">${s}</option>`).join("");
  symbolSelect.value = symbols.includes(currentVal) ? currentVal : "ALL";
}

function populateExpiryDateDropdown(preserveSelection) {
  const allowedEx = getAllowedExchanges();
  const selectedSym = document.getElementById("symbolFilter").value;
  const selectedExpType = document.getElementById("expiryTypeFilter").value;
  const dateSelect = document.getElementById("expiryDateFilter");
  const prevVal = dateSelect.value;
  const weeklySymbols = getWeeklySymbolSet();
  const dates = [
    ...new Set(
      activeContracts
        .filter(
          c =>
            isWithinOneMonth(c.expiry) &&
            hasValidLiquidity(c) &&
            allowedEx.has(c.exchange) &&
            (selectedSym === "ALL" || c.symbol === selectedSym) &&
            matchesExpiryTypeFilter(c, selectedExpType, weeklySymbols)
        )
        .map(c => c.expiry)
    )
  ].sort();
  if (dates.length === 0) {
    dateSelect.innerHTML = `<option value="NONE">N/A</option>`;
    return;
  }
  dateSelect.innerHTML = dates.map(d => `<option value="${d}">${d}</option>`).join("");
  dateSelect.value = preserveSelection && dates.includes(prevVal) ? prevVal : dates[0];
}

function syncDependentFilters(changedControlId) {
  let noticeMessages = [];
  const eqSelect = document.getElementById("equityExchangeFilter");
  const comSelect = document.getElementById("commodityExchangeFilter");
  const symSelect = document.getElementById("symbolFilter");
  const expSelect = document.getElementById("expiryTypeFilter");

  if (changedControlId === "equityExchangeFilter" && eqSelect.value !== "NONE" && comSelect.value !== "NONE") {
    comSelect.value = "NONE";
    noticeMessages.push(
      `Auto-set Commodity Exchange to NONE to show ${eqSelect.value === "ALL_EQ" ? "Equity Exchanges" : eqSelect.value}.`
    );
  } else if (changedControlId === "commodityExchangeFilter" && comSelect.value !== "NONE" && eqSelect.value !== "NONE") {
    eqSelect.value = "NONE";
    noticeMessages.push(
      `Auto-set Equity Exchange to NONE to show ${comSelect.value === "ALL_COM" ? "Commodity Exchanges" : comSelect.value}.`
    );
  }
  if (eqSelect.value === "NONE" && comSelect.value === "NONE") {
    if (changedControlId === "equityExchangeFilter") {
      comSelect.value = "ALL_COM";
      noticeMessages.push("Auto-selected Commodity Exchanges because Equity was set to NONE.");
    } else {
      eqSelect.value = "ALL_EQ";
      noticeMessages.push("Auto-selected Equity Exchanges because Commodity was set to NONE.");
    }
  }
  if (changedControlId !== "expiryDateFilter") populateSymbolDropdown();

  const allowedEx = getAllowedExchanges();
  const selectedSym = symSelect.value;
  if (["equityExchangeFilter", "commodityExchangeFilter", "symbolFilter", "init"].includes(changedControlId)) {
    expSelect.value = "WEEKLY";
  }
  const selectedExp = expSelect.value;
  const weeklySymbols = getWeeklySymbolSet();
  const matchingScope = activeContracts.filter(
    c =>
      isWithinOneMonth(c.expiry) &&
      hasValidLiquidity(c) &&
      allowedEx.has(c.exchange) &&
      (selectedSym === "ALL" || c.symbol === selectedSym)
  );
  if (matchingScope.length > 0 && !matchingScope.some(c => matchesExpiryTypeFilter(c, selectedExp, weeklySymbols))) {
    const hasMonthly = matchingScope.some(c => (c.expiryType || "MONTHLY") === "MONTHLY");
    const hasWeekly = matchingScope.some(c => (c.expiryType || "MONTHLY") === "WEEKLY");
    const targetLabel = selectedSym !== "ALL" ? selectedSym : "selected exchange";
    if (selectedExp === "WEEKLY" && hasMonthly) {
      expSelect.value = "MONTHLY";
      noticeMessages.push(`Auto-switched Expiry Type to Monthly because ${targetLabel} does not have Weekly expiries.`);
    } else if (selectedExp === "MONTHLY" && hasWeekly) {
      expSelect.value = "WEEKLY";
      noticeMessages.push(`Auto-switched Expiry Type to Weekly because ${targetLabel} only has Weekly expiries available.`);
    }
  }
  populateExpiryDateDropdown(changedControlId === "expiryDateFilter");
  showAutoNotice(noticeMessages.join(" "));
}

function findFarOtmOpposite(bestContract, capital, minVol, minOtm) {
  const targetType = bestContract.type === "CE" ? "PE" : "CE";
  const reasonableVolThreshold = Math.max(minVol, 100);
  const sameChainOpposite = activeContracts.filter(
    c =>
      c.exchange === bestContract.exchange &&
      c.symbol === bestContract.symbol &&
      c.expiry === bestContract.expiry &&
      c.type === targetType &&
      hasValidLiquidity(c) &&
      c.otmPct >= minOtm
  );
  if (sameChainOpposite.length === 0) return null;
  const affordable = sameChainOpposite.filter(
    c => c.marginStatus !== "FAILED" && c.totalMarginPerLot > 0 && Math.floor(capital / c.totalMarginPerLot) > 0
  );
  const pool = affordable.length > 0 ? affordable : sameChainOpposite;
  let liquidList = pool.filter(c => c.volume >= reasonableVolThreshold);
  if (liquidList.length === 0) liquidList = pool.filter(c => c.volume >= Math.max(1, minVol));
  if (liquidList.length === 0) liquidList = pool;
  liquidList.sort((a, b) => b.otmPct - a.otmPct || b.volume - a.volume);
  const chosen = liquidList[0];
  const hasMargin = chosen.marginStatus !== "FAILED" && chosen.totalMarginPerLot > 0;
  const premiumPerLot = chosen.ltp * chosen.lotSize;
  const sellableLots = hasMargin ? Math.floor(capital / chosen.totalMarginPerLot) : 0;
  return {
    ...chosen,
    targetType,
    hasMargin,
    sellableLots,
    maxProfit: hasMargin ? sellableLots * premiumPerLot : 0,
    roiPct: hasMargin ? (premiumPerLot / chosen.totalMarginPerLot) * 100 : 0
  };
}

function updateHeaderSpotLevel(referenceContract) {
  const spotEl = document.getElementById("headerSpotLevel");
  if (!referenceContract || typeof referenceContract.spot !== "number") {
    spotEl.textContent = "";
    return;
  }
  spotEl.textContent = `${referenceContract.symbol} CURRENT LEVEL: ${referenceContract.spot.toLocaleString("en-IN")}`;
}

function renderTopBannerPending(titleText, descText) {
  const card = document.getElementById("topPickCard");
  card.classList.add("pending-state");
  document.getElementById("topPickTitle").textContent = titleText;
  document.getElementById("topPickDesc").innerHTML = descText ? `<span class="dash-sep"> - </span>${descText}` : "";
  document.getElementById("lastLiquidPeRow").style.display = "none";
  document.getElementById("topPickStats").innerHTML =
    `<div class="stat-box"><span>Margin / Lot</span><strong>--</strong></div>` +
    `<div class="stat-box"><span>Max Profit</span><strong>--</strong></div>` +
    `<div class="stat-box"><span>Yield / Lot</span><strong>--</strong></div>`;
}

function updateSortHeaders() {
  const contractTh = document.getElementById("contractHeader");
  const maxProfitTh = document.getElementById("maxProfitHeader");
  if (sortField === "strike") {
    contractTh.textContent = `Contract / Strike ${sortDir === "asc" ? "▲" : "▼"}`;
    maxProfitTh.textContent = "Max Profit (₹)";
  } else {
    contractTh.textContent = "Contract / Strike";
    maxProfitTh.textContent = `Max Profit (₹) ${sortDir === "asc" ? "▲" : "▼"}`;
  }
}

function renderScanner() {
  saveFilterState();
  const card = document.getElementById("topPickCard");
  if (!activeContracts || activeContracts.length === 0) {
    updateUnifiedStatusBadge(0, 0);
    updatePaginationControls(0, getDynamicPageSize());
    updateHeaderSpotLevel(null);
    renderTopBannerPending("No Live Market Data Loaded", "Run the GitHub Action workflow to populate data.json.");
    document.getElementById("scannerBody").innerHTML =
      `<tr><td colspan="13" style="text-align:center; color:var(--muted); padding:20px;">No contracts loaded.</td></tr>`;
    return;
  }

  const capital = parseFloat(document.getElementById("capitalInput").value) || 0;
  const allowedEx = getAllowedExchanges();
  const symFilter = document.getElementById("symbolFilter").value;
  const expTypeFilter = document.getElementById("expiryTypeFilter").value;
  const expDateFilter = document.getElementById("expiryDateFilter").value;
  const typeFilter = document.getElementById("optionTypeFilter").value;
  const minVol = parseInt(document.getElementById("minVolumeInput").value, 10) || 0;
  const minOtm = Math.max(5.0, parseFloat(document.getElementById("minOtmInput").value) || 5.0);
  const weeklySymbols = getWeeklySymbolSet();

  const validEvaluated = [];
  const failedCandidates = [];
  for (const c of activeContracts) {
    if (!isWithinOneMonth(c.expiry) || !hasValidLiquidity(c) || !allowedEx.has(c.exchange)) continue;
    if (symFilter !== "ALL" && c.symbol !== symFilter) continue;
    if (!matchesExpiryTypeFilter(c, expTypeFilter, weeklySymbols)) continue;
    if (expDateFilter && expDateFilter !== "NONE" && c.expiry !== expDateFilter) continue;
    if (typeFilter !== "BOTH" && c.type !== typeFilter) continue;
    if (c.volume < minVol || c.otmPct < minOtm) continue;

    const premiumPerLot = c.ltp * c.lotSize;
    const marginPerLot = c.totalMarginPerLot;
    if (c.marginStatus === "FAILED" || !marginPerLot || marginPerLot <= 0) {
      failedCandidates.push({
        ...c,
        expiryType: c.expiryType || "MONTHLY",
        premiumPerLot,
        sellableLots: 0,
        totalMaxProfit: -1,
        roiPct: -1,
        isFailed: true
      });
      continue;
    }
    const sellableLots = Math.floor(capital / marginPerLot);
    validEvaluated.push({
      ...c,
      expiryType: c.expiryType || "MONTHLY",
      premiumPerLot,
      sellableLots,
      totalMaxProfit: sellableLots * premiumPerLot,
      roiPct: (premiumPerLot / marginPerLot) * 100,
      isFailed: false
    });
  }

  const bestRanked = [...validEvaluated].sort((a, b) => b.totalMaxProfit - a.totalMaxProfit || b.roiPct - a.roiPct);
  failedCandidates.sort((a, b) => b.premiumPerLot - a.premiumPerLot);

  const tbody = document.getElementById("scannerBody");
  const lastPeRowEl = document.getElementById("lastLiquidPeRow");
  const totalMatchingCount = validEvaluated.length + failedCandidates.length;
  updateUnifiedStatusBadge(failedCandidates.length, totalMatchingCount);

  const spotRef =
    bestRanked[0] ||
    failedCandidates[0] ||
    activeContracts.find(c => allowedEx.has(c.exchange) && (symFilter === "ALL" || c.symbol === symFilter));
  updateHeaderSpotLevel(spotRef);

  if (totalMatchingCount === 0) {
    updatePaginationControls(0, getDynamicPageSize());
    renderTopBannerPending(
      "No Matching Contracts for Selected Filters",
      "Try lowering Min Volume or adjusting Expiry Date / Option Type."
    );
    tbody.innerHTML =
      `<tr><td colspan="13" style="text-align:center; color:var(--muted); padding:20px;">No matching strikes found.</td></tr>`;
    return;
  }

  const affordableContracts = bestRanked.filter(v => v.sellableLots > 0);
  if (affordableContracts.length === 0) {
    if (bestRanked.length > 0) {
      const cheapest = [...bestRanked].sort((a, b) => a.totalMarginPerLot - b.totalMarginPerLot)[0];
      renderTopBannerPending(
        "Insufficient Margin for Selected Contracts",
        `Lowest margin contract (${contractLabel(cheapest)}) requires ${formatINR(cheapest.totalMarginPerLot)} per lot.`
      );
    } else {
      renderTopBannerPending(
        "N/A — Margin data unavailable (off-hours / awaiting live session)",
        `Option chain data for ${contractLabel(failedCandidates[0])} and matching strikes is displayed below.`
      );
    }
  } else {
    card.classList.remove("pending-state");
    const best = affordableContracts[0];
    updateHeaderSpotLevel(best);
    document.getElementById("topPickTitle").textContent = `Best Pick: Sell ${best.sellableLots} Lot(s) of ${contractLabel(best)}`;
    document.getElementById("topPickDesc").innerHTML =
      `<span class="dash-sep"> - </span>Expiry: ${best.expiry} (${best.expiryType}) • Lot Size: ${best.lotSize} • OI: ${(best.oi || 0).toLocaleString("en-IN")} • Vol: ${best.volume.toLocaleString("en-IN")} • LTP: ₹${best.ltp.toFixed(2)}${formatLtpChange(best)} • ${best.otmPct.toFixed(2)}% OTM.`;
    document.getElementById("topPickStats").innerHTML =
      `<div class="stat-box"><span>Margin / Lot</span><strong>${formatINR(best.totalMarginPerLot)}</strong></div>` +
      `<div class="stat-box"><span>Max Profit (${best.sellableLots} Lots)</span><strong style="color:var(--green)">${formatINR(best.totalMaxProfit)}</strong></div>` +
      `<div class="stat-box"><span>Yield / Lot</span><strong>${best.roiPct.toFixed(2)}%</strong></div>`;

    const farOpp = findFarOtmOpposite(best, capital, minVol, minOtm);
    if (farOpp) {
      const headingPrefix = `Far OTM ${farOpp.targetType}`;
      lastPeRowEl.style.display = "flex";
      if (farOpp.hasMargin && farOpp.sellableLots > 0) {
        document.getElementById("lastLiquidPeTitle").textContent =
          `${headingPrefix}: Sell ${farOpp.sellableLots} Lot(s) of ${contractLabel(farOpp)}`;
        document.getElementById("lastLiquidPeDesc").innerHTML =
          `<span class="dash-sep"> - </span>Expiry: ${farOpp.expiry} (${farOpp.expiryType}) • Lot Size: ${farOpp.lotSize} • OI: ${(farOpp.oi || 0).toLocaleString("en-IN")} • Vol: ${farOpp.volume.toLocaleString("en-IN")} • LTP: ₹${farOpp.ltp.toFixed(2)}${formatLtpChange(farOpp)} • ${farOpp.otmPct.toFixed(2)}% OTM.`;
        document.getElementById("lastLiquidPeStats").innerHTML =
          `<div class="stat-box"><strong>${formatINR(farOpp.totalMarginPerLot)}</strong></div>` +
          `<div class="stat-box"><strong style="color:var(--accent)">${formatINR(farOpp.maxProfit)}</strong></div>` +
          `<div class="stat-box"><strong>${farOpp.roiPct.toFixed(2)}%</strong></div>`;
      } else {
        document.getElementById("lastLiquidPeTitle").textContent = `${headingPrefix}: ${contractLabel(farOpp)}`;
        document.getElementById("lastLiquidPeDesc").innerHTML =
          `<span class="dash-sep"> - </span>Expiry: ${farOpp.expiry} (${farOpp.expiryType}) • Lot Size: ${farOpp.lotSize} • OI: ${(farOpp.oi || 0).toLocaleString("en-IN")} • Vol: ${farOpp.volume.toLocaleString("en-IN")} • LTP: ₹${farOpp.ltp.toFixed(2)}${formatLtpChange(farOpp)} • ${farOpp.otmPct.toFixed(2)}% OTM (Margin N/A off-hours).`;
        document.getElementById("lastLiquidPeStats").innerHTML =
          `<div class="stat-box"><strong>--</strong></div>` +
          `<div class="stat-box"><strong>--</strong></div>` +
          `<div class="stat-box"><strong>--</strong></div>`;
      }
    } else {
      lastPeRowEl.style.display = "none";
    }
  }

  const sortedValid = [...validEvaluated].sort((a, b) => {
    if (sortField === "strike") {
      const diff = a.strike - b.strike || a.symbol.localeCompare(b.symbol);
      return sortDir === "asc" ? diff : -diff;
    }
    const diff = a.totalMaxProfit - b.totalMaxProfit || a.roiPct - b.roiPct;
    return sortDir === "asc" ? diff : -diff;
  });

  const sortedFailed = [...failedCandidates].sort((a, b) => {
    if (sortField === "strike") {
      const diff = a.strike - b.strike || a.symbol.localeCompare(b.symbol);
      return sortDir === "asc" ? diff : -diff;
    }
    const diff = a.premiumPerLot - b.premiumPerLot;
    return sortDir === "asc" ? diff : -diff;
  });

  const displayList = [...sortedValid, ...sortedFailed];
  updateSortHeaders();
  const pageSize = getDynamicPageSize();
  updatePaginationControls(displayList.length, pageSize);
  const pageSlice = displayList.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  tbody.innerHTML = pageSlice
    .map(row => {
      if (row.isFailed) {
        return `<tr class="row-failed"><td>${row.exchange}</td><td>${row.symbol} ${row.strike} <span class="${row.type === "CE" ? "pill-ce" : "pill-pe"}">${row.type}</span></td><td>${row.expiry} <span class="tag-exp ${row.expiryType === "MONTHLY" ? "tag-monthly" : ""}">${row.expiryType}</span></td><td>${row.spot.toLocaleString("en-IN")}</td><td>${row.otmPct.toFixed(2)}%</td><td>₹${row.ltp.toFixed(2)}${formatLtpChange(row)}</td><td>${typeof row.oi === "number" ? row.oi.toLocaleString("en-IN") : "N/A"}</td><td>${row.volume.toLocaleString("en-IN")}</td><td>${row.lotSize}</td><td class="na-cell">N/A</td><td class="na-cell">N/A</td><td class="na-cell">N/A</td><td class="na-cell">N/A</td></tr>`;
      }
      const src = row.marginSource || "LIVE";
      const breakdownTooltip = `SPAN ${formatINR(row.spanMargin || 0)} + ELM ${formatINR(row.exposureMargin || 0)}`;
      return `<tr><td>${row.exchange}</td><td>${row.symbol} ${row.strike} <span class="${row.type === "CE" ? "pill-ce" : "pill-pe"}">${row.type}</span></td><td>${row.expiry} <span class="tag-exp ${row.expiryType === "MONTHLY" ? "tag-monthly" : ""}">${row.expiryType}</span></td><td>${row.spot.toLocaleString("en-IN")}</td><td>${row.otmPct.toFixed(2)}%</td><td>₹${row.ltp.toFixed(2)}${formatLtpChange(row)}</td><td>${typeof row.oi === "number" ? row.oi.toLocaleString("en-IN") : "N/A"}</td><td>${row.volume.toLocaleString("en-IN")}</td><td>${row.lotSize}</td><td title="${breakdownTooltip}"><span class="margin-hover">${formatINR(row.totalMarginPerLot)}</span> <span class="tag-src ${src !== "LIVE" ? "cached" : ""}">${src}</span></td><td>${row.sellableLots}</td><td class="highlight-profit">${formatINR(row.totalMaxProfit)}</td><td>${row.roiPct.toFixed(2)}%</td></tr>`;
    })
    .join("");
}

const DATA_CACHE_KEY = "scannerLastPayload_v1";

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

let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    renderScanner();
  }, 150);
});

async function initData() {
  const hadCache = loadCachedPayload();
  if (!restoreFilterState()) {
    syncDependentFilters("init");
  }
  if (hadCache) {
    renderScanner();
    refreshUpcomingExpiriesTicker(false);
  }

  try {
    await fetchFreshData();
    if (!restoreFilterState()) {
      syncDependentFilters("init");
    }
    renderScanner();
    refreshUpcomingExpiriesTicker(false);
  } catch (_) {
    if (!hadCache) {
      activeContracts = [];
      lastUpdatedAtIst = "";
      renderScanner();
      refreshUpcomingExpiriesTicker(false);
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
  } catch (_) {}
}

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

["capitalInput", "minVolumeInput", "minOtmInput"].forEach(id => {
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

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) silentBackgroundRefresh();
});

initData();
setInterval(() => refreshUpcomingExpiriesTicker(true), 10000);
setInterval(silentBackgroundRefresh, 60000);

const WORKFLOW_FILE = "update-chain.yaml"; // <-- Match your exact .github/workflows/<filename>.yml
const GH_PAT_KEY = "gh_actions_trigger_pat_v2";
const GH_API_BASE = ["https://", "api.", "github", ".com"].join("");
const GH_RAW_BASE = ["https://", "raw.", "githubusercontent", ".com"].join("");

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
  const activeWf = (data.workflows || []).find(w => w.state === "active");
  if (!activeWf) {
    throw new Error("No active GitHub Actions workflow found in this repository.");
  }
  return activeWf.id;
}

async function triggerWorkflowRefresh() {
  const btn = document.getElementById("manualRefreshBtn");
  const host = window.location.hostname;
  const owner = host.endsWith(".github.io") ? host.split(".")[0] : "";
  const repo = host.endsWith(".github.io") ? window.location.pathname.split("/").filter(Boolean)[0] : "";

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

document.getElementById("manualRefreshBtn").addEventListener("click", triggerWorkflowRefresh);
