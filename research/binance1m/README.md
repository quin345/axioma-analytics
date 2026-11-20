# Binance XAUUSDT factors for the 1-minute XAUUSD CFD bot

Can anything built from Binance's gold perpetual (XAUUSDT, USD-M) improve the 1-minute autotrader
(`ctrader_autotrade`, instance `ax1m`, config.1m.toml)? It scores eleven pre-registered hypotheses
(`hypotheses.py`, fixed 2026-11-20 before any scoring; later changes are listed there with the reason)
against CFD returns from the bot's real entry time, and simulates the bot's execution on CFD ticks.
Results: `FINDINGS.md` (committed) and `research/output/binance1m/report.md` (gitignored).

## Run

```bash
export DB_PATH=/root/axioma-analytics/webapp/data/axioma.db          # metrics_1m, opened read-only
export LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache   # shared aggTrades/bookDepth/Kusto cache
export LEADLAG_ENV_FILE=/root/axioma-analytics/.env                  # Kusto creds (a worktree has no .env)
# archive: data.binance.vision aggTrades, bookDepth, metrics, premiumIndexKlines; CFD = acgmarkets/136
nice -n 10 venv/bin/python research/binance1m/run.py --source archive --broker acgmarkets \
    --start 2026-11-05 --end 2026-11-19
# live QuestDB (bn_book_ticker mid, bn_agg_trade, bn_book_l2, bn_mark_price); CFD = icmarketssc/41
nice -n 10 venv/bin/python research/binance1m/run.py --source questdb --broker icmarketssc \
    --start 2026-11-21 --end 2026-12-12 --out research/output/binance1m/live_icm
# tests (synthetic, no network or database)
venv/bin/python -m unittest discover -s research/binance1m/tests -t research
```

Options: `--lag-ms` (Binance availability lag, default 250; `--lag-sens-ms` 1000 2000), `--entry-s`
(entry after slot_end, default 2.75 = the live bot's median fill; `--entry-sens-s` 2.0 3.5),
`--metrics-lag-s` (B7, default 60; 300 is also reported), `--max-mem-gb` (default 8: the run caps its
own address space, this host is production). A 15-day archive run takes ~2 min and < 2 GB.
With fewer than 300 valid bars the run writes the frame and a coverage report and stops.

## Timing rules (no look-ahead)

T = bar close (slot_end). Binance data is usable at T only if stamped <= T - lag (`factors.py`):
trades and mid ticks by event time, bookDepth snapshots by stamp + 1 s (1-second stamps), 1-minute
klines only once closed (close_time + 1 ms), `metrics` 5-minute rows by create_time + 60 s. The tests
perturb every input stamped after the cut-off and assert that no factor changes. Targets start at
T + 2.75 s (the bot's fill), never at T.

## Execution model (econ.py)

ax1m as configured: BUY if z_poc > 1, SELL if z_poc < -1 (z_poc rebuilt with the research code path the
bot calls), taker at the touch at T + g, spread guard (2 x median spread over 60 bars), no entries
21:49-23:10 UTC, stop max(4 sigma_bar, 3 spread) filled at the triggering tick, time exit at the next
bar close + g, same-side rollover. A "one-bar" variant (every signal bar a separate round trip) is
also reported. Not modelled: size (bp per trade only), kill switch / daily loss latch, the KQL data
gate, partial fills, broker re-quotes.

## Data notes

* `cache/` here holds the new archive types (metrics, premiumIndexKlines, funding), checksum-verified,
  parsed by pandas only. aggTrades, bookDepth and Kusto ticks come from `LEADLAG_CACHE`.
* bookDepth bands are +-0.2 % and +-1..5 % (no +-0.5 %). metrics rows are not time-ordered in the file.
* Live B6 needs 6 h of `bn_mark_price` history before its z-score exists (QuestDB starts 2026-11-20 14:32).
  B7 has no live source (open interest is archive-only here).
* icmarketssc/41 bars start 2026-11-20 05:30 and the Binance archive lags a day, so the
  icmarketssc test has to use the live QuestDB source.
