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
| ax1h | `ctrader-autotrade-1h` | kql (QuestDB in shadow) | auto | pending: not flat at the 02:12 to 03:42 window; restart when flat (see CHANGELOG for the time) |
| ax5m-bn | `ctrader-autotrade-5m-bn` | n/a | questdb_binance (Binance BTCUSDT) | live from its first start, before 2026-11-21 18:05 |

Notes:
- XAUUSD had no rows in QuestDB at the restart (market closed Fridays 22:00 to Sunday 22:00 UTC), so the XAUUSD
  warm-up logged an error and retries; BTCUSD warmed up from QuestDB. After the market reopens, run
  `autotrade --config <cfg> qdb-check --against-kql` for symbol 41 and watch `data_source` risk events.
- Shadow parity before the switch: BTCUSD 561 of 561 slots equal (journalled in `data_parity`).
- Rollback: set `source = "kql"` in the bot's `config*.toml` and restart when flat.
