# Deviation note: research loaders read Fabric (data-platform P7c, decision D10)

Date: 2026-11-21. Applies to the sealed confirmation tests `sealed/confirm_v1.json` (SEAL-1) and
`sealed/confirm_v2.json` (SEAL-V2), runnable from 2027-01-08. The seals themselves (hypotheses,
rules, windows, alpha, SHA-256) are unchanged. Only where the loaders read their input from changed.

## What changed in the loaders

Before: `leadlag.questdb`, `binance_wide.ctick`, `binance_wide.live` read the local QuestDB over HTTP
(`/exp`, `/exec`); `leadlag.kusto` read its parquet cache, then Kusto. QuestDB becomes a 48 h buffer in P9 (24 h until 2026-11-21)
(`ct_tick` and every `bn_*` row older than 48 h disappear), so a run in January could no longer read
the confirmation window from it.

After (`research/common/fabric.py`):

- Every loader takes `source="questdb" | "fabric" | "auto"` (default: env `AXIOMA_RESEARCH_SOURCE`, else
  `auto`; the `leadlag` and `binance1m` CLIs have `--live-source`).
- `auto` reads Fabric (`market.bn_*`, `market.ct_tick`, `archive.kusto_agg_dom_*`) for any chunk that
  starts more than 20 h ago and QuestDB for newer chunks; an empty chunk (or an unreachable QuestDB) is
  retried on the other source.
- `leadlag.kusto` in `auto`: local parquet cache first (unchanged), then Fabric for a finished day, then
  Kusto. `archive.kusto_agg_dom_*` holds only the days that were in the parquet cache.
- Fabric reads select the same columns, rename the datetime2(6) columns to the same int64 microsecond
  names (`DATEDIFF_BIG(microsecond, '1970-01-01', ts)`), and order by `ts` plus the table's id column
  (`update_id`, `agg_id`, `final_update_id`; ct_tick: `price`). QuestDB returns equal-stamp rows in
  arrival order, Fabric in id order; the loaders' own stable sorts (`t_us, update_id` / `t_us, agg_id`)
  make this irrelevant for every consumer except raw `ct_tick` ties (below).
- Nothing else in the analysis code changed: features, tests, thresholds, seals, tier guard are untouched.

What the sealed tests read (so what is affected): the confirm engines (`binance1m_ic`, `overlay`,
`panel`, `closure`, `funding`) read CFD quotes from Kusto `agg_dom` (icmarketssc/41, via
`leadlag.kusto`), `metrics_1m` bars from SQLite, and Binance public aggTrades/klines/funding archives
(data.binance.vision). None of them calls a QuestDB `bn_*` table; `binance_wide.live` (H18/H19 live-only
features, `registry` tiers X) and `binance1m --source questdb` do. The only repointed path on the sealed
route is therefore `leadlag.kusto` (cache, Fabric archive, Kusto) and `binance_wide.ctick` for the Tier A
CFD runs. Bars stay on SQLite (P7d owns `bars.*`).

## Equivalence evidence (2026-11-21, `research/common/equiv_check.py`)

Exactly equal DataFrames (same columns, dtypes, values; NaN = NaN) after a stable sort on all columns,
QuestDB (or the parquet cache) vs Fabric. Result: 49 passed, 0 failed, 1 not comparable. Details in
`equivalence_2026-11-21.json`.

| Loader | Windows | Result |
|---|---|---|
| raw `bn_book_ticker`, `bn_agg_trade`, `bn_book_l2`, `bn_mark_price`, `bn_collector_event` | 2026-11-20 15:00-16:00 (2.30 M book-ticker rows), 2026-11-20 23:30 - 11-21 00:30 (across midnight), 2026-11-21 08:00-09:00 | identical |
| `load_aggtrades`, `load_book_ticker_compact` (10 ms buckets + CKS OFI), `load_l2_features` (also in `auto`) | same three windows | identical |
| `binance_wide.live.load` (1-minute F3 features) | 2026-11-20 15:00-16:00 | identical |
| `ctick.quotes`, `ctick.load_side` bid/ask, both brokers | 2026-11-18, 11-19, 11-20 (up to 345 684 quotes) | identical |
| `kusto.load_cfd_day` acgmarkets/136 (parquet cache vs `archive.kusto_agg_dom_*`) | 2026-11-10, 11-15, 11-19 | identical |

Not covered, by data availability: `bn_book_l5` is not in Fabric until the shipper (P4) runs (the
loader falls back to `bn_book_l2` exactly as before, `load_l2_features` has no l5 rows below 13:15 on
2026-11-21 either way); `archive.kusto_agg_dom_icmarketssc_41` is empty in Fabric (the parquet cache holds
no icmarketssc day with rows either), so the traded broker's `agg_dom` path is still Kusto itself, as
before. Rerun the gate after P4 and after the icmarketssc history is loaded:
`LEADLAG_CACHE=<main checkout>/research/leadlag/cache nice -n 10 venv/bin/python research/common/equiv_check.py`.

Known, bounded difference: Fabric `ct_tick` has a primary key `(ts, broker, symbol_id, side, price)`
with `IGNORE_DUP_KEY`, QuestDB dedups on the same key, so row sets are equal; only the order of two
different-priced ticks with the same stamp differs (`merge_quotes` keeps the last of equal stamps). No
such tie changed a quote on the three tested days (`ctick.quotes` identical).

## Frozen extract (D10, belt and braces)

`freeze_extract.py freeze --start 2026-11-21` wrote the sealed window's live inputs from 2026-11-21
00:00 UTC to 14:00 UTC (the last complete hour when frozen) to
`/root/axioma-analytics/research/binance_wide/frozen/` (gitignored, main checkout; 32 parquet files,
23.3 M rows, 349 MB zstd): `bn_book_ticker`, `bn_agg_trade`, `bn_book_l2`, `bn_book_l5`, `bn_mark_price`
per symbol (BTCUSDT, ETHUSDT, PAXGUSDT, XAGUSDT, XAUTUSDT, XAUUSDT), `bn_collector_event`, and the Kusto
`agg_dom` span (0 rows on that Saturday morning). `FROZEN_MANIFEST.json` (committed) lists file, rows,
min/max `t_us`, SHA-256 and, per table, a row-count cross-check against Fabric for 00:00-13:00
(all equal). `freeze_extract.py verify` re-checks the checksums.

The rest of the window (from 2026-11-21 14:00 UTC on, and everything for SEAL-V2 which starts
2026-11-22) did not exist when frozen. It is read from Fabric (`source=auto`) at confirmation time. To
extend the freeze before the TTL arrives, run `freeze` again with a later `--cut`; it adds files.

## Reading the result of a confirmation run

A confirmation result computed through `source=auto` is a Fabric-sourced result for all data older than
20 h. If a later check shows a discrepancy, rerun the affected loader with `--live-source questdb`
(only possible before P9) or compare to the frozen extract. The seals' pass rules are not touched by this
note.
