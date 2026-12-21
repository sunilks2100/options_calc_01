import os
import io
import gzip
import json
import time
import datetime
import requests

ACCESS_TOKEN = os.environ["UPSTOX_ACCESS_TOKEN"].strip()
EVENT_NAME = os.environ.get("GITHUB_EVENT_NAME", "schedule").strip()

HEADERS = {
    "Authorization": f"Bearer {ACCESS_TOKEN}",
    "Accept": "application/json",
    "Content-Type": "application/json",
}

MAX_DAYS_TO_EXPIRY = 31
MIN_OTM_PCT = 5.0  # Strictly >= 5% away from spot, no upper ceiling

MCX_MIN_VOLUME = 15
MCX_MIN_OI = 5

MCX_PRICE_MULTIPLIERS = {
    "GOLD": 100,        # 1 kg quoted per 10g -> 100 units
    "GOLDM": 10,        # 100g quoted per 10g -> 10 units
    "SILVER": 30,       # 30 kg quoted per 1 kg -> 30 units
    "SILVERM": 5,       # 5 kg quoted per 1 kg -> 5 units
    "CRUDEOIL": 100,    # 100 barrels quoted per 1 bbl -> 100 units
    "CRUDEOILM": 10,    # 10 barrels quoted per 1 bbl -> 10 units
    "NATURALGAS": 1250, # 1250 mmBtu quoted per 1 mmBtu -> 1250 units
    "NATGASMINI": 250,  # 250 mmBtu quoted per 1 mmBtu -> 250 units
}

INSTRUMENTS_URL = "".join(["https://", "assets.", "upstox.com", "/market-quote/instruments/exchange/complete.json.gz"])
OPTION_CHAIN_URL = "".join(["https://", "api.", "upstox.com", "/v2/option/chain"])
MARKET_QUOTES_URL = "".join(["https://", "api.", "upstox.com", "/v2/market-quote/quotes"])
MARKET_STATUS_URL = "".join(["https://", "api.", "upstox.com", "/v2/market/status"])
MARKET_HOLIDAYS_URL = "".join(["https://", "api.", "upstox.com", "/v2/market/holidays"])
MARGIN_API_URL = "".join(["https://", "api.", "upstox.com", "/v2/charges/margin"])

DATA_FILE = "data.json"
MARGIN_CACHE_FILE = "last_valid_margins.json"

UNDERLYINGS = [
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "BANKNIFTY", "underlying_key": "NSE_INDEX|Nifty Bank"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "FINNIFTY", "underlying_key": "NSE_INDEX|Nifty Fin Service"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "MIDCPNIFTY", "underlying_key": "NSE_INDEX|NIFTY MID SELECT"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "SENSEX", "underlying_key": "BSE_INDEX|SENSEX"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "BANKEX", "underlying_key": "BSE_INDEX|BANKEX"},
]

MCX_COMMODITIES = list(MCX_PRICE_MULTIPLIERS.keys())

def get_now_ist():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def load_existing_contracts():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r") as f:
                return json.load(f).get("contracts", [])
        except Exception:
            pass
    return []

def load_margin_cache():
    if os.path.exists(MARGIN_CACHE_FILE):
        try:
            with open(MARGIN_CACHE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_margin_cache(cache_dict):
    try:
        with open(MARGIN_CACHE_FILE, "w") as f:
            json.dump(cache_dict, f, indent=2)
    except Exception as e:
        print(f"Margin cache save warning: {e}")

def get_exchange_open_status():
    """
    Check Upstox Holiday Calendar & Live Market Status API separately for NSE, BSE, and MCX.
    Returns (live_open_dict, closed_holidays_set).
    """
    now_ist = get_now_ist()
    today_iso = now_ist.strftime("%Y-%m-%d")
    is_weekday = now_ist.weekday() < 5

    closed_holidays = set()
    try:
        resp = requests.get(f"{MARKET_HOLIDAYS_URL}/{today_iso}", headers=HEADERS, timeout=10)
        if resp.status_code == 200:
            for item in resp.json().get("data", []):
                if item.get("date") == today_iso:
                    for ex in item.get("closed_exchanges", []):
                        closed_holidays.add(str(ex).upper())
    except Exception as e:
        print(f"Holiday API check warning: {e}")

    live_open = {}
    for ex in ("NSE", "BSE", "MCX"):
        if not is_weekday or ex in closed_holidays:
            live_open[ex] = False
            continue
        try:
            r_st = requests.get(f"{MARKET_STATUS_URL}/{ex}", headers=HEADERS, timeout=10)
            if r_st.status_code == 200:
                st = str(r_st.json().get("data", {}).get("status", "")).upper()
                live_open[ex] = ("OPEN" in st and "CLOSE" not in st)
            else:
                live_open[ex] = False
        except Exception:
            live_open[ex] = False

    return live_open, closed_holidays

def check_segment_update_eligibility():
    """
    - Equity (NSE/BSE): Mon-Fri, 08:45 AM to 04:00 PM IST, AND not an Equity trading holiday.
    - Commodity (MCX): Mon-Fri, 08:45 AM to 11:55 PM IST, AND not an MCX trading holiday.
    """
    now_ist = get_now_ist()
    hm = now_ist.hour * 60 + now_ist.minute
    is_weekday = now_ist.weekday() < 5

    live_open, closed_holidays = get_exchange_open_status()

    in_equity_window = is_weekday and (8 * 60 + 45 <= hm <= 16 * 60)        # 08:45 to 16:00 IST
    in_commodity_window = is_weekday and (8 * 60 + 45 <= hm <= 23 * 60 + 55) # 08:45 to 23:55 IST

    equity_is_holiday = ("NSE" in closed_holidays and "BSE" in closed_holidays) or (
        in_equity_window and (9 * 60 + 15 <= hm <= 15 * 60 + 30) and not (live_open.get("NSE") or live_open.get("BSE"))
    )
    commodity_is_holiday = ("MCX" in closed_holidays) or (
        in_commodity_window and (9 * 60 <= hm <= 23 * 60 + 30) and not live_open.get("MCX")
    )

    should_update_equity = in_equity_window and not equity_is_holiday
    should_update_commodity = in_commodity_window and not commodity_is_holiday

    print(
        f"IST Time: {now_ist.strftime('%Y-%m-%d %H:%M:%S')} | "
        f"Live Status: {live_open} | Closed Holidays: {sorted(closed_holidays)} | "
        f"Update Equity: {should_update_equity} | Update Commodity: {should_update_commodity}"
    )
    return should_update_equity, should_update_commodity, live_open

def classify_equity_expiries(expiry_dates):
    today = get_now_ist().date()
    sorted_dates = sorted(set(expiry_dates))
    last_of_month = {}
    for d in sorted_dates:
        ym = (d.year, d.month)
        if ym not in last_of_month or d > last_of_month[ym]:
            last_of_month[ym] = d

    valid_map = {}
    for d in sorted_dates:
        days_out = (d - today).days
        if 0 <= days_out <= MAX_DAYS_TO_EXPIRY:
            is_monthly = (d == last_of_month[(d.year, d.month)])
            valid_map[d.strftime("%Y-%m-%d")] = "MONTHLY" if is_monthly else "WEEKLY"
    return valid_map

def match_mcx_symbol(tsym, name):
    first_word = tsym.split()[0] if tsym else ""
    if first_word in MCX_COMMODITIES:
        return first_word
    if name in MCX_COMMODITIES:
        return name
    return None

def load_upstox_instruments():
    resp = requests.get(INSTRUMENTS_URL, timeout=30)
    resp.raise_for_status()
    with gzip.GzipFile(fileobj=io.BytesIO(resp.content)) as gz:
        instruments = json.loads(gz.read().decode("utf-8"))

    today = get_now_ist().date()
    lot_map = {}
    expiries_by_sym = {}
    mcx_options = []

    for item in instruments:
        seg = item.get("segment", "")
        itype = item.get("instrument_type", "")
        ikey = item.get("instrument_key", "")
        name = str(item.get("name", "")).strip().upper()
        tsym = str(item.get("trading_symbol", "")).strip().upper()
        lot = int(item.get("lot_size", 0) or 0)

        if lot > 0 and ikey:
            lot_map[ikey] = lot

        if seg in ("NSE_FO", "BSE_FO") and itype in ("CE", "PE"):
            exp_ms = item.get("expiry")
            if exp_ms and name:
                dt_exp = datetime.datetime.utcfromtimestamp(exp_ms / 1000.0 + 19800).date()
                expiries_by_sym.setdefault((seg, name), set()).add(dt_exp)

        if seg == "MCX_FO" and itype in ("CE", "PE") and ikey:
            exp_ms = item.get("expiry")
            if not exp_ms:
                continue
            dt_exp = datetime.datetime.utcfromtimestamp(exp_ms / 1000.0 + 19800).date()
            days_out = (dt_exp - today).days
            if 0 <= days_out <= MAX_DAYS_TO_EXPIRY:
                matched_comm = match_mcx_symbol(tsym, name)
                if matched_comm:
                    true_lot_mult = MCX_PRICE_MULTIPLIERS.get(matched_comm, lot if lot > 0 else 1)
                    mcx_options.append({
                        "symbol": matched_comm,
                        "instrument_key": ikey,
                        "underlying_key": item.get("underlying_key", ""),
                        "dt_exp": dt_exp,
                        "expiry": dt_exp.strftime("%Y-%m-%d"),
                        "strike": float(item.get("strike_price", 0) or 0),
                        "type": itype,
                        "lotSize": true_lot_mult,
                        "apiLotQty": 1,
                    })

    return lot_map, expiries_by_sym, mcx_options

def fetch_upstox_option_chain(exchange, symbol, underlying_key, expiry_iso, expiry_type, lot_map):
    params = {"instrument_key": underlying_key, "expiry_date": expiry_iso}
    resp = requests.get(OPTION_CHAIN_URL, headers=HEADERS, params=params, timeout=20)
    resp.raise_for_status()
    chain = resp.json().get("data", [])
    if not chain:
        return []

    rows = []
    for item in chain:
        spot = float(item.get("underlying_spot_price", 0) or 0)
        strike = float(item.get("strike_price", 0) or 0)
        if spot <= 0 or strike <= 0:
            continue

        for opt_type, key_name in (("CE", "call_options"), ("PE", "put_options")):
            leg = item.get(key_name)
            if not leg:
                continue
            ikey = leg.get("instrument_key", "")
            mkt = leg.get("market_data", {})
            prev_close = float(mkt.get("close_price", 0) or 0)
            ltp = float(mkt.get("ltp", 0) or prev_close or 0)
            vol = int(mkt.get("volume", 0) or 0)
            oi = int(mkt.get("oi", 0) or 0)

            if ltp <= 0 or oi <= 0 or vol <= 0 or not ikey:
                continue
            
            ltp_chg_pct = round(((ltp - prev_close) / prev_close) * 100, 2) if prev_close > 0 else None
            
            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if otm_pct < MIN_OTM_PCT:
                continue

            lot_size = lot_map.get(ikey, 1)
            rows.append({
                "exchange": exchange,
                "symbol": symbol,
                "instrument_key": ikey,
                "expiry": expiry_iso,
                "expiryType": expiry_type,
                "spot": spot,
                "strike": strike,
                "type": opt_type,
                "ltp": ltp,
                "volume": vol,
                "oi": oi,
                "lotSize": lot_size,
                "apiLotQty": lot_size,
                "otmPct": round(otm_pct, 2),
                "premiumPerLot": round(ltp * lot_size, 2),
                "ltpChangePct": ltp_chg_pct,
            })
    return rows

def fetch_mcx_via_market_quotes(mcx_options):
    if not mcx_options:
        return []

    fut_keys = sorted({o["underlying_key"] for o in mcx_options if o["underlying_key"]})
    opt_keys = sorted({o["instrument_key"] for o in mcx_options if o["instrument_key"]})
    all_keys = fut_keys + opt_keys

    quotes_by_token = {}
    batch_size = 400
    for i in range(0, len(all_keys), batch_size):
        batch = all_keys[i : i + batch_size]
        try:
            resp = requests.get(
                MARKET_QUOTES_URL,
                headers=HEADERS,
                params={"instrument_key": ",".join(batch)},
                timeout=25,
            )
            resp.raise_for_status()
            data_map = resp.json().get("data", {})
            for _, q in data_map.items():
                tok = q.get("instrument_token", "")
                if tok:
                    quotes_by_token[tok] = q
        except Exception as e:
            print(f"MCX market quotes batch warning: {e}")
        time.sleep(0.25)

    spot_by_ukey = {}
    for ukey in fut_keys:
        q = quotes_by_token.get(ukey, {})
        ohlc = q.get("ohlc", {})
        spot_val = float(q.get("last_price", 0) or ohlc.get("close", 0) or 0)
        if spot_val > 0:
            spot_by_ukey[ukey] = spot_val

    rows = []
    for opt in mcx_options:
        spot = spot_by_ukey.get(opt["underlying_key"], 0)
        if spot <= 0 or opt["strike"] <= 0:
            continue

        q = quotes_by_token.get(opt["instrument_key"], {})
        ohlc = q.get("ohlc", {})
        prev_close = float(ohlc.get("close", 0) or 0)
        ltp = float(q.get("last_price", 0) or prev_close or 0)
        vol = int(q.get("volume", 0) or 0)
        oi = int(q.get("oi", 0) or 0)

        if ltp <= 0 or vol < MCX_MIN_VOLUME or oi < MCX_MIN_OI:
            continue

        ltp_chg_pct = round(((ltp - prev_close) / prev_close) * 100, 2) if prev_close > 0 else None

        otm_pct = (
            ((opt["strike"] - spot) / spot * 100)
            if opt["type"] == "CE"
            else ((spot - opt["strike"]) / spot * 100)
        )
        if otm_pct < MIN_OTM_PCT:
            continue

        rows.append({
            "exchange": "MCX",
            "symbol": opt["symbol"],
            "instrument_key": opt["instrument_key"],
            "expiry": opt["expiry"],
            "expiryType": "MONTHLY",
            "spot": spot,
            "strike": opt["strike"],
            "type": opt["type"],
            "ltp": ltp,
            "ltpChangePct": ltp_chg_pct,
            "volume": vol,
            "oi": oi,
            "lotSize": opt["lotSize"],
            "apiLotQty": opt["apiLotQty"],
            "otmPct": round(otm_pct, 2),
            "premiumPerLot": round(ltp * opt["lotSize"], 2),
        })

    return rows

def attach_upstox_margins(contracts, live_open):
    """
    100% pure Upstox Margin API values:
    - Sends quantity=1 for MCX (Upstox Margin API expects lot count for MCX_FO, not mmBtu/barrel units)
      and apiLotQty (lotSize) for NSE/BSE.
    - Updates last_valid_margins.json whenever the exchange is LIVE and Upstox returns total_margin > 0.
    - Falls back to last_valid_margins.json during off-hours/weekends/holidays.
    """
    margin_cache = load_margin_cache()
    now_ist_str = get_now_ist().strftime("%Y-%m-%d %H:%M IST")

    contracts_sorted = sorted(
        contracts,
        key=lambda x: (x["exchange"], x["symbol"], x["expiry"], x["type"], x["otmPct"])
    )

    raw_responses = {}
    batch_size = 20
    for i in range(0, len(contracts_sorted), batch_size):
        batch = contracts_sorted[i : i + batch_size]
        instruments_payload = []
        for c in batch:
            qty = 1 if c["exchange"] == "MCX" else c.get("apiLotQty", c["lotSize"])
            instruments_payload.append({
                "instrument_key": c["instrument_key"],
                "quantity": qty,
                "transaction_type": "SELL",
                "product": "D",
            })

        try:
            resp = requests.post(MARGIN_API_URL, headers=HEADERS, json={"instruments": instruments_payload}, timeout=20)
            resp.raise_for_status()
            margins_list = resp.json().get("data", {}).get("margins", [])
        except Exception as e:
            print(f"Margin batch warning: {e}")
            margins_list = []

        margin_by_key = {m.get("instrument_key"): m for m in margins_list if m.get("instrument_key")}
        for idx, c in enumerate(batch):
            m = margin_by_key.get(c["instrument_key"]) or (margins_list[idx] if idx < len(margins_list) else None)
            if m:
                raw_responses[c["instrument_key"]] = m
        time.sleep(0.2)

    # Single-item fallback if any instrument was omitted from a batch
    for c in contracts_sorted:
        ikey = c["instrument_key"]
        if ikey not in raw_responses:
            try:
                qty = 1 if c["exchange"] == "MCX" else c.get("apiLotQty", c["lotSize"])
                single_payload = {
                    "instruments": [{
                        "instrument_key": ikey,
                        "quantity": qty,
                        "transaction_type": "SELL",
                        "product": "D",
                    }]
                }
                r_single = requests.post(MARGIN_API_URL, headers=HEADERS, json=single_payload, timeout=15)
                if r_single.status_code == 200:
                    m_list = r_single.json().get("data", {}).get("margins", [])
                    if m_list:
                        raw_responses[ikey] = m_list[0]
                time.sleep(0.12)
            except Exception:
                pass

    enriched = []
    for c in contracts_sorted:
        ikey = c["instrument_key"]
        ex = c["exchange"]
        is_ex_open = live_open.get(ex, False)

        m = raw_responses.get(ikey)
        span_val = float(m.get("span_margin", 0) or 0) if m else 0
        exp_val = float(m.get("exposure_margin", 0) or 0) if m else 0
        total_val = float(m.get("total_margin", 0) or 0) if m else 0

        if is_ex_open and total_val > 0:
            margin_cache[ikey] = {
                "exchange": ex,
                "spanMargin": round(span_val, 2),
                "exposureMargin": round(exp_val, 2),
                "totalMarginPerLot": round(total_val, 2),
                "cached_at_ist": now_ist_str,
            }
            enriched.append({
                **c,
                "spanMargin": round(span_val, 2),
                "exposureMargin": round(exp_val, 2),
                "totalMarginPerLot": round(total_val, 2),
                "roiPct": round((c["premiumPerLot"] / total_val) * 100, 2),
                "marginStatus": "OK",
                "marginSource": "LIVE",
            })
        elif ikey in margin_cache and margin_cache[ikey].get("totalMarginPerLot", 0) > 0:
            cached = margin_cache[ikey]
            c_total = cached["totalMarginPerLot"]
            enriched.append({
                **c,
                "spanMargin": cached["spanMargin"],
                "exposureMargin": cached["exposureMargin"],
                "totalMarginPerLot": c_total,
                "roiPct": round((c["premiumPerLot"] / c_total) * 100, 2),
                "marginStatus": "OK",
                "marginSource": f"LAST SESSION ({cached.get('cached_at_ist', '')})",
            })
        elif total_val > 0:
            enriched.append({
                **c,
                "spanMargin": round(span_val, 2),
                "exposureMargin": round(exp_val, 2),
                "totalMarginPerLot": round(total_val, 2),
                "roiPct": round((c["premiumPerLot"] / total_val) * 100, 2),
                "marginStatus": "OK",
                "marginSource": "OFF-HOURS",
            })
        else:
            enriched.append({
                **c,
                "spanMargin": None,
                "exposureMargin": None,
                "totalMarginPerLot": None,
                "roiPct": 0,
                "marginStatus": "FAILED",
                "marginError": "No margin returned by Upstox API",
            })

    save_margin_cache(margin_cache)
    return enriched



if __name__ == "__main__":
    should_update_eq, should_update_com, live_open = check_segment_update_eligibility()
    existing_contracts = load_existing_contracts()

    preserved_equity = [c for c in existing_contracts if c.get("exchange") in ("NSE", "BSE")]
    preserved_commodity = [c for c in existing_contracts if c.get("exchange") in ("MCX", "NCO")]

    # Manual workflow_dispatch always refreshes prices/strikes while keeping holiday margin protection intact
    is_manual = (EVENT_NAME == "workflow_dispatch")
    run_eq = should_update_eq or is_manual
    run_com = should_update_com or is_manual

    if not run_eq and not run_com:
        print("Both Equity and Commodity segments are outside trading hours or on holiday. Preserving existing data.json.")
        raise SystemExit(0)

    lot_map, expiries_by_sym, mcx_options = load_upstox_instruments()
    fresh_contracts = []

    if run_eq:
        for meta in UNDERLYINGS:
            raw_dates = expiries_by_sym.get((meta["segment"], meta["symbol"]), set())
            valid_expiries = classify_equity_expiries(list(raw_dates))
            print(f"Checking {meta['exchange']} {meta['symbol']}: found {len(valid_expiries)} expiries <= 31 days")
            for exp_iso, exp_type in sorted(valid_expiries.items()):
                try:
                    rows = fetch_upstox_option_chain(
                        meta["exchange"], meta["symbol"], meta["underlying_key"], exp_iso, exp_type, lot_map
                    )
                    print(f"  -> {exp_iso} ({exp_type}): {len(rows)} liquid OTM strikes")
                    fresh_contracts.extend(rows)
                    time.sleep(0.2)
                except Exception as e:
                    print(f"  -> {exp_iso} error: {e}")
    else:
        print(f"Equity segment skipped (holiday/outside 8:45 AM - 4:00 PM IST). Preserving {len(preserved_equity)} equity contracts.")

    if run_com:
        mcx_rows = fetch_mcx_via_market_quotes(mcx_options)
        print(f"Fetched {len(mcx_rows)} liquid MCX OTM strikes (Vol >= {MCX_MIN_VOLUME}, OI >= {MCX_MIN_OI})")
        fresh_contracts.extend(mcx_rows)
    else:
        print(f"Commodity segment skipped (holiday/outside 8:45 AM - 11:55 PM IST). Preserving {len(preserved_commodity)} commodity contracts.")

    enriched_fresh = attach_upstox_margins(fresh_contracts, live_open)

    final_equity = [c for c in enriched_fresh if c["exchange"] in ("NSE", "BSE")] if run_eq else preserved_equity
    final_commodity = [c for c in enriched_fresh if c["exchange"] in ("MCX", "NCO")] if run_com else preserved_commodity

    combined_contracts = final_equity + final_commodity
    combined_contracts.sort(key=lambda x: x["premiumPerLot"], reverse=True)

    payload = {
        "updated_at_ist": get_now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "equity_updated": run_eq,
        "commodity_updated": run_com,
        "count": len(combined_contracts),
        "contracts": combined_contracts,
    }

    with open(DATA_FILE, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(combined_contracts)} total OTM contracts ({len(final_equity)} Equity, {len(final_commodity)} Commodity) to {DATA_FILE}")
