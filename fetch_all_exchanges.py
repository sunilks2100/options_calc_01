import io
import os
import json
import time
import zipfile
import datetime
import urllib.parse
import xml.etree.ElementTree as ET
import requests
import pandas as pd

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_DAYS_TO_EXPIRY = 31
RELAY_URL = os.environ.get("RELAY_URL", "").strip().rstrip("/")

# Exact subdomains required by each exchange
KITE_INSTRUMENTS_URL = "".join(["https://", "api.kite.trade", "/instruments"])
NSE_BASE = "https://" + "www." + "nseindia.com"
NSE_ARCHIVE_BASE = "https://" + "nsearchives." + "nseindia.com"
BSE_BASE = "https://" + "www." + "bseindia.com"
BSE_API_BASE = "https://" + "api." + "bseindia.com"
MCX_BASE = "https://" + "www." + "mcxindia.com"

def via_relay(target_url):
    if not RELAY_URL:
        return target_url
    return f"{RELAY_URL}/?url={urllib.parse.quote(target_url, safe='')}"

class RelaySession:
    """Carries exchange session cookies & Referer cleanly across Cloudflare Worker calls."""
    def __init__(self, referer=""):
        self.sess = requests.Session()
        self.cookie_jar = {}
        self.referer = referer

    def _update_cookies(self, resp):
        raw = resp.headers.get("X-Set-Cookie", "")
        for part in raw.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                if k.lower() not in ("path", "domain", "expires", "max-age", "samesite", "secure", "httponly"):
                    self.cookie_jar[k.strip()] = v.strip()

    def _build_headers(self, extra=None):
        h = dict(HEADERS)
        if self.referer:
            h["X-Forward-Referer"] = self.referer
            h["Referer"] = self.referer
        if self.cookie_jar:
            h["X-Forward-Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookie_jar.items())
        if extra:
            h.update(extra)
        return h

    def get(self, url, timeout=20, extra_headers=None):
        r = self.sess.get(via_relay(url), headers=self._build_headers(extra_headers), timeout=timeout)
        self._update_cookies(r)
        return r

    def post(self, url, json_body=None, timeout=20, extra_headers=None):
        h = self._build_headers({"Content-Type": "application/json; charset=utf-8", **(extra_headers or {})})
        r = self.sess.post(via_relay(url), json=json_body, headers=h, timeout=timeout)
        self._update_cookies(r)
        return r

EMERGENCY_LOT_SIZES = {
    ("NSE", "NIFTY"): 65,
    ("NSE", "BANKNIFTY"): 30,
    ("NSE", "FINNIFTY"): 60,
    ("NSE", "MIDCPNIFTY"): 120,
    ("BSE", "SENSEX"): 20,
    ("BSE", "BANKEX"): 30,
    ("MCX", "CRUDEOIL"): 100,
    ("MCX", "NATURALGAS"): 1250,
    ("MCX", "GOLDM"): 10,
}

def load_dynamic_lot_sizes():
    exact_map = {}
    symbol_map = {}

    try:
        r = requests.get(via_relay(KITE_INSTRUMENTS_URL), headers=HEADERS, timeout=25)
        if r.status_code == 200 and "instrument_token" in r.text[:200]:
            df = pd.read_csv(io.StringIO(r.text))
            df = df[df["exchange"].isin(["NFO", "BFO", "MCX"]) & df["instrument_type"].isin(["CE", "PE"])].copy()
            ex_rename = {"NFO": "NSE", "BFO": "BSE", "MCX": "MCX"}
            df["ui_ex"] = df["exchange"].map(ex_rename)
            df["expiry_iso"] = pd.to_datetime(df["expiry"], errors="coerce").dt.strftime("%Y-%m-%d")

            for _, row in df.dropna(subset=["expiry_iso", "lot_size"]).iterrows():
                ui_ex = str(row["ui_ex"])
                sym = str(row["name"]).strip().upper()
                exp_iso = str(row["expiry_iso"])
                lot = int(float(row["lot_size"]))
                if lot > 0:
                    exact_map[(ui_ex, sym, exp_iso)] = lot
                    if (ui_ex, sym) not in symbol_map:
                        symbol_map[(ui_ex, sym)] = lot
    except Exception as e:
        print(f"Master instruments lot size fetch warning: {e}")

    return exact_map, symbol_map

def resolve_lot_size(ui_exchange, symbol, expiry_iso, exact_map, symbol_map):
    sym_u = symbol.upper()
    if (ui_exchange, sym_u, expiry_iso) in exact_map:
        return exact_map[(ui_exchange, sym_u, expiry_iso)]
    if (ui_exchange, sym_u) in symbol_map:
        return symbol_map[(ui_exchange, sym_u)]
    return EMERGENCY_LOT_SIZES.get((ui_exchange, sym_u), 1)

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
    rs = RelaySession(referer=NSE_BASE + "/all-reports-derivatives")
    try:
        rs.get(NSE_BASE, timeout=15)
    except Exception:
        pass

    span_lookup = {}
    elm_lookup = {}

    for days_back in range(5):
        dt = datetime.datetime.now() - datetime.timedelta(days=days_back)
        ymd = dt.strftime("%Y%m%d")
        dmy = dt.strftime("%d%m%Y")

        span_url = NSE_ARCHIVE_BASE + f"/archives/nsccl/span/nsccl.{ymd}.s.zip"
        try:
            r = rs.get(span_url, timeout=25)
            if r.status_code == 200 and r.content[:2] == b"PK":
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

                elm_url = NSE_ARCHIVE_BASE + f"/archives/nsccl/volt/ael_{dmy}.csv"
                r_elm = rs.get(elm_url, timeout=20)
                if r_elm.status_code == 200 and "SYMBOL" in r_elm.text[:200].upper():
                    df_elm = pd.read_csv(io.StringIO(r_elm.text))
                    df_elm.columns = [c.strip() for c in df_elm.columns]
                    for _, row in df_elm.iterrows():
                        sym = str(row.get("Symbol", "")).strip()
                        tot_elm = float(row.get("Total ELM%", row.get("Normal ELM%", 2.0)))
                        elm_lookup[sym] = tot_elm / 100.0
                print(f"Loaded NSE SPAN XML for {ymd} ({len(span_lookup)} strikes)")
                break
        except Exception as e:
            print(f"SPAN check ({ymd}) warning: {e}")

    return span_lookup, elm_lookup

def fetch_nse_chain(symbol, exact_lots, symbol_lots, span_lookup, elm_lookup, nse_session):
    url = NSE_BASE + f"/api/option-chain-indices?symbol={symbol}"
    resp = nse_session.get(url, timeout=20)
    resp.raise_for_status()
    data = resp.json()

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
        lot_size = resolve_lot_size("NSE", symbol, exp_iso, exact_lots, symbol_lots)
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

def fetch_bse_chain(scrip_cd, symbol, exact_lots, symbol_lots):
    rs = RelaySession(referer=BSE_BASE + "/markets/Derivatives/DeriReports/DeriOptionchain.html")
    exp_url = BSE_API_BASE + f"/BseIndiaAPI/api/ddlExpiry_New/w?ProductType=IO&scrip_cd={scrip_cd}"
    exp_resp = rs.get(exp_url, timeout=20)
    exp_resp.raise_for_status()
    exp_list = exp_resp.json().get("Table1", [])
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
        lot_size = resolve_lot_size("BSE", symbol, exp_iso, exact_lots, symbol_lots)
        effective_elm = 0.02 + (0.02 if dt_exp == today else 0.0)

        oc_url = BSE_API_BASE + f"/BseIndiaAPI/api/DerivOptionChain_IV/w?Expiry={urllib.parse.quote(raw_exp)}&scrip_cd={scrip_cd}&strprice=0"
        oc_resp = rs.get(oc_url, timeout=20)
        oc_resp.raise_for_status()
        table = oc_resp.json().get("Table", [])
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

def fetch_mcx_chain(commodity, exact_lots, symbol_lots, mcx_session, base_span_pct=0.165, elm_pct=0.03):
    url = MCX_BASE + "/backpage.aspx/GetOptionChain"
    resp = mcx_session.post(url, json_body={"Commodity": commodity, "Expiry": ""}, timeout=20)
    resp.raise_for_status()
    records = resp.json().get("d", {}).get("Data", [])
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
        lot_size = resolve_lot_size("MCX", commodity, exp_iso, exact_lots, symbol_lots)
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
    exact_lots, symbol_lots = load_dynamic_lot_sizes()
    print(f"Loaded {len(exact_lots)} exact expiry lot sizes across exchanges.")
    span_map, elm_map = load_nse_span_and_elm()
    all_contracts = []

    # Prime NSE session once for all indices
    nse_sess = RelaySession(referer=NSE_BASE + "/option-chain")
    try:
        nse_sess.get(NSE_BASE + "/option-chain", timeout=15)
        time.sleep(1)
    except Exception:
        pass

    for sym in ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]:
        try:
            res = fetch_nse_chain(sym, exact_lots, symbol_lots, span_map, elm_map, nse_sess)
            print(f"NSE {sym}: {len(res)} contracts")
            all_contracts.extend(res)
        except Exception as e:
            print(f"NSE {sym} error: {e}")

    for scrip_cd, sym in [("1", "SENSEX"), ("12", "BANKEX")]:
        try:
            res = fetch_bse_chain(scrip_cd, sym, exact_lots, symbol_lots)
            print(f"BSE {sym}: {len(res)} contracts")
            all_contracts.extend(res)
        except Exception as e:
            print(f"BSE {sym} error: {e}")

    # Prime MCX session once for all commodities
    mcx_sess = RelaySession(referer=MCX_BASE + "/market-data/option-chain")
    try:
        mcx_sess.get(MCX_BASE + "/market-data/option-chain", timeout=15)
        time.sleep(1)
    except Exception:
        pass

    for comm, sp_pct, el_pct in [
        ("CRUDEOIL", 0.165, 0.03),
        ("NATURALGAS", 0.210, 0.035),
        ("GOLDM", 0.095, 0.025),
    ]:
        try:
            res = fetch_mcx_chain(comm, exact_lots, symbol_lots, mcx_sess, sp_pct, el_pct)
            print(f"MCX {comm}: {len(res)} contracts")
            all_contracts.extend(res)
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
    print(f"Saved {len(all_contracts)} OTM contracts with dynamic lot sizes to data.json")
