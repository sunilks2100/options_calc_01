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

INSTRUMENTS_URL = "".join(["https://", "assets.", "upstox.com", "/market-quote/instruments/exchange/complete.json.gz"])
OPTION_CHAIN_URL = "".join(["https://", "api.", "upstox.com", "/v2/option/chain"])
MARGIN_API_URL = "".join(["https://", "api.", "upstox.com", "/v2/charges/margin"])

UNDERLYINGS = [
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "BANKNIFTY", "underlying_key": "NSE_INDEX|Nifty Bank"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "FINNIFTY", "underlying_key": "NSE_INDEX|Nifty Fin Service"},
    {"exchange": "NSE", "segment": "NSE_FO", "symbol": "MIDCPNIFTY", "underlying_key": "NSE_INDEX|NIFTY MID SELECT"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "SENSEX", "underlying_key": "BSE_INDEX|SENSEX"},
    {"exchange": "BSE", "segment": "BSE_FO", "symbol": "BANKEX", "underlying_key": "BSE_INDEX|BANKEX"},
]

MCX_COMMODITIES = [
    "CRUDEOIL",
    "CRUDEOILM",
    "NATURALGAS",
    "NATGASMINI",
    "GOLD",
    "GOLDM",
    "SILVER",
    "SILVERM",
]

def classify_expiries(expiry_dates):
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

def load_upstox_instruments():
    resp = requests.get(INSTRUMENTS_URL, timeout=30)
    resp.raise_for_status()
    with gzip.GzipFile(fileobj=io.BytesIO(resp.content)) as gz:
        instruments = json.loads(gz.read().decode("utf-8"))

    lot_map = {}
    expiries_by_sym = {}
    mcx_option_pairs = {}  # key: comm -> set of (underlying_key, dt_exp)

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

        if seg == "MCX_FO" and itype in ("CE", "PE"):
            exp_ms = item.get("expiry")
            ukey = item.get("underlying_key", "")
            if exp_ms and ukey:
                dt_exp = datetime.datetime.utcfromtimestamp(exp_ms / 1000.0 + 19800).date()
                for comm in MCX_COMMODITIES:
                    if name == comm or tsym.startswith(comm + " "):
                        mcx_option_pairs.setdefault(comm, set()).add((ukey, dt_exp))

    return lot_map, expiries_by_sym, mcx_option_pairs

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

            if ltp <= 0 or oi <= 0 or not ikey:
                continue

            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if not (1.0 <= otm_pct <= 22.0):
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
                "otmPct": round(otm_pct, 2),
                "premiumPerLot": round(ltp * lot_size, 2),
            })
    return rows

def attach_upstox_margins(contracts):
    enriched = []
    batch_size = 20

    for i in range(0, len(contracts), batch_size):
        batch = contracts[i : i + batch_size]
        instruments_payload = [
            {
                "instrument_key": c["instrument_key"],
                "quantity": c["lotSize"],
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
            span_val = float(m.get("span_margin", 0) or 0) if m else 0
            exp_val = float(m.get("exposure_margin", 0) or 0) if m else 0
            total_val = float(m.get("total_margin", span_val + exp_val) or 0) if m else 0

            if total_val <= 0:
                enriched.append({
                    **c,
                    "spanMargin": None,
                    "exposureMargin": None,
                    "totalMarginPerLot": None,
                    "roiPct": 0,
                    "marginStatus": "FAILED",
                    "marginError": "Margin unavailable from Upstox API",
                })
            else:
                enriched.append({
                    **c,
                    "spanMargin": round(span_val, 2),
                    "exposureMargin": round(exp_val, 2),
                    "totalMarginPerLot": round(total_val, 2),
                    "roiPct": round((c["premiumPerLot"] / total_val) * 100, 2),
                    "marginStatus": "OK",
                    "marginSource": "Upstox Margin API",
                })

        time.sleep(0.25)

    return enriched

if __name__ == "__main__":
    lot_map, expiries_by_sym, mcx_option_pairs = load_upstox_instruments()
    print(f"Loaded {len(lot_map)} Upstox instrument lot sizes.")

    raw_contracts = []

    for meta in UNDERLYINGS:
        raw_dates = expiries_by_sym.get((meta["segment"], meta["symbol"]), set())
        valid_expiries = classify_expiries(list(raw_dates))
        print(f"Checking {meta['exchange']} {meta['symbol']}: found {len(valid_expiries)} expiries <= 31 days")

        for exp_iso, exp_type in sorted(valid_expiries.items()):
            try:
                rows = fetch_upstox_option_chain(
                    meta["exchange"], meta["symbol"], meta["underlying_key"], exp_iso, exp_type, lot_map
                )
                print(f"  -> {exp_iso} ({exp_type}): {len(rows)} OTM strikes with OI > 0")
                raw_contracts.extend(rows)
                time.sleep(0.2)
            except Exception as e:
                print(f"  -> {exp_iso} error: {e}")

    for comm in MCX_COMMODITIES:
        pairs = mcx_option_pairs.get(comm, set())
        all_dates = [dt for (_, dt) in pairs]
        valid_expiries = classify_expiries(all_dates)
        print(f"Checking MCX {comm}: found {len(pairs)} option series, {len(valid_expiries)} expiries <= 31 days")

        for ukey, dt_exp in sorted(pairs, key=lambda x: x[1]):
            exp_iso = dt_exp.strftime("%Y-%m-%d")
            if exp_iso not in valid_expiries:
                continue
            exp_type = valid_expiries[exp_iso]
            try:
                rows = fetch_upstox_option_chain("MCX", comm, ukey, exp_iso, exp_type, lot_map)
                print(f"  -> {exp_iso} ({exp_type}) [{ukey}]: {len(rows)} OTM strikes with OI > 0")
                raw_contracts.extend(rows)
                time.sleep(0.2)
            except Exception as e:
                print(f"  -> {exp_iso} [{ukey}] error: {e}")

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
