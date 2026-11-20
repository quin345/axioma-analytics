"""Binance XAUUSDT factors for the 1-minute XAUUSD CFD autotrader (pre-registered: hypotheses.py).

    hypotheses.py  pre-registration (B1-B11), protocol, recorded changes
    archive.py     data.binance.vision metrics / 1m klines (premium, index, mark) + funding REST
    cfd.py         metrics_1m bars with the bot's z_poc (research code path), Kusto CFD ticks
    factors.py     point-in-time Binance factors at each bar close (availability lag enforced here)
    econ.py        targets from the bot's real entry time, ax1m execution simulator, B10 delay gain
    stats.py       block IC / partial IC / BH / session vote / Bonferroni, Newey-West, walk-forward
    run.py         CLI (--source archive|questdb, --broker, --start/--end)
    report.py      research/output/binance1m/report.md + PNG/CSV

Imports leadlag (loaders) and pipeline (bot features) as sibling packages: research/ on sys.path.
All times int64 microseconds UTC.
"""
