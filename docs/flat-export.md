# 5-minute research metrics (`metrics_5m`)

`webapp/export_flat.py` records every metric the terminal computes in the
**`metrics_5m` table of the local SQLite database** (`webapp/data/axioma.db`,
`DB_PATH`), next to `vap_run`: **one row per instrument per 5-minute slot**. It
calls the same `analytics.py` functions the `/api/*` routes use, on the same
10-second buckets, so a stored value matches what that card would show over
that slot.

The same export runs at five resolutions: `metrics_1m`, `metrics_5m`, `metrics_15m`, `metrics_30m` and `metrics_1h`
(`export_flat.TIMEFRAMES`; sections below), each also written to Fabric `bars.metrics_<tf>`. The autotrade bot does not
read these tables. It builds its own bars from 10 s buckets with the same vendored functions, and its timeframes
(`ctrader_autotrade/autotrade/timeframe.py`: `TF_1M`, `TF_5M`, `TF_15M`, `TF_30M`, `TF_1H`) mirror `TIMEFRAMES` (slot
width and VAP lookbacks); `ctrader_autotrade/tests/test_timeframe.py` pins the equality, and the bot's feature tests
compare its bars with `metrics_5m` / `metrics_1m` rows (parity by construction, `ctrader_autotrade/DESIGN.md` section 4).
The seven deployed bots trade on 1-minute bars (`metrics_1m` shape: VAP lookback 60 min for the POC).

## Where it lives

| Piece | Where |
|---|---|
| Table | `metrics_5m` in `webapp/data/axioma.db` (gitignored) |
| Storage code | `webapp/db.py`: `ensure_metrics_table`, `save_metrics`, `metrics_summary` |
| Job | `webapp/export_flat.py` |
| Raw depth reads | QuestDB `ct_depth` (`depth_source.QuestDepth`; `fabric` for backfills, `kusto` = the legacy `queries.*_range` path, which reads a table that receives no new rows) |
| Tests | `webapp/tests/test_backend.py` (`test_export_flat_*`) |

The primary key is `(ctid_trader_account, symbol_id, slot_end)`, and writes are
`INSERT OR REPLACE` on it, so a rerun or an overlapping backfill replaces rows
instead of duplicating them. Each run is one transaction (WAL mode), so a
reader never sees a half-written run. `computed_at` stamps when a row was
written. An index on `slot_end` serves cross-sectional reads.

The table is created from the exporter's column list (`export_flat.COLUMNS`).
A metric added there later is added to the table with `ALTER TABLE` on the next
write, and older rows hold NULL for it.

## Time convention (no look-ahead)

All times are UTC. A slot is the half-open interval `[slot_start, slot_end)`,
and every value in a row uses only data stamped before `slot_end`. The VAP
columns are trailing windows that end at `slot_end`.

The live job exports the **last two completed slots**, so the second run
re-captures any ticks that landed late.

**Empty slots.** Every instrument that ticked anywhere in the exported range
gets a row for **every** slot, so the grid is complete. A slot with no ticks
has `has_data = 0`, `events = 0` and NULL prices. Filter on `has_data == 1`
before computing returns. A live run when no instrument ticked at all (the
whole market shut) writes nothing.

## Columns

| Group | Columns |
|---|---|
| Identity | `slot_start`, `slot_end`, `broker`, `ctid_trader_account`, `symbol_id`, `symbol_name`, `standardized_name`, `asset_class` (from the `symbol_mapping` snapshot; blank if unmapped) |
| Activity | `has_data`, `events` (depth updates), `book_buckets` (10s buckets with a two-sided book) |
| Price (mid) | `mid_open`, `mid_high`, `mid_low`, `mid_close`, `log_return`, `change_pct` |
| Spread | `spread_mean`, `spread_median`, `spread_min`, `spread_max`, `rel_spread_mean` |
| Volatility | `realised_vol_pct`: annualised, from 10s log returns within the slot (as `/api/kpis`) |
| Autocorrelation | `acf_lag1..3` (10s returns), `acf_band` (95% bound) |
| Order flow | `flow_buy_events`, `flow_sell_events`, `flow_imbalance` (tick-rule proxy, -1 to +1), `book_imbalance` |
| Burst impact | `burst_threshold`, `burst_count`, `burst_impact_60s_bps` |
| Tick timing | `tick_distinct_timestamps`, `tick_shared_timestamp_share`, `tick_median_gap_ms` |
| Volume-at-price | for `W` in 60/120/180/240: `vap_Wm_poc`, `_va_low`, `_va_high`, `_volume_events`, `_hvn_count`, `_hvn_top_price`, `_coverage` |

Types: identity and timestamps are `TEXT` (ISO-8601 UTC, `...Z`), counts are
`INTEGER` (including `symbol_id`), and every other metric is `REAL`. Prices are
in display units (divided by `PRICE_SCALE`). NULL means "undefined" (for
example, too few points for an autocorrelation).

### Caveats

* **No traded volume exists in the feed.** It is depth-of-market only, so every
  "volume" is a **count of book updates** (hence `volume_events`), and the order
  flow is the tick-rule proxy the terminal labels as such.
* Statistics over one 5-minute slot use at most 30 points of 10-second data, so
  the per-slot volatility and autocorrelation are noisy. Aggregate them across
  slots rather than reading them one at a time.
* `vap_Wm_coverage` < 1 means the window reaches back before the feed's first
  tick, so the profile is built on less history than its name says.
  `export_flat.py --coverage` prints the feed's range.

## Running it

```bash
cd webapp
python export_flat.py                         # last 2 completed slots (cron)
python export_flat.py --start 2026-11-05      # backfill to now
python export_flat.py --symbol 136 --account 49208255 --start 2026-11-13
python export_flat.py --list                  # slots on record per instrument (no Kusto)
python export_flat.py --coverage              # feed's first/last tick
python export_flat.py --timeframe 1m --start 2026-11-05 --chunk-minutes 30   # 1-minute bars
```

`--chunk-minutes` (default 60) sets how many slots one Kusto query covers.
Exit code is 0 unless every instrument failed.

## 1-minute bars (`metrics_1m`)

`--timeframe 1m` (default `5m`) writes the same schema at one-minute resolution
to **`metrics_1m`**, same primary key and upsert semantics. The slot is
`[slot_end - 1 min, slot_end)` on 10-second buckets (6 per slot), and every
per-slot metric is computed exactly as for 5m. The VAP lookbacks keep the
1/4, 1/2, 1 ratios of the longest window, now 1 h: the columns are
`vap_15m_*`, `vap_30m_*`, `vap_60m_*` (no 120m/180m/240m). The timeframes are
defined in `export_flat.TIMEFRAMES`; the default 5m behaviour and `metrics_5m`
are unchanged. `--list --timeframe 1m` summarises the table.

Cron keeps it current (see Schedule below). To refresh a range by hand (idempotent upsert):

```bash
cd webapp
python export_flat.py --timeframe 1m --start 2026-11-19 --chunk-minutes 30
```

With `--start` the VAP `coverage` is measured against the table-wide first tick,
so for an instrument whose own stream starts later than the feed's first tick
the early windows read `coverage = 1` although they hold less history.

## 15-minute, 30-minute and 1-hour bars (`metrics_15m`, `metrics_30m`, `metrics_1h`)

`--timeframe 15m|30m|1h` writes the `metrics_5m` schema at that resolution to
`metrics_15m` / `metrics_30m` / `metrics_1h` (same key and upsert semantics). The VAP
lookbacks are the 5m ones (`vap_{60,120,180,240}m_*`), ending at the slot's close. For a
backfill use a larger `--chunk-minutes` (e.g. 360) so that a 1h export is not one Kusto query per slot.

## Schedule (cron, every 5 minutes)

The 5-minute export runs from cron on the server; the files are kept in the repo as
`deploy/axioma-flat.cron` (install to `/etc/cron.d/axioma-flat`, mode 644) and
`deploy/axioma-flat.logrotate` (to `/etc/logrotate.d/axioma-flat`, mode 644).

- 5m: `*/5 * * * *`, `export_flat.py --recent 3`
- 1m: `* * * * *`, `export_flat.py --timeframe 1m --recent 5` (the 1-minute screen, `docs/findings-1m-screen.md`, and
  the 1-minute bots use these bar definitions)
- 15m: `*/15 * * * *`, `export_flat.py --timeframe 15m --recent 3` (30m: `*/30`, 1h: `0 * * * *`, same flags)

Each job runs as root only to read the root-only `.env`, then drops to the
`axioma` user (owner of `axioma.db`) with `runuser`, so the database and its WAL
files stay owned by the web service's user. `flock -n` skips a run while the
previous one is still going, and `--recent` re-exports a few closed slots, so a
missed or failed run is healed by the next one (idempotent upsert). Logs go to
`/var/log/axioma/flat-{5m,1m,15m,30m,1h}.log`.

After downtime longer than the `--recent` window, backfill by hand, e.g.

```bash
cd webapp && set -a && . ../.env && set +a
runuser -u axioma -- ../venv/bin/python export_flat.py --start 2026-11-20T00:00Z
runuser -u axioma -- ../venv/bin/python export_flat.py --timeframe 1m --start 2026-11-20T00:00Z --chunk-minutes 30
```

## Loading it

```python
import sqlite3, pandas as pd
# Read-only, so a research session can never lock or alter the live record.
conn = sqlite3.connect("file:webapp/data/axioma.db?mode=ro", uri=True)
df = pd.read_sql("SELECT * FROM metrics_5m WHERE has_data = 1 ORDER BY slot_end", conn,
                 parse_dates=["slot_start", "slot_end"])
panel = df.pivot_table(index="slot_end", columns="standardized_name", values="log_return")
```

```bash
sqlite3 -readonly webapp/data/axioma.db \
  "SELECT slot_end, standardized_name, mid_close, realised_vol_pct FROM metrics_5m
    WHERE slot_end >= '2026-11-13' ORDER BY slot_end LIMIT 10"
```

To hand someone a file, dump the table:
`sqlite3 -header -csv -readonly webapp/data/axioma.db "SELECT * FROM metrics_5m" > metrics_5m.csv`.

## Data-platform switches (P7d; production: `questdb` + Fabric sink)

- `EXPORT_FLAT_SOURCE=kusto|questdb|fabric` (or `--source`): the raw depth source. `kusto` (the script's default) reads
  `agg_dom`, which receives no new rows; `questdb` reads `ct_depth` (live, the window including the longest VAP lookback
  must be within 47 h, else the instrument errors and says to use `fabric`); `fabric` reads `market.ct_depth`
  (backfill). Same row shapes, same analytics. `QUESTDB_URL` overrides `http://127.0.0.1:9000`.
- `EXPORT_FLAT_FABRIC=1` (or `--fabric`): after the SQLite write, upsert the same rows (same `computed_at`) into
  Fabric `bars.metrics_<tf>` (DELETE of the slot range then INSERT, per instrument, in one transaction). A Fabric
  failure is logged to stderr (`ERR fabric ...`) and the exit code is unaffected.
- The webapp serves `/api/series` (and the analytics built on it) and `/api/tick-gaps` from QuestDB when
  `WEBAPP_RAW_SOURCE=questdb` and the window lies within 47 h; otherwise Kusto. `WEBAPP_RAW_SOURCE=platform`
  (production) serves every cTrader read from QuestDB and Fabric and never queries Kusto.
- Production cron (`deploy/axioma-flat.cron`, installed at `/etc/cron.d/axioma-flat`): `EXPORT_FLAT_SOURCE=questdb`,
  `EXPORT_FLAT_FABRIC=1`. The exported instruments are every stream the collectors publish to the bus: the streams of
  the running `ctrader-collector@*` units (at the time of writing 48449283 XAUUSD and EURUSD, 21643149 GBPUSD, and
  49208255 NAS100.pro, US500.pro and USOIL.pro; list them with `systemctl list-units 'ctrader-collector@*'`), keyed
  `(broker, account, symbol_id)` in `ct_depth`. Earlier rows of streams whose collector stopped (48664595; 48449283
  BTCUSD) stay in the tables under their own key. The bots' `[signal]` entries name streams of this set by
  (account, symbol id). A backfill older than 47 h uses the Fabric source, e.g. 5m:
  `cd webapp && EXPORT_FLAT_SOURCE=fabric ../venv/bin/python export_flat.py --account 48449283 --start 2026-11-22T05:00 --end <cutover>`
  (as `axioma`, like the cron line).
