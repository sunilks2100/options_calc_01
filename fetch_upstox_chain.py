import os
import io
import gzip
import json
import time
import datetime
import requests

ACCESS_TOKEN = os.environ["UPSTOX_ACCESS_TOKEN"].strip()

HEADERS = {
    "Authorization": f"Bearer {ACCESS_TOKEN}",
    "Accept": "application/json",
    "Content-Type": "application/json",
}

MAX_DAYS_TO_EXPIRY = 31
MIN_OTM_PCT = 5.0  # No upper OTM ceiling—includes every liquid OTM strike regardless of distance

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
MARGIN_API_URL = "".join(["https://", "api.", "upstox.com", "/v2/charges/margin"])

UNDERLYINGS = [
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "BANKNIFTY", "underlying_key": "NSE_INDEX|Nifty Bank"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "FINNIFTY", "underlying_key": "NSE_INDEX|Nifty Fin Service"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "MIDCPNIFTY", "underlying_key": "NSE_INDEX|NIFTY MID SELECT"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "SENSEX", "underlying_key": "BSE_INDEX|SENSEX"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "BANKEX", "underlying_key": "BSE_INDEX|BANKEX"},
]

MCX_COMMODITIES = list(MCX_PRICE_MULTIPLIERS.keys())

def classify_equity_expiries(expiry_dates):
    today = datetime.date.today()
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

    today = datetime.date.today()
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
                        "apiLotQty": lot if lot > 0 else 1,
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
            ltp = float(mkt.get("ltp", 0) or mkt.get("close_price", 0) or 0)
            vol = int(mkt.get("volume", 0) or 0)
            oi = int(mkt.get("oi", 0) or 0)

            # Require valid price, Open Interest > 0, and traded volume > 0
            if ltp <= 0 or oi <= 0 or vol <= 0 or not ikey:
                continue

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
        ltp = float(q.get("last_price", 0) or ohlc.get("close", 0) or 0)
        vol = int(q.get("volume", 0) or 0)
        oi = int(q.get("oi", 0) or 0)

        if ltp <= 0 or vol < MCX_MIN_VOLUME or oi < MCX_MIN_OI:
            continue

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
            "volume": vol,
            "oi": oi,
            "lotSize": opt["lotSize"],
            "apiLotQty": opt["apiLotQty"],
            "otmPct": round(otm_pct, 2),
            "premiumPerLot": round(ltp * opt["lotSize"], 2),
        })

    return rows

MARKET_STATUS_URL = "".join(["https://", "api.", "upstox.com", "/v2/market/status"])
MARGIN_CACHE_FILE = "last_valid_margins.json"

def get_exchange_open_status():
    now_ist = datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)
    if now_ist.weekday() >= 5:
        return {"NSE": False, "BSE": False, "MCX": False}

    status_map = {}
    for ex in ("NSE", "BSE", "MCX"):
        try:
            resp = requests.get(f"{MARKET_STATUS_URL}/{ex}", headers=HEADERS, timeout=10)
            if resp.status_code == 200:
                st = str(resp.json().get("data", {}).get("status", "")).upper()
                status_map[ex] = ("OPEN" in st and "CLOSE" not in st)
            else:
                status_map[ex] = False
        except Exception:
            status_map[ex] = False
    return status_map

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

def is_plausible_upstox_margin(c, span_val, total_val):
    """Reject glitched weekend/holiday Upstox responses (e.g. ₹2,570 SPAN on SENSEX) without inventing math."""
    if span_val <= 0 or total_val <= 0:
        return False
    notional = c["spot"] * c["lotSize"]
    if notional > 0:
        # Reject near-zero glitched SPAN (< 4.5% of contract notional)
        if span_val < (notional * 0.045):
            return False
        # Reject 100x multi-lot glitches (> 45% of contract notional)
        if total_val > (notional * 0.45):
            return False
    return True

def attach_upstox_margins(contracts):
    """
    100% pure Upstox Margin API values (zero local math).
    - Sorts each chain from closest OTM -> furthest OTM before querying/validating.
    - Rejects weekend/holiday glitched strikes (near-zero SPAN or growing far-OTM margin spikes)
      so far OTM never displays higher margin than closer OTM strikes.
    - Saves to last_valid_margins.json ONLY when that specific exchange is in a live trading session.
    """
    exchange_open = get_exchange_open_status()
    print(f"Exchange Live Session Status: {exchange_open}")

    margin_cache = load_margin_cache()
    now_ist_str = (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M IST")

    # Sort contracts by (exchange, symbol, expiry, type, otmPct ascending)
    contracts_sorted = sorted(
        contracts,
        key=lambda x: (x["exchange"], x["symbol"], x["expiry"], x["type"], x["otmPct"])
    )

    raw_responses = {}
    batch_size = 20
    for i in range(0, len(contracts_sorted), batch_size):
        batch = contracts_sorted[i : i + batch_size]
        instruments_payload = [
            {
                "instrument_key": c["instrument_key"],
                "quantity": c.get("apiLotQty", c["lotSize"]),
                "transaction_type": "SELL",
                "product": "D",
            }
            for c in batch
        ]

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
        time.sleep(0.25)

    # Validate chain-by-chain from closest OTM -> furthest OTM
    enriched = []
    prev_total_by_chain = {}

    for c in contracts_sorted:
        ikey = c["instrument_key"]
        ex = c["exchange"]
        chain_key = (ex, c["symbol"], c["expiry"], c["type"])
        is_ex_open = exchange_open.get(ex, False)

        m = raw_responses.get(ikey)
        span_val = float(m.get("span_margin", 0) or 0) if m else 0
        exp_val = float(m.get("exposure_margin", 0) or 0) if m else 0
        total_val = float(m.get("total_margin", 0) or 0) if m else 0

        plausible_live = is_plausible_upstox_margin(c, span_val, total_val)
        prev_total = prev_total_by_chain.get(chain_key)

        # Reject any Upstox weekend anomaly where margin grows as strike goes further OTM
        if plausible_live and prev_total is not None and total_val > (prev_total * 1.005):
            plausible_live = False

        if is_ex_open and plausible_live:
            margin_cache[ikey] = {
                "exchange": ex,
                "spanMargin": round(span_val, 2),
                "exposureMargin": round(exp_val, 2),
                "totalMarginPerLot": round(total_val, 2),
                "cached_at_ist": now_ist_str,
            }
            prev_total_by_chain[chain_key] = total_val
            enriched.append({
                **c,
                "spanMargin": round(span_val, 2),
                "exposureMargin": round(exp_val, 2),
                "totalMarginPerLot": round(total_val, 2),
                "roiPct": round((c["premiumPerLot"] / total_val) * 100, 2),
                "marginStatus": "OK",
                "marginSource": "LIVE",
            })
        elif ikey in margin_cache:
            cached = margin_cache[ikey]
            c_total = cached["totalMarginPerLot"]
            prev_total_by_chain[chain_key] = c_total
            enriched.append({
                **c,
                "spanMargin": cached["spanMargin"],
                "exposureMargin": cached["exposureMargin"],
                "totalMarginPerLot": c_total,
                "roiPct": round((c["premiumPerLot"] / c_total) * 100, 2) if c_total > 0 else 0,
                "marginStatus": "OK",
                "marginSource": f"LAST SESSION ({cached.get('cached_at_ist', '')})",
            })
        elif plausible_live:
            prev_total_by_chain[chain_key] = total_val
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
                "marginError": "Upstox holiday/weekend margin anomaly rejected",
            })

    active_keys = {c["instrument_key"] for c in contracts_sorted}
    pruned_cache = {k: v for k, v in margin_cache.items() if k in active_keys}
    save_margin_cache(pruned_cache)

    return enriched
    
if __name__ == "__main__":
    lot_map, expiries_by_sym, mcx_options = load_upstox_instruments()
    print(f"Loaded {len(lot_map)} Upstox instrument lot sizes and {len(mcx_options)} MCX option contracts <= 31 days.")

    raw_contracts = []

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
                raw_contracts.extend(rows)
                time.sleep(0.2)
            except Exception as e:
                print(f"  -> {exp_iso} error: {e}")

    mcx_rows = fetch_mcx_via_market_quotes(mcx_options)
    print(f"Fetched {len(mcx_rows)} liquid MCX OTM strikes (Vol >= {MCX_MIN_VOLUME}, OI >= {MCX_MIN_OI})")
    raw_contracts.extend(mcx_rows)

    final_contracts = attach_upstox_margins(raw_contracts)
    final_contracts.sort(key=lambda x: x["premiumPerLot"], reverse=True)

    payload = {
        "updated_at_ist": (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST"),
        "count": len(final_contracts),
        "contracts": final_contracts,
    }

    with open("data.json", "w") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(final_contracts)} OTM contracts to data.json")
