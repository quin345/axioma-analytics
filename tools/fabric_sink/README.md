# fabric_sink - research data in the Fabric SQL database `axioma-research`

Bulk loader + verifier. Sources are read-only (QuestDB over HTTP SELECT only, SQLite `mode=ro`, parquet caches).

    venv/bin/python -m tools.fabric_sink init                         # schemas, meta tables, target tables
    nohup nice -n 10 venv/bin/python -m tools.fabric_sink load --workers 2 > fabric_load.log 2>&1 &
    venv/bin/python -m tools.fabric_sink verify                       # prints a table, exit 1 on mismatch
    venv/bin/python -m tools.fabric_sink status                       # rows / reserved MB per table
    venv/bin/python -m tools.fabric_sink rebuild                      # move legacy-layout tables to PK rowstore

Options: `--tables market,trading,bars,archive,ct_tick,archive.binance_klines,kusto*`, `--until ISO`
(QuestDB cutoff, exclusive; default start of the current UTC hour), `--workers N` (default 4),
`--limit-slices N`, `--force`.

**Incremental (later slices):** just run `load` again. It re-plans, skips every slice whose latest
`meta.load_log` row is `ok` with the same source row count / file signature, and loads only new or
changed ones (new hours, late-arriving rows on old days, new archive files). `verify` then checks
exactly what was loaded (QuestDB tables up to the max `slice_to` per table).

**After P9 (QuestDB keeps 23 h):** a QuestDB slice is never replaced by fewer rows than Fabric already holds
(`QuestSource.never_shrink`: the loader counts the target slice first and logs `[kept]` instead of deleting it),
so a `load` at the retention edge cannot delete history that now exists only in Fabric. Tables that left QuestDB
(`ct_tick`, `ct_backfill_log`) are skipped with a log line. `verify` of the `market.bn_*` / `trading.*` tables is
only meaningful before P9 (afterwards QuestDB lacks the older days); use `python -m dataplane.check_p9`.

## Layout
`market.*` (QuestDB collector/ctrader tables, same names/columns), `trading.at_*`, `bars.*` (SQLite),
`archive.*` (Binance / Kusto parquet caches), `meta.load_log`, `meta.datasets`.
Types: TIMESTAMP -> datetime2(6) UTC, SYMBOL/STRING/VARCHAR -> varchar(n) sized from data with >= 2x
headroom (nvarchar only when data is not cp1252; the DB collation is SQL_Latin1_General_CP1_CI_AS),
DOUBLE float, LONG bigint, INT int, BOOLEAN bit. SQLite TEXT stays varchar (ISO text stamps kept as is).
Layout rule D3 (mirroring to OneLake): every table is a PK clustered rowstore (DATA_COMPRESSION = PAGE,
`PRIMARY KEY ... WITH (IGNORE_DUP_KEY = ON)`) or a PAGE-compressed heap - never columnstore (Fabric does not
mirror CCI tables). PKs: QuestDB DEDUP UPSERT KEYS (ct_tick: ts, broker, symbol_id, side, price; bn_*: ts, symbol,
...; at_*: ts, instance, ...), SQLite primary keys for bars, archive (symbol[, kind], time[, id]) and kusto
(ts, ingest_ts, seq). Heaps: ct_backfill_log, bn_collector_event, bars.vap_level (no natural key).
`rebuild` converts a table built under an older layout: create `<t>__pk`, INSERT..SELECT per logged slice
inside Fabric, compare per day old vs new, swap with sp_rename in one transaction, drop the old table.
Text columns that are not SYMBOLs get a 128-char sizing floor and `init`/`load` widen (never narrow) existing
varchar columns whose sizing grew. `verify` also prints sys.tables.is_replicated per table.

Archive tables (parsed parquet only; raw zips and `leadlag_copy/` duplicates are not loaded):
`binance_aggtrades(symbol, ts, price, qty, n_fills, side, agg_id)`, `binance_bookdepth`,
`binance_klines(symbol, kind=klines|mark|index|premium, open_time, close_time, ...)`, `binance_metrics`,
`binance_funding`, `binance_minute_flow`, `kusto_agg_dom_<broker>_<symbolId>(ts, ingest_ts, seq, bid, ask)`.
`t_us`/`open_us`/`close_us`/`it_us` microsecond integers became datetime2(6); `m` (minutes) -> `ts`.
The same day can sit in several caches (wide study, lead-lag cache, 1m study; monthly and daily kline
files): rows from a later file whose natural key was already seen in an earlier file are dropped.

## Slices and idempotency
Slice = day (hours for a partial last day or a day > 3 M rows) for the big QuestDB tables, month for small
ones, (symbol, kind, day|month) for archive, whole table for SQLite. Per slice: `DELETE` target rows of the
slice, Arrow bulk copy, count, then `meta.load_log` row `ok` / `failed` (`detail` holds slice key and file
signature). Bulk copy runs on its own connection so it is not transactional: the log, not the table, decides
whether a slice is done, and a half-written slice is simply redone. Transient errors (40501, 40613, 49918,
link failures, ...) are retried with exponential backoff and reconnect.

## Load path (benchmark, 1 day of ct_tick = 842,107 rows; `python -m tools.fabric_sink.bench`)
bulkcopy_arrow ~120 k rows/s into a heap, ~75 k into the PK rowstore (per connection; scales ~linearly
with connections), bulkcopy tuples ~29 k, executemany ~9 k, multi-row INSERT ~1.8 k.

## Verification
Per table and per day: row count, min/max time, sum of the table's first float column (rel. 1e-9), source
(QuestDB `group by day`, SQLite, or the parquet files re-read) vs Fabric.

Known limits: QuestDB CSV cannot tell NULL from empty string (empty -> NULL); varchar sizes are fixed at
`init` (a later longer value fails the slice with a truncation error - alter the column); tests:
`venv/bin/python -m pytest -q tools/fabric_sink/tests` (offline).
