"""What the loader fetches. The dbt seed dbt/seeds/series_catalog.csv describes the same series for the models;
keep the two lists in step (tests/test_ingest.py checks it).

Series ids marked UNVERIFIED were written from documentation and have not been fetched from this code yet:
run `python -m factor_mart.ingest fetch --series <id>` once on a host that reaches the source before relying on it."""

# FRED public CSV endpoint (no API key). Percent units for every rate series below.
FRED_SERIES = {
    "DGS10": "US Treasury 10-year constant maturity, percent",
    "DGS2": "US Treasury 2-year constant maturity, percent",
    "SOFR": "Secured Overnight Financing Rate (USD overnight), percent",
    "ECBESTRVOLWGTTRMDMNRT": "Euro short-term rate, EUR overnight, percent (UNVERIFIED id)",
    "IUDSOIA": "SONIA, GBP overnight, percent (UNVERIFIED id)",
}

# Yahoo Finance chart endpoint, daily bars. Adjusted close is used for returns.
YAHOO_SYMBOLS = {
    "URTH": "iShares MSCI World ETF, USD",
    "EURUSD=X": "EUR/USD spot",
    "GBPUSD=X": "GBP/USD spot",
}

SOURCES = {"fred": FRED_SERIES, "yahoo": YAHOO_SYMBOLS}
