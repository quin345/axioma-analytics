# Quality rules and observed issues: tick analytics

Rules that keep the tick data correct and the checks that verify them, then defects found while writing this model. Issues are
recorded, not fixed. Checked 2026-12-15 against the branch `docs/tick-data-model` and the live host (read-only).

## Quality rules and checks

| Rule | Mechanism | Where |
| --- | --- | --- |
| No duplicate events | QuestDB `DEDUP UPSERT KEYS`; Fabric `PRIMARY KEY ... IGNORE_DUP_KEY = ON`; NATS publish dedup window of 120 s (`duplicate_window`, Msg-Id) | `dataplane/rows/questdb.py`, `dataplane/streams.py`, [04](04-PHYSICAL.md) |
| Idempotent replays | a replay from NATS, a retry of a bulk insert and a re-run of the backfill add nothing | same; backfill reports inserted against duplicate per day |
| Backfill adds nothing new on re-run | `--expect-zero-new` exits 3 if a re-run of a loaded window inserts rows | `tools/ctrader_backfill/__main__.py` |
| Messages match their schema | envelope and payload are validated against `dataplane/schemas/ctrader.depth`, `ctrader.spot`, `envelope`; a bad message is copied to `ops.reject.<stream>` and acked | `dataplane/schema_check.py`, `dataplane/consumer.py` |
| No silent loss in transit | gap detection by (source, run, pseq): a jump is recorded as a gap (`dp_gap`), a repeat as `dup` | `dataplane/gaps.py` |
| Nothing leaves QuestDB before Fabric holds it | the retention backstop compares counts per hour (Fabric at least QuestDB) and refuses otherwise | `dataplane/qdb_retention.py`, `dataplane/p9.py` |
| Hot store shape | `check_p9`: `shape` (hourly partitions, TTL 47 h, WAL), `age` (oldest partition under 48 h), `retired` (`ct_tick`, `ct_backfill_log` gone from QuestDB), `coverage` (Fabric holds what QuestDB lost), `readers` (webapp horizon at most 47 h), `writers`, `timer` | `dataplane/check_p9.py` |
| Bus path equals the old path | `check_p5`: per stream and minute, distinct event ids in Kusto `agg_dom` equal rows in `ct_depth`; event sequence sets equal; ingestion-lag percentiles | `dataplane/check_p5.py` |
| Only usable buckets are analysed | buckets without both best prices are skipped | `analytics._valid_mids` |
| Windows within the store's horizon | a QuestDB window older than 47 h is not served from QuestDB | `depth_source.QuestDepth.check_range` |
| `valid` flag | carried on every `ct_depth` row (boolean); see issue 3 | `ctrader_collector/collector/order_book.py` |

## Observed issues

### 1. Stale `ct_tick` line in PHYSICAL.md (a)

The brief expected `docs/data-model/PHYSICAL.md` to list QuestDB `ct_tick` in its load-path table. It does not: the engines table lists
only `ct_depth`, `ct_spot`, `bn_*`, `at_*`, `dp_*` for QuestDB, and the load-path row names `market.ct_tick` (Fabric). The facts are
right: `dataplane/p9.py:59` has `FABRIC_ONLY = {"ct_tick": ..., "ct_backfill_log": ...}` and the catalog has no QuestDB `ct_tick`. The
load-path row did not say that the QuestDB copy is gone, so one clarifying note was added to that row (Fabric only; QuestDB copy
dropped in P9). `tools/ctrader_backfill/README.md` still describes a QuestDB target "while it still exists"; that is accurate
(`BACKFILL_QDB` unset resolves to off while QuestDB has no `ct_tick`, `dataplane/check_p9.py` `writers` check).

### 2. Cron comment differs between repo and `/etc` (b)

`diff deploy/axioma-ctrader-backfill.cron /etc/cron.d/axioma-ctrader-backfill` shows a difference in lines 1 to 3 only:

| | Header comment |
| --- | --- |
| `/etc/cron.d/axioma-ctrader-backfill` (mtime 2026-11-21 03:37) | `Daily top-up of historical cTrader XAUUSD bid/ask ticks into QuestDB ct_tick (tools/ctrader_backfill).` |
| `deploy/axioma-ctrader-backfill.cron` | `... into Fabric market.ct_tick (primary) and QuestDB ct_tick (tools/ctrader_backfill; BACKFILL_QDB=0 turns the QuestDB write off, BACKFILL_FABRIC=0 the Fabric write; each run logs inserted vs duplicate rows).` |

The schedule line, environment lines and command are identical. The `/etc` file is byte-identical to the repo file as of commit
`dfafce2` (2026-11-21 03:24); the repo comment was rewritten by commit `2e7a915` (P7b, 2026-11-21 14:09) and not reinstalled. The `/etc`
comment is therefore stale; behaviour is unaffected, because the target is decided by `tools/ctrader_backfill/sinks.py` (Fabric
primary; QuestDB only while it has `ct_tick`, which it no longer has). Fix: reinstall the repo file with the `install` command in its
header (root; not done here).

### 3. `valid` is constant and unused

`OrderBook.valid` is set to `True` at construction (`ctrader_collector/collector/order_book.py:14`) and no code assigns it again; the Rust
collector copies the same field (`rust/ct-collector/src/core.rs:117`). No reader in `webapp/` or the dataplane check scripts filters on it. The column
exists in QuestDB and Fabric (`bit`) but carries no information today. Not verified: whether the Rust `ct-collector` ever sets it false.

### 4. The documented VAP jobs are not installed

`webapp/build_vap.py` documents a 5-minute cron and still reads Kusto through `KustoReader` (`webapp/build_vap.py`), which receives no new rows
since 2026-11-23. `webapp/export_vap_run.py` documents a daily Fabric copy. Neither `axioma-vap` nor `axioma-sql-mirror` is in `/etc/cron.d`. Profiles are
produced only by the terminal's Run button and on a first request (`/api/volume-at-price/refresh`, `webapp/app.py` `_compute_vap`, which does use
the platform source). The Fabric `bars.vap_run` (68 rows) against SQLite `vap_run` (108 rows) is consistent with a copy that is not running.

### 5. Misleading source label on VAP responses

`/api/volume-at-price` answers with `source: "kusto"` after a refresh (`webapp/app.py`), even when `WEBAPP_RAW_SOURCE=platform` and Kusto is never queried.

### 6. `check_p5` has lost its reference

It compares Kusto `agg_dom` with `ct_depth`; `agg_dom` receives nothing new, and the checker reports "reference" failure when no stream has one
(`dataplane/check_p5.py` docstring). It cannot gate new work.

### 7. Historical tick key omits the account

`market.ct_tick` is keyed on (`ts`, `broker`, `symbol_id`, `side`, `price`). Ticks of one quote fetched through two accounts of a broker fall into one
row, and a tick cannot be attributed to an account (`tools/ctrader_backfill/README.md`). Two ticks of one side at the same millisecond and price are one row.

### 8. The word "tick" means three things

`/api/tick-gaps`, `/api/ticks` and the "Raw tick data" panel are built on depth events (`ct_depth`), not on `ct_tick` or `ct_spot`. `ct_spot` has no
webapp reader; `ct_tick` is read by research only (`research/strategy_factory/sources.py`).

### 9. Repo unit file differs from the live unit

`deploy/axioma.service` runs as `azureuser` from `/home/azureuser/axioma-analytics`; the live unit (`systemctl cat axioma`) runs as `axioma` from
`/root/axioma-analytics`. The repo copy is not the deployed file. Also `deploy/ctrader-collector@.service` still describes "Event Hub -> KQL" in its
description and header, although the units publish to the bus only (`docs/SYSTEM_MAP.md` records this as cosmetic).

### 10. Identifier types differ and `slot_end` is text

See [04-PHYSICAL.md](04-PHYSICAL.md), "Observed issues (physical level)".

## Not verified

- The rates in [05-DATA-FLOW.md](05-DATA-FLOW.md) are from code comments and `docs/DATA_PLATFORM.md`; no live measurement was taken.
- Whether `export_vap_run.py` targets `axioma-research` `bars.vap_run`.
- Whether the Fabric tables carry a partition scheme (the catalog lists none).
- Whether any terminal view calls `/api/kpis`.
