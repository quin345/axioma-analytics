# Strategy factory: data inventory per symbol (2026-11-22)

Counts only (rows, first and last timestamps); no feature/target relation was computed. Produced with
`python -m research.strategy_factory inventory` at 2026-11-22 18:35 UTC (full output in the appendix) plus the
Fabric queries listed there. Pre-registration: research/strategy_factory/PREREGISTRATION.md.

## Summary: symbol x source x date range x rows

| Symbol | Source (tier) | Range (UTC) | Rows / files | Enough for the fixed split (40/15/15 valid days)? |
|---|---|---|---|---|
| XAUUSDT | Binance archive 1m klines + index + premium (archive) | 2025-12-11 .. 2026-11-19 (main bw cache; Fabric archive.binance_klines 494,875 rows) | 118 / 96 / 96 files | yes (about 340 days) |
| XAUUSDT | Binance bookDepth archive (archive_depth) | 2025-12-11 .. 2026-11-19 | 342 daily files (main bw cache) | yes |
| XAUUSDT | Binance metrics archive (archive_metrics) | 2025-12-11 .. 2026-11-19 | 344 daily files | yes |
| XAUUSDT | Binance aggTrades archive (not used: klines carry the taker split) | 2025-12-11 .. 2026-11-03 | 328 daily files, 1.3 GB | (yes) |
| XAUUSDT | collector bn_book_ticker / bn_book_l5 (collector) | Fabric from 2026-11-20 14:32 / 2026-11-21 13:15; QuestDB from 2026-11-21 00:00 (47 h) | 25.6 M / 0.42 M (Fabric) | **no**: 1-2 days, 70 valid days needed, earliest about 2027-01-30 |
| XAUUSDT | collector bn_agg_trade, bn_mark_price, bn_depth_snapshot | Fabric from 2026-11-20 14:32 | 0.77 M / 0.19 M / 0.19 M | no (not used by the registry) |
| XAUUSDT x-venue | cTrader icmarketssc 48664595 XAUUSD (41) ticks, Fabric market.ct_tick (cfd_tick) | 2025-12-11 .. 2026-11-22 (backfill log) | 77.9 M ticks | yes |
| XAUUSDT x-venue | cTrader XAUUSD depth: Kusto agg_dom / Fabric market.ct_depth / QuestDB ct_depth, 48664595/41 | 2026-11-20 05:29 .. 21:56 (then weekend; bus copy from 2026-11-21 18:19) | 156 k | no (not used: ct_tick covers the CFD price) |
| XAUUSDT x-venue | cTrader XAUUSD second account 48449283 (live, collector started 2026-11-22) | ct_spot 2 rows (market closed until 2026-11-22 23:00) | 2 | no |
| BTCUSDT | Binance archive 1m klines + index + premium + mark | 2025-12-01 .. 2026-11-19 (main bw cache monthly + daily; Fabric archive 509,760 rows) | 100 / 30 / 30 files | yes |
| BTCUSDT | bookDepth / metrics archive | not cached; data.binance.vision daily files (about 0.6 MB / day bookDepth) | download about 350 + 350 files | yes once downloaded (the run downloads into research/strategy_factory/cache) |
| BTCUSDT | collector bn_book_ticker / bn_book_l5 | from 2026-11-21 08:39 / 13:15 | 58.3 M / 0.94 M | **no** (eligible about 2027-01-30) |
| BTCUSDT x-venue | cTrader icmarketssc 48664595 BTCUSD (10026) depth: agg_dom / market.ct_depth / QuestDB ct_depth (cfd_depth) | Fabric 2026-11-20 05:29 .. now | 344 k | **no**: about 2.5 days |
| BTCUSDT x-venue | cTrader 48449283 BTCUSD (114), live account: market.ct_depth | 2026-11-07 03:52 .. 11-15 04:05 (broker label icmarkets) and 2026-11-22 05:20 .. now (icmarketssc) | 2.77 M | no (about 9 days with a gap; registered tier uses 48664595/10026) |
| BTCUSDT x-venue | cTrader BTCUSD ticks (ct_tick) | none (the backfill covers XAUUSD only) | 0 | - |
| ETHUSDT | Binance archive 1m klines + index + premium | not cached (no research ever loaded ETHUSDT); data.binance.vision monthly files (about 1.9 MB per month for klines) | download about 3 x (11 monthly + 20 daily) files | yes once downloaded |
| ETHUSDT | bookDepth / metrics archive | not cached; daily files | about 350 + 350 files | yes once downloaded |
| ETHUSDT | collector bn_book_ticker / bn_book_l5 | from 2026-11-21 13:43 | 44.9 M / 0.96 M | **no** (eligible about 2027-01-30) |
| ETHUSDT x-venue | cTrader ETHUSD | **no collected stream**; only the bots' journals (ETHUSD symbol 10029, 57 trades, spread about 17.6 bp) | - | - |
| ETHUSDT x-asset | BTCUSDT klines (for E01 / E02) | as BTCUSDT | - | yes |

data.binance.vision is reachable from this host (checked 2026-11-22; HTTP 200 for checksum and zip HEAD).

## What has enough history for a valid discovery / validation / test split

* **Yes (fixed calendar split 2025-12-11 .. 2026-07-31 / 08-02 .. 09-30 / 10-02 .. 11-19):** every hypothesis on the
  Binance archives (klines, index, premium, bookDepth, metrics) for all three symbols, and the XAUUSD CFD tick
  history (X01, X02 for XAUUSDT). About 230 discovery days, 60 validation days, 49 test days.
* **No (registered, refused by the minimum-sample rule):** everything from our own collector (L01 l5_imbalance,
  L02 microprice_deviation, L03 spread_predicts_vol for every symbol) and the BTCUSD CFD depth stream (X01, X02 for
  BTCUSDT). They have 1-2.5 days; the rule needs 70 valid days on their own split, so the earliest date is about
  2027-01-30 if collection stays complete. Collected L2 depth is the binding constraint: Binance archives have only
  the +-1..5 % depth bands at about 30 s (bookDepth), not the 5-level book.
* **ETHUSDT has no cTrader counterpart stream**: its symbol-specific hypotheses are cross-asset (BTCUSDT lead and
  ETH/BTC ratio), and its CFD cost is known only from the bots' ETHUSD journal (spread about 17.6 bp per round trip).

## Cost inputs (descriptive, from the trade warehouse, Fabric trading.at_trade / at_fill)

| CFD | symbol_id | Journalled trades | Median entry spread (bp, round trip) | Mean quoted spread at fills | Commission (median bp per round trip) |
|---|---|---|---|---|---|
| XAUUSD | 41 | 63 | not journalled (older schema); from ct_tick per bar | - | 0.89 |
| BTCUSD | 10026 | 386 | 0.84 | 1.35 | 0 |
| ETHUSD | 10029 | 57 | 17.6 | 18.3 | 0 |

Binance quoted spread (median of collected 10 s quotes, 2026-11-20 .. 21): XAUUSDT 0.028 bp, BTCUSDT 0.017 bp,
ETHUSDT 0.059 bp, i.e. about one tick. The Binance taker fee (4.5 bp per side) dominates path a.

## Appendix: inventory output (2026-11-22 18:35 UTC)

| Store | Table | Key | First | Last | Rows / files |
|---|---|---|---|---|---|
| QuestDB | bn_book_ticker | BTCUSDT | 2026-11-21T08:39:43.664000Z | 2026-11-22T18:34:47.574000Z | 58,315,213 |
| QuestDB | bn_book_ticker | XAUTUSDT | 2026-11-21T00:00:00.132000Z | 2026-11-22T18:34:44.228000Z | 1,025,876 |
| QuestDB | bn_book_ticker | PAXGUSDT | 2026-11-21T00:00:00.069000Z | 2026-11-21T23:31:46.100000Z | 1,821,727 |
| QuestDB | bn_book_ticker | ETHUSDT | 2026-11-21T13:43:13.473000Z | 2026-11-22T18:34:47.588000Z | 44,919,627 |
| QuestDB | bn_book_ticker | XAGUSDT | 2026-11-21T00:00:00.076000Z | 2026-11-21T23:31:46.210000Z | 2,393,688 |
| QuestDB | bn_book_ticker | XAUUSDT | 2026-11-21T00:00:00.005000Z | 2026-11-22T18:34:47.609000Z | 12,449,628 |
| QuestDB | bn_agg_trade | XAGUSDT | 2026-11-21T00:00:00.165000Z | 2026-11-21T23:31:38.664000Z | 38,022 |
| QuestDB | bn_agg_trade | BTCUSDT | 2026-11-21T08:39:43.681000Z | 2026-11-22T18:34:47.678000Z | 3,295,235 |
| QuestDB | bn_agg_trade | XAUTUSDT | 2026-11-21T00:00:00.243000Z | 2026-11-22T18:34:43.856000Z | 100,175 |
| QuestDB | bn_agg_trade | PAXGUSDT | 2026-11-21T00:00:00.242000Z | 2026-11-21T23:31:41.343000Z | 74,469 |
| QuestDB | bn_agg_trade | XAUUSDT | 2026-11-21T00:00:00.243000Z | 2026-11-22T18:34:48.103000Z | 379,265 |
| QuestDB | bn_agg_trade | ETHUSDT | 2026-11-21T13:43:13.358000Z | 2026-11-22T18:34:48.242000Z | 1,508,053 |
| QuestDB | bn_book_l5 | XAGUSDT | 2026-11-21T13:15:03.965000Z | 2026-11-21T23:31:45.314000Z | 126,034 |
| QuestDB | bn_book_l5 | XAUUSDT | 2026-11-21T13:15:04.203000Z | 2026-11-22T18:34:48.279000Z | 421,484 |
| QuestDB | bn_book_l5 | XAUTUSDT | 2026-11-21T13:15:03.406000Z | 2026-11-22T18:34:47.624000Z | 185,668 |
| QuestDB | bn_book_l5 | ETHUSDT | 2026-11-21T13:43:13.606000Z | 2026-11-22T18:34:48.430000Z | 964,804 |
| QuestDB | bn_book_l5 | PAXGUSDT | 2026-11-21T13:15:03.276000Z | 2026-11-21T23:31:46.128000Z | 130,814 |
| QuestDB | bn_book_l5 | BTCUSDT | 2026-11-21T13:15:03.977000Z | 2026-11-22T18:34:48.382000Z | 943,801 |
| QuestDB | bn_depth_snapshot | BTCUSDT | 2026-11-21T08:39:43.751000Z | 2026-11-22T18:30:42.276000Z | 39,210 |
| QuestDB | bn_depth_snapshot | XAUTUSDT | 2026-11-21T00:04:49.597000Z | 2026-11-22T18:29:58.038000Z | 107,200 |
| QuestDB | bn_depth_snapshot | PAXGUSDT | 2026-11-21T00:04:48.589000Z | 2026-11-21T23:29:24.170000Z | 108,430 |
| QuestDB | bn_depth_snapshot | XAGUSDT | 2026-11-21T00:04:47.202000Z | 2026-11-21T23:29:00.728000Z | 108,430 |
| QuestDB | bn_depth_snapshot | ETHUSDT | 2026-11-21T13:43:13.562000Z | 2026-11-22T18:30:21.386000Z | 1,180 |
| QuestDB | bn_depth_snapshot | XAUUSDT | 2026-11-21T00:08:17.227000Z | 2026-11-22T18:28:46.139000Z | 109,200 |
| QuestDB | bn_mark_price | XAUTUSDT | 2026-11-21T00:00:00.000000Z | 2026-11-22T18:34:48.000000Z | 153,239 |
| QuestDB | bn_mark_price | BTCUSDT | 2026-11-21T08:39:44.000000Z | 2026-11-22T18:34:48.000000Z | 122,048 |
| QuestDB | bn_mark_price | XAGUSDT | 2026-11-21T00:00:00.685000Z | 2026-11-21T23:31:45.685000Z | 84,663 |
| QuestDB | bn_mark_price | ETHUSDT | 2026-11-21T13:43:14.004000Z | 2026-11-22T18:34:48.000000Z | 103,878 |
| QuestDB | bn_mark_price | XAUUSDT | 2026-11-21T00:00:00.685000Z | 2026-11-22T18:34:47.685000Z | 153,230 |
| QuestDB | bn_mark_price | PAXGUSDT | 2026-11-21T00:00:00.000000Z | 2026-11-21T23:31:46.005000Z | 84,664 |
| QuestDB | ct_depth | 48664595/10026 | 2026-11-21T18:19:21.284000Z | 2026-11-22T18:34:48.166000Z | 184,831 |
| QuestDB | ct_depth | 48449283/114 | 2026-11-22T05:20:46.265000Z | 2026-11-22T18:34:48.342000Z | 207,838 |
| QuestDB | ct_spot | 48449283/41 | 2026-11-20T21:57:01.000000Z | 2026-11-20T21:57:01.000000Z | 2 |
| QuestDB | ct_spot | 48664595/41 | 2026-11-20T21:57:01.000000Z | 2026-11-20T21:57:01.000000Z | 1 |
| QuestDB | ct_spot | 48664595/10026 | 2026-11-21T18:19:20.792000Z | 2026-11-22T18:34:48.526000Z | 181,729 |
| QuestDB | ct_spot | 48449283/114 | 2026-11-22T05:20:46.106000Z | 2026-11-22T18:34:48.492000Z | 199,121 |
| Fabric | market.bn_book_ticker | XAGUSDT | 2026-11-20 21:49:47.352000 | 2026-11-21 23:31:46.210000 | 2,558,366 |
| Fabric | market.bn_book_ticker | XAUUSDT | 2026-11-20 14:32:49.330000 | 2026-11-22 18:34:21.523000 | 25,645,988 |
| Fabric | market.bn_book_ticker | XAUTUSDT | 2026-11-20 21:49:48.759000 | 2026-11-22 18:34:21.804000 | 1,096,748 |
| Fabric | market.bn_book_ticker | ETHUSDT | 2026-11-21 13:43:13.473000 | 2026-11-22 18:34:22.051000 | 44,913,487 |
| Fabric | market.bn_book_ticker | PAXGUSDT | 2026-11-20 21:49:48.080000 | 2026-11-21 23:31:46.100000 | 1,983,857 |
| Fabric | market.bn_book_ticker | BTCUSDT | 2026-11-21 08:39:43.664000 | 2026-11-22 18:34:22.043000 | 58,309,774 |
| Fabric | market.bn_agg_trade | XAGUSDT | 2026-11-20 21:49:48.040000 | 2026-11-21 23:31:38.664000 | 43,287 |
| Fabric | market.bn_agg_trade | XAUUSDT | 2026-11-20 14:32:49.310000 | 2026-11-22 18:34:21.117000 | 768,403 |
| Fabric | market.bn_agg_trade | ETHUSDT | 2026-11-21 13:43:13.358000 | 2026-11-22 18:34:21.599000 | 1,507,915 |
| Fabric | market.bn_agg_trade | XAUTUSDT | 2026-11-20 21:49:50.265000 | 2026-11-22 18:34:21.077000 | 105,350 |
| Fabric | market.bn_agg_trade | PAXGUSDT | 2026-11-20 21:49:48.080000 | 2026-11-21 23:31:41.343000 | 81,055 |
| Fabric | market.bn_agg_trade | BTCUSDT | 2026-11-21 08:39:43.681000 | 2026-11-22 18:34:21.497000 | 3,295,051 |
| Fabric | market.bn_book_l5 | BTCUSDT | 2026-11-21 13:15:03.977000 | 2026-11-22 18:34:22.034000 | 943,608 |
| Fabric | market.bn_book_l5 | ETHUSDT | 2026-11-21 13:43:13.606000 | 2026-11-22 18:34:22.047000 | 964,556 |
| Fabric | market.bn_book_l5 | PAXGUSDT | 2026-11-21 13:15:03.276000 | 2026-11-21 23:31:46.128000 | 130,814 |
| Fabric | market.bn_book_l5 | XAGUSDT | 2026-11-21 13:15:03.965000 | 2026-11-21 23:31:45.314000 | 126,034 |
| Fabric | market.bn_book_l5 | XAUTUSDT | 2026-11-21 13:15:03.406000 | 2026-11-22 18:34:21.898000 | 185,565 |
| Fabric | market.bn_book_l5 | XAUUSDT | 2026-11-21 13:15:04.203000 | 2026-11-22 18:34:21.902000 | 421,302 |
| Fabric | market.bn_depth_snapshot | ETHUSDT | 2026-11-21 13:43:13.562000 | 2026-11-22 18:30:21.386000 | 1,180 |
| Fabric | market.bn_depth_snapshot | XAUTUSDT | 2026-11-20 21:49:48.454000 | 2026-11-22 18:29:58.038000 | 125,200 |
| Fabric | market.bn_depth_snapshot | PAXGUSDT | 2026-11-20 21:49:47.624000 | 2026-11-21 23:29:24.170000 | 126,430 |
| Fabric | market.bn_depth_snapshot | BTCUSDT | 2026-11-21 08:39:43.751000 | 2026-11-22 18:30:42.276000 | 39,210 |
| Fabric | market.bn_depth_snapshot | XAGUSDT | 2026-11-20 21:49:47.242000 | 2026-11-21 23:29:00.728000 | 126,430 |
| Fabric | market.bn_depth_snapshot | XAUUSDT | 2026-11-20 14:32:49.494000 | 2026-11-22 18:28:46.139000 | 191,200 |
| Fabric | market.bn_mark_price | XAGUSDT | 2026-11-20 21:49:47.685000 | 2026-11-21 23:31:45.685000 | 92,476 |
| Fabric | market.bn_mark_price | XAUUSDT | 2026-11-20 14:32:49.686000 | 2026-11-22 18:34:21.685000 | 187,156 |
| Fabric | market.bn_mark_price | ETHUSDT | 2026-11-21 13:43:14.004000 | 2026-11-22 18:34:22.001000 | 103,852 |
| Fabric | market.bn_mark_price | XAUTUSDT | 2026-11-20 21:49:49 | 2026-11-22 18:34:21 | 161,023 |
| Fabric | market.bn_mark_price | PAXGUSDT | 2026-11-20 21:49:48.001000 | 2026-11-21 23:31:46.005000 | 92,476 |
| Fabric | market.bn_mark_price | BTCUSDT | 2026-11-21 08:39:44 | 2026-11-22 18:34:22.001000 | 122,022 |
| Fabric | market.ct_depth | 48664595/41 | 2026-11-20 05:29:34.036000 | 2026-11-20 21:56:59.627000 | 156,056 |
| Fabric | market.ct_depth | 48449283/114 | 2026-11-07 03:52:54 | 2026-11-22 18:34:11.821000 | 2,766,727 |
| Fabric | market.ct_depth | 48664595/10026 | 2026-11-20 05:29:35 | 2026-11-22 18:34:11.820000 | 344,274 |
| Fabric | market.ct_depth | 49208255/136 | 2026-11-05 08:20:49.490000 | 2026-11-20 21:54:59.900000 | 2,956,918 |
| Fabric | market.ct_spot | 48449283/114 | 2026-11-22 05:20:46.106000 | 2026-11-22 18:34:11.821000 | 198,992 |
| Fabric | market.ct_spot | 48449283/41 | 2026-11-20 21:57:01 | 2026-11-20 21:57:01 | 2 |
| Fabric | market.ct_spot | 48664595/10026 | 2026-11-21 18:19:20.792000 | 2026-11-22 18:34:11.820000 | 181,656 |
| Fabric | market.ct_spot | 48664595/41 | 2026-11-20 21:57:01 | 2026-11-20 21:57:01 | 2 |
| Fabric | market.ct_tick (backfill log) | icmarketssc/41 | 2025-12-11 00:00:00 | 2026-11-22 00:00:00 | 77,888,034 |
| Fabric | market.ct_tick (backfill log) | acgmarkets/136 | 2025-12-11 00:00:00 | 2026-11-20 00:00:00 | 131,623,794 |
| Fabric | archive.binance_klines/klines | BTCUSDT | 2025-12-01 00:00:00 | 2026-11-19 23:59:00 | 509,760 |
| Fabric | archive.binance_klines/mark | XAUUSDT | 2025-12-11 06:08:00 | 2026-11-19 23:59:00 | 493,552 |
| Fabric | archive.binance_klines/premium | BTCUSDT | 2025-12-01 00:00:00 | 2026-11-19 23:59:00 | 508,320 |
| Fabric | archive.binance_klines/premium | XAUUSDT | 2025-12-11 06:08:00 | 2026-11-19 23:59:00 | 493,552 |
| Fabric | archive.binance_klines/index | BTCUSDT | 2025-12-01 00:00:00 | 2026-11-19 23:59:00 | 508,320 |
| Fabric | archive.binance_klines/mark | BTCUSDT | 2025-12-01 00:00:00 | 2026-11-19 23:59:00 | 508,320 |
| Fabric | archive.binance_klines/index | XAUUSDT | 2025-12-11 00:00:00 | 2026-11-19 23:59:00 | 493,920 |
| Fabric | archive.binance_klines/klines | XAUUSDT | 2025-12-11 08:05:00 | 2026-11-19 23:59:00 | 494,875 |
| main bw cache | klines | XAUUSDT | 2025-12-11 | 2026-11-19 | 118 |
| local cache | klines | XAUUSDT | 2026-11-20 | 2026-11-21 | 2 |
| local cache | klines | ETHUSDT | 2026-11-18 | 2026-11-21 | 3 |
| main bw cache | klines | BTCUSDT | 2025-12 | 2026-11-19 | 100 |
| local cache | klines | BTCUSDT | 2026-11-20 | 2026-11-21 | 2 |
| main bw cache | indexPriceKlines | XAUUSDT | 2025-12-11 | 2026-11-19 | 96 |
| local cache | indexPriceKlines | ETHUSDT | 2026-11-18 | 2026-11-18 | 1 |
| main bw cache | indexPriceKlines | BTCUSDT | 2025-12 | 2026-11-19 | 30 |
| main bw cache | markPriceKlines | XAUUSDT | 2025-12-11 | 2026-11-19 | 50 |
| main bw cache | markPriceKlines | BTCUSDT | 2025-12 | 2026-11-19 | 30 |
| main bw cache | premiumIndexKlines | XAUUSDT | 2025-12-11 | 2026-11-19 | 96 |
| local cache | premiumIndexKlines | ETHUSDT | 2026-11-18 | 2026-11-18 | 1 |
| main bw cache | premiumIndexKlines | BTCUSDT | 2025-12 | 2026-11-19 | 30 |
| main bw cache | bookDepth | XAUUSDT | 2025-12-11 | 2026-11-19 | 342 |
| local cache | bookDepth | ETHUSDT | 2026-11-18 | 2026-11-18 | 1 |
| local cache | bookDepth | BTCUSDT | 2026-11-18 | 2026-11-18 | 1 |
| main bw cache | metrics | XAUUSDT | 2025-12-11 | 2026-11-19 | 344 |
| local cache | metrics | ETHUSDT | 2026-11-18 | 2026-11-18 | 1 |
| local cache | metrics | BTCUSDT | 2026-11-18 | 2026-11-18 | 1 |
| main bw cache | aggTrades | XAUUSDT | 2025-12-11 | 2026-11-03 | 328 |

data.binance.vision reachable: True

