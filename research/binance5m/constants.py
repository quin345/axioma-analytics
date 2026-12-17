"""Symbols and bar constants of bars.py. The values are those of the closed 5-minute screen's pre-registration
(research/archive/binance5m/hypotheses.py, frozen); a test there checks that the two agree."""
from pipeline.timeframe import Timeframe

SYMBOLS = ("BTCUSDT", "ETHUSDT", "XAUUSDT", "XAUTUSDT")
VENUE = "binance-usdm"            # ctid_trader_account of every Binance instrument in the frame

# the cTrader 5-minute preset's windows; key differs so nothing mistakes it for metrics_5m
TF_BN5M = Timeframe("bn5m", 5, "binance:bn_book_ticker+bn_agg_trade", (60, 120, 240), zwindow=48, block_hours=4)

# a trade is "large" when price * qty >= this (USDT); ~ the 99th percentile of trade notional on
# 2026-11-21 14:00 .. 2026-11-22 03:00 UTC, rounded down
LARGE_NOTIONAL = {"BTCUSDT": 100_000.0, "ETHUSDT": 75_000.0, "XAUUSDT": 35_000.0, "XAUTUSDT": 6_000.0}
# volume-at-price price grid: trade prices floored to it before the 60-bin profile (~0.2-0.3 bp)
PRICE_QUANTUM = {"BTCUSDT": 1.0, "ETHUSDT": 0.05, "XAUUSDT": 0.1, "XAUTUSDT": 0.1}
