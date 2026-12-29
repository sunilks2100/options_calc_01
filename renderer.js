function getAvailableTableBodyHeight() {
  const tableWrap = document.querySelector(".table-wrap");
  if (!tableWrap) return DEFAULT_PAGE_SIZE * 25;

  const rect = tableWrap.getBoundingClientRect();
  const fixedChromeHeight = 139;
  const availableBodyHeight = window.innerHeight - rect.top - fixedChromeHeight;
  return Math.max(MIN_PAGE_SIZE * 25, availableBodyHeight);
}

function getDynamicPageSize() {
  const availableBodyHeight = getAvailableTableBodyHeight();
  const standardRowHeight = 25;
  const computedRows = Math.floor(availableBodyHeight / standardRowHeight);
  return Math.max(MIN_PAGE_SIZE, computedRows);
}

function buildExpiryChipsHtml(items) {
  return items
    .map(item => {
      const isUrgent = item.dte <= 1;
      const dayBadge = item.dte === 0 ? "TODAY" : `${item.dte}d`;
      const displaySymbol =
        item.exchange === "MCX" || item.exchange === "NCO"
          ? `${item.exchange} ${item.symbol}`
          : item.symbol;
      return `<span class="expiry-chip ${isUrgent ? "urgent" : ""}" data-ex="${item.exchange}" data-sym="${item.symbol}" data-exptype="${item.expiryType}" data-expdate="${item.expiry}" title="Click to jump to ${displaySymbol} (${item.expiry})"><strong>${displaySymbol}</strong><span>${item.expiry}</span><span class="chip-days">${dayBadge}</span></span>`;
    })
    .join("");
}

function renderUpcomingExpiriesHtml() {
  if (!activeContracts || activeContracts.length === 0) {
    return `<div class="expiry-line-track"><span style="color:var(--muted);">No upcoming expiries within 7 days</span></div>`;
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

  if (seen.size === 0) {
    return `<div class="expiry-line-track"><span style="color:var(--muted);">No upcoming expiries within 7 days</span></div>`;
  }

  const allItems = [...seen.values()];

  const nseItems = allItems
    .filter(item => item.exchange === "NSE")
    .sort((a, b) => a.dte - b.dte || a.symbol.localeCompare(b.symbol));
  const bseItems = allItems
    .filter(item => item.exchange === "BSE")
    .sort((a, b) => a.dte - b.dte || a.symbol.localeCompare(b.symbol));
  const line1Items = [...nseItems, ...bseItems];

  const line2Items = allItems
    .filter(item => item.exchange === "MCX" || item.exchange === "NCO")
    .sort((a, b) => a.dte - b.dte || a.exchange.localeCompare(b.exchange) || a.symbol.localeCompare(b.symbol));

  const lines = new Array();
  if (line1Items.length > 0) {
    lines.push(
      `<div class="expiry-line-track"><div class="expiry-swing-row equity-row">${buildExpiryChipsHtml(line1Items)}</div></div>`
    );
  }
  if (line2Items.length > 0) {
    lines.push(
      `<div class="expiry-line-track"><div class="expiry-swing-row commodity-row">${buildExpiryChipsHtml(line2Items)}</div></div>`
    );
  }

  return lines.join("");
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
      const prevSide = activeMarketSide;

      if (ex === "NSE" || ex === "BSE") {
        activeMarketSide = "EQUITY";
        eqSelect.value = ex;
        comSelect.value = "ALL_COM";
      } else {
        activeMarketSide = "COMMODITY";
        comSelect.value = ex;
        eqSelect.value = "ALL_EQ";
      }

      if (activeMarketSide !== prevSide) {
        userModifiedVolume = false;
        document.getElementById("minVolumeInput").value = getDefaultVolumeForSide(activeMarketSide);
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

function refreshUpcomingExpiriesTicker() {
  const tickerEl = document.getElementById("upcomingExpiriesTicker");
  tickerEl.innerHTML = renderUpcomingExpiriesHtml();
  bindExpiryChipClicks();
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

function updateViewModeUI(totalRows, pageSize) {
  const scrollContainer = document.getElementById("tableScrollContainer");
  const pagingBtn = document.getElementById("pagingModeBtn");
  const scrollBtn = document.getElementById("scrollModeBtn");
  const paginationControls = document.getElementById("paginationControls");
  const pageRangeInfo = document.getElementById("pageRangeInfo");

  const isScroll = viewMode === "SCROLL";
  pagingBtn.classList.toggle("active", !isScroll);
  scrollBtn.classList.toggle("active", isScroll);

  if (isScroll) {
    scrollContainer.classList.add("scroll-active");
    scrollContainer.style.maxHeight = `${getAvailableTableBodyHeight() + 30}px`;
    paginationControls.style.visibility = "hidden";
    document.getElementById("prevPageBtn").disabled = true;
    document.getElementById("nextPageBtn").disabled = true;
    pageRangeInfo.textContent = totalRows === 0 ? "Showing 0 strikes" : `Showing all ${totalRows} strike(s)`;
    return;
  }

  scrollContainer.classList.remove("scroll-active");
  scrollContainer.style.maxHeight = "";
  paginationControls.style.visibility = "visible";

  const totalPages = Math.max(1, Math.ceil(totalRows / pageSize));
  if (currentPage > totalPages) currentPage = totalPages;
  if (currentPage < 1) currentPage = 1;
  const startIdx = totalRows === 0 ? 0 : (currentPage - 1) * pageSize + 1;
  const endIdx = Math.min(totalRows, currentPage * pageSize);
  pageRangeInfo.textContent = `Showing ${startIdx}–${endIdx} of ${totalRows} strike(s)`;
  document.getElementById("pageNumberInfo").textContent = `Page ${currentPage} of ${totalPages}`;
  document.getElementById("prevPageBtn").disabled = currentPage <= 1 || totalRows === 0;
  document.getElementById("nextPageBtn").disabled = currentPage >= totalPages || totalRows === 0;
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

function formatSortableHeaderHtml(labelText, isActive) {
  if (isActive) {
    const arrow = sortDir === "asc" ? "▲" : "▼";
    return `${labelText} <span class="sort-icon active">${arrow}</span>`;
  }
  return `${labelText} <span class="sort-icon empty">▽</span>`;
}

function updateSortHeaders() {
  document.getElementById("contractHeader").innerHTML = formatSortableHeaderHtml("Contract / Strike", sortField === "strike");
  document.getElementById("expiryHeader").innerHTML = formatSortableHeaderHtml("Expiry Date", sortField === "expiry");
  document.getElementById("otmHeader").innerHTML = formatSortableHeaderHtml("OTM %", sortField === "otm");
  document.getElementById("maxProfitHeader").innerHTML = formatSortableHeaderHtml("Max Profit (₹)", sortField === "maxProfit");
}

function compareRows(a, b, isFailedGroup) {
  if (sortField === "strike") {
    const diff = a.strike - b.strike || a.symbol.localeCompare(b.symbol);
    return sortDir === "asc" ? diff : -diff;
  }
  if (sortField === "expiry") {
    const diff = a.expiry.localeCompare(b.expiry) || a.symbol.localeCompare(b.symbol) || a.strike - b.strike;
    return sortDir === "asc" ? diff : -diff;
  }
  if (sortField === "otm") {
    const diff = a.otmPct - b.otmPct || a.symbol.localeCompare(b.symbol);
    return sortDir === "asc" ? diff : -diff;
  }
  if (isFailedGroup) {
    const diff = a.premiumPerLot - b.premiumPerLot;
    return sortDir === "asc" ? diff : -diff;
  }
  const diff = a.totalMaxProfit - b.totalMaxProfit || a.roiPct - b.roiPct;
  return sortDir === "asc" ? diff : -diff;
}

function renderScanner() {
  saveFilterState();
  const card = document.getElementById("topPickCard");
  if (!activeContracts || activeContracts.length === 0) {
    updateUnifiedStatusBadge(0, 0);
    updateViewModeUI(0, getDynamicPageSize());
    updateHeaderSpotLevel(null);
    renderTopBannerPending("No Live Market Data Loaded", "Run the GitHub Action workflow to populate data.json.");
    document.getElementById("scannerBody").innerHTML =
      `<tr><td colspan="11" style="text-align:center; color:var(--muted); padding:20px;">No contracts loaded.</td></tr>`;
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

  const baseScope = activeContracts.filter(c => {
    if (!isWithinOneMonth(c.expiry) || !hasValidLiquidity(c) || !allowedEx.has(c.exchange)) return false;
    if (symFilter !== "ALL" && c.symbol !== symFilter) return false;
    if (!matchesExpiryTypeFilter(c, expTypeFilter, weeklySymbols)) return false;
    if (typeFilter !== "BOTH" && c.type !== typeFilter) return false;
    if (c.volume < minVol || c.otmPct < minOtm) return false;
    return true;
  });

  const nearestBySymbol = expDateFilter === "UPCOMING" ? getNearestExpiryBySymbol(baseScope) : null;

  const validEvaluated = new Array();
  const failedCandidates = new Array();
  for (const c of baseScope) {
    if (expDateFilter === "UPCOMING") {
      if (c.expiry !== nearestBySymbol.get(`${c.exchange}|${c.symbol}`)) continue;
    } else if (expDateFilter && expDateFilter !== "NONE" && c.expiry !== expDateFilter) {
      continue;
    }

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
    bestRanked.at(0) ||
    failedCandidates.at(0) ||
    activeContracts.find(c => allowedEx.has(c.exchange) && (symFilter === "ALL" || c.symbol === symFilter));
  updateHeaderSpotLevel(spotRef);

  if (totalMatchingCount === 0) {
    updateViewModeUI(0, getDynamicPageSize());
    renderTopBannerPending(
      "No Matching Contracts for Selected Filters",
      "Try lowering Min Volume or adjusting Expiry Date / Option Type."
    );
    tbody.innerHTML =
      `<tr><td colspan="11" style="text-align:center; color:var(--muted); padding:20px;">No matching strikes found.</td></tr>`;
    return;
  }

  const affordableContracts = bestRanked.filter(v => v.sellableLots > 0);
  if (affordableContracts.length === 0) {
    if (bestRanked.length > 0) {
      const cheapest = [...bestRanked].sort((a, b) => a.totalMarginPerLot - b.totalMarginPerLot).at(0);
      renderTopBannerPending(
        "Insufficient Margin for Selected Contracts",
        `Lowest margin contract (${contractLabel(cheapest)}) requires ${formatINR(cheapest.totalMarginPerLot)} per lot.`
      );
    } else {
      renderTopBannerPending(
        "N/A — Margin data unavailable (off-hours / awaiting live session)",
        `Option chain data for ${contractLabel(failedCandidates.at(0))} and matching strikes is displayed below.`
      );
    }
  } else {
    card.classList.remove("pending-state");
    const best = affordableContracts.at(0);
    updateHeaderSpotLevel(best);
    document.getElementById("topPickTitle").textContent = `Best Pick: Sell ${best.sellableLots} Lot(s) of ${contractLabel(best)}`;
    document.getElementById("topPickDesc").innerHTML =
      `<span class="dash-sep"> - </span>Expiry: ${best.expiry} (${best.expiryType}) • Lot Size: ${best.lotSize} • OI: ${(best.oi || 0).toLocaleString("en-IN")} • Vol: ${best.volume.toLocaleString("en-IN")} • LTP: ₹${best.ltp.toFixed(2)}${formatLtpChange(best)} • ${best.otmPct.toFixed(2)}% OTM.`;
    document.getElementById("topPickStats").innerHTML =
      `<div class="stat-box"><span>Margin / Lot</span><strong>${formatINR(best.totalMarginPerLot)}</strong></div>` +
      `<div class="stat-box"><span>Max Profit (${best.sellableLots} Lots)</span><strong style="color:var(--green)">${formatINR(best.totalMaxProfit)}</strong></div>` +
      `<div class="stat-box"><span>Yield / Lot</span><strong>${Math.round(best.roiPct)}%</strong></div>`;

    const bestOpp = findBestOppositeSide(best, validEvaluated, failedCandidates);
    if (bestOpp) {
      const headingPrefix = `Best ${bestOpp.targetType}`;
      lastPeRowEl.style.display = "flex";
      if (bestOpp.hasMargin && bestOpp.sellableLots > 0) {
        document.getElementById("lastLiquidPeTitle").textContent =
          `${headingPrefix}: Sell ${bestOpp.sellableLots} Lot(s) of ${contractLabel(bestOpp)}`;
        document.getElementById("lastLiquidPeDesc").innerHTML =
          `<span class="dash-sep"> - </span>Expiry: ${bestOpp.expiry} (${bestOpp.expiryType}) • Lot Size: ${bestOpp.lotSize} • OI: ${(bestOpp.oi || 0).toLocaleString("en-IN")} • Vol: ${bestOpp.volume.toLocaleString("en-IN")} • LTP: ₹${bestOpp.ltp.toFixed(2)}${formatLtpChange(bestOpp)} • ${bestOpp.otmPct.toFixed(2)}% OTM.`;
        document.getElementById("lastLiquidPeStats").innerHTML =
          `<div class="stat-box"><strong>${formatINR(bestOpp.totalMarginPerLot)}</strong></div>` +
          `<div class="stat-box"><strong style="color:var(--accent)">${formatINR(bestOpp.maxProfit)}</strong></div>` +
          `<div class="stat-box"><strong>${Math.round(bestOpp.roiPct)}%</strong></div>`;
      } else {
        document.getElementById("lastLiquidPeTitle").textContent = `${headingPrefix}: ${contractLabel(bestOpp)}`;
        document.getElementById("lastLiquidPeDesc").innerHTML =
          `<span class="dash-sep"> - </span>Expiry: ${bestOpp.expiry} (${bestOpp.expiryType}) • Lot Size: ${bestOpp.lotSize} • OI: ${(bestOpp.oi || 0).toLocaleString("en-IN")} • Vol: ${bestOpp.volume.toLocaleString("en-IN")} • LTP: ₹${bestOpp.ltp.toFixed(2)}${formatLtpChange(bestOpp)} • ${bestOpp.otmPct.toFixed(2)}% OTM (Margin N/A off-hours).`;
        document.getElementById("lastLiquidPeStats").innerHTML =
          `<div class="stat-box"><strong>--</strong></div>` +
          `<div class="stat-box"><strong>--</strong></div>` +
          `<div class="stat-box"><strong>--</strong></div>`;
      }
    } else {
      lastPeRowEl.style.display = "none";
    }
  }

  const sortedValid = [...validEvaluated].sort((a, b) => compareRows(a, b, false));
  const sortedFailed = [...failedCandidates].sort((a, b) => compareRows(a, b, true));

  const displayList = [...sortedValid, ...sortedFailed];
  updateSortHeaders();
  const pageSize = getDynamicPageSize();
  updateViewModeUI(displayList.length, pageSize);

  const rowsToRender =
    viewMode === "SCROLL"
      ? displayList
      : displayList.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  tbody.innerHTML = rowsToRender
    .map(row => {
      const lotTooltip = `Lot Size: ${row.lotSize} (${row.exchange})`;
      if (row.isFailed) {
        return `<tr class="row-failed"><td>${row.symbol} ${row.strike} <span class="${row.type === "CE" ? "pill-ce" : "pill-pe"}">${row.type}</span></td><td>${row.expiry} <span class="tag-exp ${row.expiryType === "MONTHLY" ? "tag-monthly" : ""}">${row.expiryType}</span></td><td class="col-spot">${row.spot.toLocaleString("en-IN")}</td><td class="col-otm">${row.otmPct.toFixed(2)}%</td><td class="col-ltp">₹${row.ltp.toFixed(2)}${formatLtpChange(row)}</td><td>${typeof row.oi === "number" ? row.oi.toLocaleString("en-IN") : "N/A"}</td><td>${row.volume.toLocaleString("en-IN")}</td><td class="na-cell">N/A</td><td class="na-cell" title="${lotTooltip}">N/A</td><td class="na-cell">N/A</td><td class="na-cell">N/A</td></tr>`;
      }
      const src = row.marginSource || "LIVE";
      const breakdownTooltip = `SPAN ${formatINR(row.spanMargin || 0)} + ELM ${formatINR(row.exposureMargin || 0)}`;
      const totalQty = row.sellableLots * row.lotSize;
      const lotsFullTooltip = `Lot Size: ${row.lotSize} • Total Qty (${row.sellableLots} lots): ${totalQty.toLocaleString("en-IN")}`;
      return `<tr><td>${row.symbol} ${row.strike} <span class="${row.type === "CE" ? "pill-ce" : "pill-pe"}">${row.type}</span></td><td>${row.expiry} <span class="tag-exp ${row.expiryType === "MONTHLY" ? "tag-monthly" : ""}">${row.expiryType}</span></td><td class="col-spot">${row.spot.toLocaleString("en-IN")}</td><td class="col-otm">${row.otmPct.toFixed(2)}%</td><td class="col-ltp">₹${row.ltp.toFixed(2)}${formatLtpChange(row)}</td><td>${typeof row.oi === "number" ? row.oi.toLocaleString("en-IN") : "N/A"}</td><td>${row.volume.toLocaleString("en-IN")}</td><td title="${breakdownTooltip}"><span class="margin-hover">${formatINR(row.totalMarginPerLot)}</span> <span class="tag-src ${src !== "LIVE" ? "cached" : ""}">${src}</span></td><td title="${lotsFullTooltip}"><span class="lots-hover">${row.sellableLots}</span></td><td class="highlight-profit">${formatINR(row.totalMaxProfit)}</td><td>${Math.round(row.roiPct)}%</td></tr>`;
    })
    .join("");
}
