"""CFTC disaggregated futures-only positioning, yearly zip files (2010 onward). Only the contracts in CONTRACTS are kept.

Source: https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip (reachable from this environment, checked).
"""
import csv
import io
import zipfile

URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
TFF_URL = "https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"

# CFTC_Contract_Market_Code -> short name for reporting
CONTRACTS = {
    "088691": "GOLD",
    "084691": "SILVER",
    "067651": "WTI_CRUDE",
    "043602": "UST_10Y",
    "099741": "EURO_FX",
    "097741": "JAPANESE_YEN",
    "098662": "USD_INDEX",
}


TFF_CONTRACTS = {
    "043602": "UST_10Y",
    "097741": "JAPANESE_YEN",
    "099741": "EURO_FX",
    "098662": "USD_INDEX",
}


def fetch_zip(year, timeout=180, url=URL):
    """Downloads the yearly zip with curl: cftc.gov answers Python's urllib with 403 (checked 2026-12-02), curl works.
    Returns the bytes, or None when the year has no file (404)."""
    import subprocess
    r = subprocess.run(["curl", "-sS", "-m", str(timeout), "-w", "%{http_code}", "-o", "-",
                        url.format(year=year)], capture_output=True, timeout=timeout + 30)
    if r.returncode != 0:
        raise OSError(f"curl failed for {year}: {r.stderr.decode(errors='replace')[:200]}")
    body, code = r.stdout[:-3], r.stdout[-3:].decode()
    if code == "404":
        return None
    if code != "200":
        raise OSError(f"CFTC {year}: HTTP {code}")
    return body


def _parse_date(text):
    import datetime as dt
    if "-" in text:
        return dt.date.fromisoformat(text)
    m, d, y = text.split("/")
    return dt.date(int(y), int(m), int(d))


def parse_tff_zip(data):
    """Traders in Financial Futures (futures only): leveraged money, asset managers, dealers, per (contract, date)."""
    import datetime as dt
    z = zipfile.ZipFile(io.BytesIO(data))
    name = [n for n in z.namelist() if n.lower().endswith(".txt")][0]
    rd = csv.reader(io.TextIOWrapper(z.open(name), encoding="latin-1"))
    h = [c.strip() for c in next(rd)]
    ix = {c: h.index(c) for c in h}
    date_col = next(c for c in h if c.startswith("Report_Date"))
    required = ["CFTC_Contract_Market_Code", "Market_and_Exchange_Names", "Open_Interest_All",
                "Lev_Money_Positions_Long_All", "Lev_Money_Positions_Short_All",
                "Asset_Mgr_Positions_Long_All", "Asset_Mgr_Positions_Short_All",
                "Dealer_Positions_Long_All", "Dealer_Positions_Short_All"]
    missing = [c for c in required if c not in ix]
    if missing:
        raise ValueError(f"CFTC TFF file lacks columns {missing}")

    def num(row, col):
        v = row[ix[col]].strip()
        return int(float(v)) if v else 0

    out = []
    for row in rd:
        if not row or len(row) < len(h):
            continue
        code = row[ix["CFTC_Contract_Market_Code"]].strip()
        if code not in TFF_CONTRACTS:
            continue
        out.append({
            "contract_code": code,
            "report_date": _parse_date(row[ix[date_col]].strip()),
            "market_name": f"{TFF_CONTRACTS[code]} | {row[ix['Market_and_Exchange_Names']].strip()}"[:128],
            "open_interest": num(row, "Open_Interest_All"),
            "lev_long": num(row, "Lev_Money_Positions_Long_All"),
            "lev_short": num(row, "Lev_Money_Positions_Short_All"),
            "am_long": num(row, "Asset_Mgr_Positions_Long_All"),
            "am_short": num(row, "Asset_Mgr_Positions_Short_All"),
            "dealer_long": num(row, "Dealer_Positions_Long_All"),
            "dealer_short": num(row, "Dealer_Positions_Short_All"),
        })
    return out


def parse_zip(data):
    """Disaggregated (commodities): managed money, producers/merchants, swaps, per (contract, report date)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = [n for n in z.namelist() if n.lower().endswith(".txt")][0]
    rd = csv.reader(io.TextIOWrapper(z.open(name), encoding="latin-1"))
    h = [c.strip() for c in next(rd)]
    ix = {c: h.index(c) for c in h}
    date_col = next(c for c in h if c.startswith("Report_Date"))  # ISO in newer files, MM/DD/YYYY in 2010
    required = ["CFTC_Contract_Market_Code", "Market_and_Exchange_Names", "Open_Interest_All",
                "M_Money_Positions_Long_All", "M_Money_Positions_Short_All", "M_Money_Positions_Spread_All",
                "Prod_Merc_Positions_Long_All", "Prod_Merc_Positions_Short_All", "Swap_Positions_Long_All",
                "Swap__Positions_Short_All"]
    missing = [c for c in required if c not in ix]
    if missing:
        raise ValueError(f"CFTC file lacks columns {missing}")

    def num(row, col):
        v = row[ix[col]].strip()
        return int(float(v)) if v else 0

    out = []
    import datetime as dt
    for row in rd:
        if not row or len(row) < len(h):
            continue
        code = row[ix["CFTC_Contract_Market_Code"]].strip()
        if code not in CONTRACTS:
            continue
        out.append({
            "contract_code": code,
            "report_date": _parse_date(row[ix[date_col]].strip()),
            "market_name": f"{CONTRACTS[code]} | {row[ix['Market_and_Exchange_Names']].strip()}"[:128],
            "open_interest": num(row, "Open_Interest_All"),
            "mm_long": num(row, "M_Money_Positions_Long_All"),
            "mm_short": num(row, "M_Money_Positions_Short_All"),
            "mm_spread": num(row, "M_Money_Positions_Spread_All"),
            "prod_long": num(row, "Prod_Merc_Positions_Long_All"),
            "prod_short": num(row, "Prod_Merc_Positions_Short_All"),
            "swap_long": num(row, "Swap_Positions_Long_All"),
            "swap_short": num(row, "Swap__Positions_Short_All"),
        })
    return out
