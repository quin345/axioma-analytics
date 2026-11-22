"""Binance USD-M 5-minute hypothesis screen on our own collector's data (pre-registered: hypotheses.py).

    hypotheses.py  pre-registration: hypotheses, windows, power rule, cost assumptions
    bars.py        5-minute UTC bars per symbol from bn_book_ticker / bn_agg_trade / bn_book_l5 /
                   bn_mark_price (aggregated in SQL: QuestDB SAMPLE BY, Fabric GROUP BY), QuestDB + Fabric
                   merged per bar, coverage per bar, volume-at-price from real traded quantity
    features.py    the screen's feature frame (pipeline.features plus the Binance-only columns)
    coverage.py    full-day counting and the underpowered rule

Runner: research/run_screen_binance5m.py (protocol: pipeline/screen.py, unchanged).
Imports pipeline and common as sibling packages: research/ on sys.path.
"""
