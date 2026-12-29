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
  return true;
}

function getNearestExpiryBySymbol(contractsList) {
  const nearestMap = new Map();
  for (const c of contractsList) {
    const key = `${c.exchange}|${c.symbol}`;
    const existing = nearestMap.get(key);
    if (!existing || c.expiry < existing) {
      nearestMap.set(key, c.expiry);
    }
  }
  return nearestMap;
}

function getAllowedExchanges() {
  const eqVal = document.getElementById("equityExchangeFilter").value;
  const comVal = document.getElementById("commodityExchangeFilter").value;
  const allowed = new Set();

  if (activeMarketSide === "COMMODITY") {
    if (comVal === "ALL_COM") {
      allowed.add("MCX");
      allowed.add("NCO");
    } else {
      allowed.add(comVal);
    }
  } else {
    if (eqVal === "ALL_EQ") {
      allowed.add("NSE");
      allowed.add("BSE");
    } else {
      allowed.add(eqVal);
    }
  }
  return allowed;
}

function populateSymbolDropdown() {
  const allowedEx = getAllowedExchanges();
  const symbolSelect = document.getElementById("symbolFilter");
  const currentVal = symbolSelect.value;
  const baselineSymbols = new Array();
  for (const ex of allowedEx) {
    const symList = DEFAULT_SYMBOLS_BY_EXCHANGE[ex] || new Array();
    for (const sym of symList) {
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

  const upcomingOpt = `<option value="UPCOMING">Upcoming (Each)</option>`;
  const dateOpts = dates.map(d => `<option value="${d}">${d}</option>`).join("");
  dateSelect.innerHTML = upcomingOpt + dateOpts;

  if (selectedSym === "ALL") {
    dateSelect.value = preserveSelection && dates.includes(prevVal) ? prevVal : "UPCOMING";
  } else if (preserveSelection && (prevVal === "UPCOMING" || dates.includes(prevVal))) {
    dateSelect.value = prevVal;
  } else {
    dateSelect.value = dates.at(0);
  }
}

function restoreFilterState() {
  try {
    const raw = sessionStorage.getItem(STATE_KEY);
    if (!raw) return false;
    const state = JSON.parse(raw);

    if (state.activeMarketSide === "EQUITY" || state.activeMarketSide === "COMMODITY") {
      activeMarketSide = state.activeMarketSide;
    }
    if (state.viewMode === "PAGING" || state.viewMode === "SCROLL") {
      viewMode = state.viewMode;
    }
    if (typeof state.userModifiedVolume === "boolean") {
      userModifiedVolume = state.userModifiedVolume;
    }

    const eqSelect = document.getElementById("equityExchangeFilter");
    const comSelect = document.getElementById("commodityExchangeFilter");

    if (state.equityExchangeFilter && [...eqSelect.options].some(o => o.value === state.equityExchangeFilter)) {
      eqSelect.value = state.equityExchangeFilter;
    }
    if (state.commodityExchangeFilter && [...comSelect.options].some(o => o.value === state.commodityExchangeFilter)) {
      comSelect.value = state.commodityExchangeFilter;
    }

    if (eqSelect.value !== "ALL_EQ") activeMarketSide = "EQUITY";
    if (comSelect.value !== "ALL_COM") activeMarketSide = "COMMODITY";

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

    if (["maxProfit", "strike", "expiry", "otm"].includes(state.sortField)) sortField = state.sortField;
    if (state.sortDir === "asc" || state.sortDir === "desc") sortDir = state.sortDir;
    if (typeof state.currentPage === "number" && state.currentPage >= 1) currentPage = state.currentPage;
    return true;
  } catch (_) {
    return false;
  }
}

function syncDependentFilters(changedControlId) {
  let noticeMessages = new Array();
  const eqSelect = document.getElementById("equityExchangeFilter");
  const comSelect = document.getElementById("commodityExchangeFilter");
  const symSelect = document.getElementById("symbolFilter");
  const expSelect = document.getElementById("expiryTypeFilter");
  const volInput = document.getElementById("minVolumeInput");
  const prevMarketSide = activeMarketSide;

  if (changedControlId === "equityExchangeFilter") {
    activeMarketSide = "EQUITY";
    if (comSelect.value !== "ALL_COM") {
      comSelect.value = "ALL_COM";
      noticeMessages.push(
        `Reset Commodity Exch to Exchanges to show ${eqSelect.value === "ALL_EQ" ? "NSE + BSE" : eqSelect.value}.`
      );
    }
  } else if (changedControlId === "commodityExchangeFilter") {
    activeMarketSide = "COMMODITY";
    if (eqSelect.value !== "ALL_EQ") {
      eqSelect.value = "ALL_EQ";
      noticeMessages.push(
        `Reset Equity Exch to Exchanges to show ${comSelect.value === "ALL_COM" ? "MCX + NCO" : comSelect.value}.`
      );
    }
  } else if (changedControlId === "init") {
    activeMarketSide = "EQUITY";
    eqSelect.value = "ALL_EQ";
    comSelect.value = "ALL_COM";
  } else {
    if (eqSelect.value !== "ALL_EQ") activeMarketSide = "EQUITY";
    else if (comSelect.value !== "ALL_COM") activeMarketSide = "COMMODITY";
  }

  if (changedControlId === "init" || activeMarketSide !== prevMarketSide || !userModifiedVolume) {
    volInput.value = getDefaultVolumeForSide(activeMarketSide);
    if (activeMarketSide !== prevMarketSide) {
      userModifiedVolume = false;
    }
  }

  if (changedControlId !== "expiryDateFilter") {
    populateSymbolDropdown();
  }

  const allowedEx = getAllowedExchanges();
  const selectedSym = symSelect.value;

  if (["equityExchangeFilter", "commodityExchangeFilter", "symbolFilter", "init"].includes(changedControlId)) {
    expSelect.value = activeMarketSide === "COMMODITY" ? "MONTHLY" : "WEEKLY";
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

function findBestOppositeSide(bestContract, validEvaluated, failedCandidates) {
  const targetType = bestContract.type === "CE" ? "PE" : "CE";
  const sameScopeValid = validEvaluated
    .filter(c => c.type === targetType && c.sellableLots > 0)
    .sort((a, b) => b.totalMaxProfit - a.totalMaxProfit || b.roiPct - a.roiPct);

  if (sameScopeValid.length > 0) {
    const chosen = sameScopeValid.at(0);
    return {
      ...chosen,
      targetType,
      hasMargin: true,
      maxProfit: chosen.totalMaxProfit
    };
  }

  const sameScopeFailed = failedCandidates
    .filter(c => c.type === targetType)
    .sort((a, b) => b.premiumPerLot - a.premiumPerLot);

  if (sameScopeFailed.length > 0) {
    const chosen = sameScopeFailed.at(0);
    return {
      ...chosen,
      targetType,
      hasMargin: false,
      sellableLots: 0,
      maxProfit: 0,
      roiPct: 0
    };
  }

  return null;
}
