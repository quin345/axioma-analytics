# Bar data source transitions

When each autotrade instance started reading its bars from QuestDB (`ct_depth`, `source = "auto"`: QuestDB
first, KQL fallback per slot) instead of KQL. Times are UTC. Config change merged 2026-11-22 02:12:49 (commit
47f3ea9); a bot picks it up only when restarted, and each restart waited until the bot was flat.

| Instance | Unit | Source before | Source now | Effective (restart) |
|---|---|---|---|---|
| ax1m | `ctrader-autotrade-1m` | kql (QuestDB in shadow) | auto | 2026-11-22 02:12:53 |
| ax5m | `ctrader-autotrade` | kql (QuestDB in shadow) | auto | 2026-11-22 02:12:54 |
| ax15m | `ctrader-autotrade-15m` | kql (QuestDB in shadow) | auto | 2026-11-22 02:12:55 |
| ax30m | `ctrader-autotrade-30m` | kql (QuestDB in shadow) | auto | 2026-11-22 02:12:56 |
| ax1h | `ctrader-autotrade-1h` | kql (QuestDB in shadow) | auto | 2026-11-22 04:20:28 (not flat at 02:12; restarted by the flat-restart helper once flat) |
| ax5m-bn | `ctrader-autotrade-5m-bn` | n/a | questdb_binance (Binance BTCUSDT) | live from its first start, before 2026-11-21 18:05 |

Notes:
- XAUUSD had no rows in QuestDB at the restart (market closed Fridays 22:00 to Sunday 22:00 UTC), so the XAUUSD
  warm-up logged an error and retries; BTCUSD warmed up from QuestDB. After the market reopens, run
  `autotrade --config <cfg> qdb-check --against-kql` for symbol 41 and watch `data_source` risk events.
- Shadow parity before the switch: BTCUSD 561 of 561 slots equal (journalled in `data_parity`).
- Rollback: set `source = "kql"` in the bot's `config*.toml` and restart when flat.

## 2026-11-23: signal from account 48449283, QuestDB only

Owner decision 2026-11-23 (docs/DATA_PLATFORM.md section 13): the cTrader signal comes from the collected account
48449283 (`[signal] XAUUSD = 48449283 / 41, BTCUSD = 48449283 / 114`), `[data] source = "questdb"` (no KQL
fallback). Orders, quotes, stops and the spread guard's quote stay on the .env DEMO account 48664595. All bots are
stopped for the switch and started again on the new configs (no flat-wait needed: owner OK). Fill in the restart
times when the main session runs the runbook.

| Instance | Unit | Source before | Signal stream before | Source now | Signal stream now | Effective (restart) |
|---|---|---|---|---|---|---|
| ax1m | `ctrader-autotrade-1m` | auto | 48664595 / 41, 10026 | questdb | 48449283 / 41, 114 | 2026-11-23 05:01:30 UTC (all 8 bots stopped 04:59, started 05:01:30) |
| ax5m | `ctrader-autotrade` | auto | 48664595 / 41, 10026 | questdb | 48449283 / 41, 114 | 2026-11-23 05:01:30 UTC (all 8 bots stopped 04:59, started 05:01:30) |
| ax15m | `ctrader-autotrade-15m` | auto | 48664595 / 41, 10026 | questdb | 48449283 / 41, 114 | 2026-11-23 05:01:30 UTC (all 8 bots stopped 04:59, started 05:01:30) |
| ax30m | `ctrader-autotrade-30m` | auto | 48664595 / 41, 10026 | questdb | 48449283 / 41, 114 | 2026-11-23 05:01:30 UTC (all 8 bots stopped 04:59, started 05:01:30) |
| ax1h | `ctrader-autotrade-1h` | auto | 48664595 / 41, 10026 | questdb | 48449283 / 41, 114 | 2026-11-23 05:01:30 UTC (all 8 bots stopped 04:59, started 05:01:30) |
| ax5m-bn, ax1m-bn, ax15m-bn | Binance-sourced | questdb_binance | Binance | unchanged | unchanged | restarted with the others only |

What changes for the signal: the same quotes (10 s mids differ by mean 0.00 bp, sd 0.3 bp XAUUSD / 0.6 bp BTCUSD;
identical median spreads), but about twice as many depth events per bucket (the demo feed is throttled), so the
`events` inputs (size signal `events_z`) are on a new scale; their z-scores are computed over the same stream only.
Warm-up after a restart reads only 48449283 rows (BTCUSD from 2026-11-22 05:20, XAUUSD from the 2026-11-22 23:02
reopen): ax1h's BTCUSD bars ending before 2026-11-22 10:00 have a NaN POC (flagged); its z-window is full since 21:00, and every other bot's history fits.

Rollback: the previous configs (`source = "auto"`, no `[signal]` table) from git, restart; this needs the 48664595
collectors running (their QuestDB rows keep 47 h).

