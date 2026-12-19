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
    """Fetch live NSE Index Option Chain and compute exact SPAN + Exposure margin."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://nseindia.com"})
    session.get("https://nseindia.com", timeout=10)
    time.sleep(1)

    url = f"https://nseindia.com{symbol}"
    data = session.get(url, timeout=15).json()
    records = data.get("records", {})
    spot = float(records.get("underlyingValue", 0))
    expiries = records.get("expiryDates", [])
    if not expiries or not spot:
        return []

    nearest_raw = expiries[0]
    dt_exp = datetime.datetime.strptime(nearest_raw, "%d-%b-%Y")
    exp_ymd = dt_exp.strftime("%Y%m%d")
    exp_iso = dt_exp.strftime("%Y-%m-%d")
    is_expiry_day = dt_exp.date() == datetime.date.today()

    base_elm = elm_lookup.get(symbol, 0.02)
    effective_elm = base_elm + (0.02 if is_expiry_day else 0.0)

    rows = []
    for item in records.get("data", []):
        if item.get("expiryDate") != nearest_raw:
            continue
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
            if not (1.0 <= otm_pct <= 12.0):
                continue

            scan_val = span_lookup.get((symbol, exp_ymd, strike, opt_type))
            if scan_val is not None:
                span_margin = max(0.0, (scan_val + ltp) * lot_size)
                source = "NSE SPAN XML"
            else:
                otm_disc = max(0.55, 1.0 - otm_pct * 0.045)
                span_margin = (spot * lot_size) * 0.105 * otm_disc
                source = "NSE Calibrated"

            exposure_margin = (spot * lot_size) * effective_elm
            total_margin = round(span_margin + exposure_margin, 2)
            premium_per_lot = round(ltp * lot_size, 2)

            rows.append({
                "exchange": "NSE",
                "symbol": symbol,
                "expiry": exp_iso,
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
                "marginSource": source,
            })
    return rows


def fetch_bse_chain(scrip_cd, symbol, lot_size):
    """Fetch live BSE Option Chain (SENSEX, BANKEX) & compute SPAN + ELM."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://bseindia.com"})
    session.get("https://bseindia.com", timeout=10)

    exp_url = f"https://bseindia.com{scrip_cd}"
    exp_list = session.get(exp_url, timeout=15).json().get("Table1", [])
    if not exp_list:
        return []

    nearest_exp = exp_list[0]["ExpiryDate"]
    dt_exp = datetime.datetime.strptime(nearest_exp, "%d %b %Y")
    exp_iso = dt_exp.strftime("%Y-%m-%d")
    is_expiry_day = dt_exp.date() == datetime.date.today()

    oc_url = f"https://bseindia.com{nearest_exp}&scrip_cd={scrip_cd}&strprice=0"
    table = session.get(oc_url, timeout=15).json().get("Table", [])
    if not table:
        return []

    spot = float(str(table[0].get("UlaValue", "0")).replace(",", ""))
    effective_elm = 0.02 + (0.02 if is_expiry_day else 0.0)

    rows = []
    for item in table:
        strike = float(str(item.get("Strike_Price", "0")).replace(",", ""))
        for opt_type, prefix in (("CE", "C_"), ("PE", "P_")):
            ltp = float(str(item.get(f"{prefix}Last_Trd_Price", "0")).replace(",", "") or 0)
            vol = int(float(str(item.get(f"{prefix}Vol_Traded", "0")).replace(",", "") or 0))
            if ltp <= 0 or vol <= 0 or spot <= 0:
                continue

            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if not (1.0 <= otm_pct <= 12.0):
                continue

            otm_disc = max(0.55, 1.0 - otm_pct * 0.045)
            span_margin = (spot * lot_size) * 0.106 * otm_disc
            exposure_margin = (spot * lot_size) * effective_elm
            total_margin = round(span_margin + exposure_margin, 2)
            premium_per_lot = round(ltp * lot_size, 2)

            rows.append({
                "exchange": "BSE",
                "symbol": symbol,
                "expiry": exp_iso,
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
                "marginSource": "BSE Calibrated",
            })
    return rows


def fetch_mcx_chain(commodity, lot_size, base_span_pct=0.165, elm_pct=0.03):
    """Fetch live MCX Commodity Option Chain & compute SPAN + ELM."""
    session = requests.Session()
    session.headers.update({**HEADERS, "Referer": "https://mcxindia.com"})
    session.get("https://mcxindia.com", timeout=10)

    url = "https://mcxindia.com"
    records = session.post(url, json={"Commodity": commodity, "Expiry": ""}, timeout=15).json().get("d", {}).get("Data", [])
    if not records:
        return []

    spot = float(records[0].get("UnderlyingValue", 0))
    exp_raw = records[0].get("ExpiryDate", "")
    exp_iso = datetime.datetime.strptime(exp_raw, "%d%b%Y").strftime("%Y-%m-%d")

    rows = []
    for item in records:
        if item.get("ExpiryDate") != exp_raw:
            continue
        strike = float(item.get("StrikePrice", 0))
        for opt_type, prefix in (("CE", "CE_"), ("PE", "PE_")):
            ltp = float(item.get(f"{prefix}LTP", 0) or 0)
            vol = int(item.get(f"{prefix}Volume", 0) or 0)
            if ltp <= 0 or vol <= 0 or spot <= 0:
                continue

            otm_pct = ((strike - spot) / spot * 100) if opt_type == "CE" else ((spot - strike) / spot * 100)
            if not (1.0 <= otm_pct <= 15.0):
                continue

            otm_disc = max(0.55, 1.0 - otm_pct * 0.04)
            span_margin = (spot * lot_size) * base_span_pct * otm_disc
            exposure_margin = (spot * lot_size) * elm_pct
            total_margin = round(span_margin + exposure_margin, 2)
            premium_per_lot = round(ltp * lot_size, 2)

            rows.append({
                "exchange": "MCX",
                "symbol": commodity,
                "expiry": exp_iso,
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

    all_contracts.sort(key=lambda x: x["roiPct"], reverse=True)

    payload = {
        "updated_at_ist": (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M:%S IST"),
        "count": len(all_contracts),
        "contracts": all_contracts,
    }

    with open("data.json", "w") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(all_contracts)} OTM contracts to data.json")
