# Trade warehouse and execution scorecard

All autotrade instance journals in one QuestDB store, the per-trade implementation-shortfall decomposition,
the weekly CONTINUE / DROP / NEED MORE DATA scorecard and the full execution report. Policy and rules:
docs/EXECUTION_PLAYBOOK.md.

Why here and not research/: research/ is a pipeline over axioma.db that never imports Kusto; this is an ops
job (cron, QuestDB writes, Kusto quotes) over the live bot journals.

```bash
venv/bin/python -m tools.trade_warehouse instances                  # discovered journals (instance, timeframe)
venv/bin/python -m tools.trade_warehouse sync                       # incremental, idempotent mirror into QuestDB
venv/bin/python -m tools.trade_warehouse scorecard                  # weekly one-screen table (reads QuestDB)
venv/bin/python -m tools.trade_warehouse scorecard --days 7 --quotes none   # last week, journal-only legs
venv/bin/python -m tools.trade_warehouse report                     # research/output/execution/report.md + PNG + CSV
venv/bin/python -m pytest -q tools/trade_warehouse/tests            # 23 tests (one uses the local QuestDB, skipped if down)
```

| Module | Purpose |
|---|---|
| journal_src.py | discover `ctrader_autotrade/state/**/autotrade.db`; instance = runs.instance, else config_json, else INSTANCE.json; read-only batched reads |
| sync.py | table map, DEDUP keys, high-water marks (read back from QuestDB), schema tolerance (new journal columns -> ALTER TABLE ADD COLUMN) |
| questdb.py | /exec + ILP over HTTP, values typed by the QuestDB column type |
| load.py | the same frames from QuestDB or straight from the journals |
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
