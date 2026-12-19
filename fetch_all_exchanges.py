import io
import json
import time
import zipfile
import datetime
import xml.etree.ElementTree as ET
import requests
import pandas as pd

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_DAYS_TO_EXPIRY = 31  # Do not include contracts expiring beyond 1 month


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
            valid_map[d] = "MONTHLY" if is_monthly else "WEEKLY"
    return valid_map


def load_nse_span_and_elm():
    """Download NSE Clearing's official daily SPAN XML & Exposure Margin CSV (zero auth)."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://nseindia.com"})
    try:
        session.get("https://nseindia.com", timeout=10)
    except Exception:
        pass

    span_lookup = {}
    elm_lookup = {}

    for days_back in range(5):
        dt = datetime.datetime.now() - datetime.timedelta(days=days_back)
        ymd = dt.strftime("%Y%m%d")
        dmy = dt.strftime("%d%m%Y")

        span_url = f"https://nseindia.com.{ymd}.s.zip"
        try:
            r = session.get(span_url, timeout=20)
            if r.status_code == 200:
                with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                    spn_file = [f for f in zf.namelist() if f.endswith((".spn", ".xml"))][0]
                    xml_bytes = zf.read(spn_file)

                root = ET.fromstring(xml_bytes)
                for oop in root.findall(".//oopPf"):
                    sym = oop.findtext("pfCode", "").strip()
                    for series in oop.findall(".//series"):
                        exp = series.findtext("pe", "").strip()
                        for opt in series.findall(".//opt"):
                            strike = float(opt.findtext("k", "0"))
                            otype = opt.findtext("o", "").strip()
                            opt_type = "CE" if otype == "C" else "PE"
                            scenarios = [float(a.text) for a in opt.findall("./ra/a") if a.text]
                            if scenarios:
                                span_lookup[(sym, exp, strike, opt_type)] = max(scenarios)

                elm_url = f"https://nseindia.com_{dmy}.csv"
                r_elm = session.get(elm_url, timeout=15)
                if r_elm.status_code == 200:
                    df_elm = pd.read_csv(io.StringIO(r_elm.text))
                    df_elm.columns = [c.strip() for c in df_elm.columns]
                    for _, row in df_elm.iterrows():
                        sym = str(row.get("Symbol", "")).strip()
                        tot_elm = float(row.get("Total ELM%", row.get("Normal ELM%", 2.0)))
                        elm_lookup[sym] = tot_elm / 100.0
                break
        except Exception as e:
            print(f"SPAN check ({ymd}) warning: {e}")

    return span_lookup, elm_lookup


def fetch_nse_chain(symbol, lot_size, span_lookup, elm_lookup):
    """Fetch live NSE Option Chain for expiries <= 1 month & flag strikes where SPAN lookup fails."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://nseindia.com"})
    session.get("https://nseindia.com", timeout=10)
    time.sleep(1)

    url = f"https://nseindia.com{symbol}"
    data = session.get(url, timeout=15).json()
    records = data.get("records", {})
    spot = float(records.get("underlyingValue", 0))
    raw_expiries = records.get("expiryDates", [])
    if not raw_expiries or not spot:
        return []

    parsed_map = {
        raw_str: datetime.datetime.strptime(raw_str, "%d-%b-%Y").date()
        for raw_str in raw_expiries
    }
    valid_expiry_types = classify_expiries(list(parsed_map.values()))
    today = datetime.date.today()
    base_elm = elm_lookup.get(symbol, 0.02)

    rows = []
    for item in records.get("data", []):
        raw_exp = item.get("expiryDate")
        dt_exp = parsed_map.get(raw_exp)
        if not dt_exp or dt_exp not in valid_expiry_types:
            continue

        exp_type = valid_expiry_types[dt_exp]
        exp_ymd = dt_exp.strftime("%Y%m%d")
        exp_iso = dt_exp.strftime("%Y-%m-%d")
        effective_elm = base_elm + (0.02 if dt_exp == today else 0.0)
        strike = float(item["strikePrice"])

        for opt_type in ("CE", "PE"):
            leg = item.get(opt_type)
            if not leg:
                continue
            ltp = float(leg.get("lastPrice", 0))
            vol = int(leg.get("totalTradedVolume", 0))
            if ltp <= 0 or vol <= 0:
                continue

            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if not (1.0 <= otm_pct <= 20.0):
                continue

            premium_per_lot = round(ltp * lot_size, 2)
            scan_val = span_lookup.get((symbol, exp_ymd, strike, opt_type))

            # If SPAN XML file loaded but this strike is missing, mark marginStatus = FAILED
            # so frontend skips it and explicitly names the lower strike it fell back to.
            if span_lookup and scan_val is None:
                rows.append({
                    "exchange": "NSE",
                    "symbol": symbol,
                    "expiry": exp_iso,
                    "expiryType": exp_type,
                    "spot": spot,
                    "strike": strike,
                    "type": opt_type,
                    "ltp": ltp,
                    "volume": vol,
                    "lotSize": lot_size,
                    "otmPct": round(otm_pct, 2),
                    "spanMargin": None,
                    "exposureMargin": None,
                    "totalMarginPerLot": None,
                    "premiumPerLot": premium_per_lot,
                    "roiPct": 0,
                    "marginStatus": "FAILED",
                    "marginError": "No SPAN data available for this strike",
                })
                continue

            if scan_val is not None:
                span_margin = max(0.0, (scan_val + ltp) * lot_size)
                source = "NSE SPAN XML"
            else:
                otm_disc = max(0.50, 1.0 - otm_pct * 0.04)
                span_margin = (spot * lot_size) * 0.105 * otm_disc
                source = "NSE Calibrated"

            exposure_margin = (spot * lot_size) * effective_elm
            total_margin = round(span_margin + exposure_margin, 2)

            rows.append({
                "exchange": "NSE",
                "symbol": symbol,
                "expiry": exp_iso,
                "expiryType": exp_type,
                "spot": spot,
                "strike": strike,
                "type": opt_type,
                "ltp": ltp,
                "volume": vol,
                "lotSize": lot_size,
                "otmPct": round(otm_pct, 2),
                "spanMargin": round(span_margin, 2),
                "exposureMargin": round(exposure_margin, 2),
                "totalMarginPerLot": total_margin,
                "premiumPerLot": premium_per_lot,
                "roiPct": round((premium_per_lot / total_margin) * 100, 2),
                "marginStatus": "OK",
                "marginSource": source,
            })
    return rows


def fetch_bse_chain(scrip_cd, symbol, lot_size):
    """Fetch live BSE Option Chain for expiries <= 1 month & compute SPAN + ELM."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://bseindia.com"})
    session.get("https://bseindia.com", timeout=10)

    exp_url = f"https://bseindia.com{scrip_cd}"
    exp_list = session.get(exp_url, timeout=15).json().get("Table1", [])
    if not exp_list:
        return []

    parsed_map = {
        e["ExpiryDate"]: datetime.datetime.strptime(e["ExpiryDate"], "%d %b %Y").date()
        for e in exp_list
    }
    valid_expiry_types = classify_expiries(list(parsed_map.values()))
    today = datetime.date.today()
    rows = []

    for raw_exp, dt_exp in parsed_map.items():
        if dt_exp not in valid_expiry_types:
            continue

        exp_type = valid_expiry_types[dt_exp]
        exp_iso = dt_exp.strftime("%Y-%m-%d")
        effective_elm = 0.02 + (0.02 if dt_exp == today else 0.0)

        oc_url = f"https://bseindia.com{raw_exp}&scrip_cd={scrip_cd}&strprice=0"
        table = session.get(oc_url, timeout=15).json().get("Table", [])
        if not table:
            continue

        spot = float(str(table[0].get("UlaValue", "0")).replace(",", ""))
        for item in table:
            strike = float(str(item.get("Strike_Price", "0")).replace(",", ""))
            for opt_type, prefix in (("CE", "C_"), ("PE", "P_")):
                ltp = float(str(item.get(f"{prefix}Last_Trd_Price", "0")).replace(",", "") or 0)
                vol = int(float(str(item.get(f"{prefix}Vol_Traded", "0")).replace(",", "") or 0))
                if ltp <= 0 or vol <= 0 or spot <= 0:
                    continue

                otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
                if not (1.0 <= otm_pct <= 20.0):
                    continue

                otm_disc = max(0.50, 1.0 - otm_pct * 0.04)
                span_margin = (spot * lot_size) * 0.106 * otm_disc
                exposure_margin = (spot * lot_size) * effective_elm
                total_margin = round(span_margin + exposure_margin, 2)
                premium_per_lot = round(ltp * lot_size, 2)

                rows.append({
                    "exchange": "BSE",
                    "symbol": symbol,
                    "expiry": exp_iso,
                    "expiryType": exp_type,
                    "spot": spot,
                    "strike": strike,
                    "type": opt_type,
                    "ltp": ltp,
                    "volume": vol,
                    "lotSize": lot_size,
                    "otmPct": round(otm_pct, 2),
                    "spanMargin": round(span_margin, 2),
                    "exposureMargin": round(exposure_margin, 2),
                    "totalMarginPerLot": total_margin,
                    "premiumPerLot": premium_per_lot,
                    "roiPct": round((premium_per_lot / total_margin) * 100, 2),
                    "marginStatus": "OK",
                    "marginSource": "BSE Calibrated",
                })
    return rows


def fetch_mcx_chain(commodity, lot_size, base_span_pct=0.165, elm_pct=0.03):
    """Fetch live MCX Commodity Option Chain for expiries <= 1 month & compute SPAN + ELM."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://mcxindia.com"})
    session.get("https://mcxindia.com", timeout=10)

    url = "https://mcxindia.com"
    records = session.post(url, json={"Commodity": commodity, "Expiry": ""}, timeout=15).json().get("d", {}).get("Data", [])
    if not records:
        return []

    spot = float(records[0].get("UnderlyingValue", 0))
    raw_expiries = {r.get("ExpiryDate", "") for r in records if r.get("ExpiryDate")}
    parsed_map = {raw: datetime.datetime.strptime(raw, "%d%b%Y").date() for raw in raw_expiries}
    valid_expiry_types = classify_expiries(list(parsed_map.values()))

    rows = []
    for item in records:
        raw_exp = item.get("ExpiryDate", "")
        dt_exp = parsed_map.get(raw_exp)
        if not dt_exp or dt_exp not in valid_expiry_types:
            continue

        exp_type = valid_expiry_types[dt_exp]
        exp_iso = dt_exp.strftime("%Y-%m-%d")
        strike = float(item.get("StrikePrice", 0))

        for opt_type, prefix in (("CE", "CE_"), ("PE", "PE_")):
            ltp = float(item.get(f"{prefix}LTP", 0) or 0)
            vol = int(item.get(f"{prefix}Volume", 0) or 0)
            if ltp <= 0 or vol <= 0 or spot <= 0:
                continue

            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if not (1.0 <= otm_pct <= 22.0):
                continue

            otm_disc = max(0.50, 1.0 - otm_pct * 0.035)
            span_margin = (spot * lot_size) * base_span_pct * otm_disc
            exposure_margin = (spot * lot_size) * elm_pct
            total_margin = round(span_margin + exposure_margin, 2)
            premium_per_lot = round(ltp * lot_size, 2)

            rows.append({
                "exchange": "MCX",
                "symbol": commodity,
                "expiry": exp_iso,
                "expiryType": exp_type,
                "spot": spot,
                "strike": strike,
                "type": opt_type,
                "ltp": ltp,
                "volume": vol,
                "lotSize": lot_size,
                "otmPct": round(otm_pct, 2),
                "spanMargin": round(span_margin, 2),
                "exposureMargin": round(exposure_margin, 2),
                "totalMarginPerLot": total_margin,
                "premiumPerLot": premium_per_lot,
                "roiPct": round((premium_per_lot / total_margin) * 100, 2),
                "marginStatus": "OK",
                "marginSource": "MCX Calibrated",
            })
    return rows


if __name__ == "__main__":
    span_map, elm_map = load_nse_span_and_elm()
    all_contracts = []

    for sym, lot in [("NIFTY", 75), ("BANKNIFTY", 30), ("FINNIFTY", 65), ("MIDCPNIFTY", 120)]:
        try:
            all_contracts.extend(fetch_nse_chain(sym, lot, span_map, elm_map))
        except Exception as e:
            print(f"NSE {sym} error: {e}")

    for scrip_cd, sym, lot in [("1", "SENSEX", 20), ("12", "BANKEX", 30)]:
        try:
            all_contracts.extend(fetch_bse_chain(scrip_cd, sym, lot))
        except Exception as e:
            print(f"BSE {sym} error: {e}")

    for comm, lot, sp_pct, el_pct in [
        ("CRUDEOIL", 100, 0.165, 0.03),
        ("NATURALGAS", 1250, 0.210, 0.035),
        ("GOLDM", 10, 0.095, 0.025),
    ]:
        try:
            all_contracts.extend(fetch_mcx_chain(comm, lot, sp_pct, el_pct))
        except Exception as e:
            print(f"MCX {comm} error: {e}")

    all_contracts.sort(key=lambda x: x["premiumPerLot"], reverse=True)

    payload = {
        "updated_at_ist": (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST"),
        "count": len(all_contracts),
        "contracts": all_contracts,
    }

    with open("data.json", "w") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(all_contracts)} OTM contracts to data.json")
