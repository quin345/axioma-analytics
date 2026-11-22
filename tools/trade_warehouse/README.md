# Trade warehouse and execution scorecard

All autotrade instance journals in one QuestDB store, the per-trade implementation-shortfall decomposition,
the weekly CONTINUE / DROP / NEED MORE DATA scorecard and the full execution report. Policy and rules:
docs/EXECUTION_PLAYBOOK.md.

Why here and not research/: research/ is a pipeline over axioma.db that never imports Kusto; this is an ops
job (cron, QuestDB writes, Kusto quotes) over the live bot journals.

```bash
venv/bin/python -m tools.trade_warehouse instances                  # discovered journals (instance, timeframe)
venv/bin/python -m tools.trade_warehouse sync                       # incremental, idempotent mirror into QuestDB and Fabric trading.* (--no-fabric / TW_FABRIC=0)
venv/bin/python -m tools.trade_warehouse scorecard                  # weekly one-screen table (reads Fabric trading.* since P9; --source questdb|journals, env TW_SCORECARD_SOURCE)
venv/bin/python -m tools.trade_warehouse scorecard --source fabric --week 2026-W47   # from Fabric trading.*, one ISO week
venv/bin/python -m tools.trade_warehouse scorecard-compare --week 2026-W47   # P7a gate: QuestDB vs Fabric output identical (exit 1 + diff if not); pre-P9 only: QuestDB at_* keep 47 h after P9
venv/bin/python -m tools.trade_warehouse scorecard --days 7 --quotes none   # last week, journal-only legs
venv/bin/python -m tools.trade_warehouse report                     # research/output/execution/report.md + PNG + CSV
venv/bin/python -m pytest -q tools/trade_warehouse/tests            # 23 tests (one uses the local QuestDB, skipped if down)
```

| Module | Purpose |
|---|---|
| journal_src.py | discover `ctrader_autotrade/state/**/autotrade.db`; instance = runs.instance, else config_json, else INSTANCE.json; read-only batched reads |
| sync.py | table map, DEDUP keys, high-water marks (read back from QuestDB), schema tolerance (new journal columns -> ALTER TABLE ADD COLUMN); P9: at_* are `PARTITION BY HOUR TTL 47 HOURS` and the QuestDB leg sends only rows of the last `--qdb-horizon-h` (48, env TW_QDB_HORIZON_H; 0 = all) |
| questdb.py | /exec + ILP over HTTP, values typed by the QuestDB column type |
| fabric.py, fabric_sync.py | Fabric `trading.*` leg (P7a): same tables/keys as the dump (PK `ts, instance, <key>`), own high-water marks read from Fabric, upsert = delete by key + bulk insert, new journal columns -> ALTER TABLE ADD, text columns widened on demand; short retry budget so an outage never holds the cron lock |
| load.py | the same frames from QuestDB, Fabric or straight from the journals |
| quotes.py | agg_dom (Kusto) best bid/ask as of any ms, day cache (parquet) once a day is complete |
| decompose.py | per-trade decomposition (components sum exactly to net bp), latency legs, maker shadow |
| levers.py | shadow tests: entry / exit timing, stop_k replay, maker entry / exit, risk-gate misses |
| scorecard.py | summaries, CIs, sample planning, verdict rules, integrity alerts |
| report.py | the markdown report |

Notes
- DEMO runs only; dry-run and `adopted` trades (a position found at start-up) are excluded from the stats and
  the adopted ones are listed as alerts.
- The agg_dom feed for account 48664595 is collected from the demo host: it is the same demo account, so
  "feed basis" is depth feed vs the bot's spot feed, not demo vs live.
- Schema v2 journal fields (send quote snapshot, send_ms, broker/recv timestamps) are used when present;
  older trades fall back to the v1 reconstruction (signals.taker_entry/spread, order ts).
