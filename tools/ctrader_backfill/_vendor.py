"""Make the vendored cTrader Open API client (data-mining-project) importable."""
import os
import sys

VENDOR_SRC = os.environ.get("CTRADER_OPEN_API_SRC", "/root/data-mining-project/src")
if VENDOR_SRC not in sys.path:
    sys.path.insert(0, VENDOR_SRC)
