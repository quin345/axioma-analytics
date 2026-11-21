# ctrader_backfill

One-off tool that downloads historical XAUUSD bid/ask ticks from the cTrader Open API
(`ProtoOAGetTickDataReq`) into the local QuestDB tables `ct_tick` and `ct_backfill_log`.

## Safety
* Read-only. `guard.py` whitelists the payload types that may be sent (application auth,
  account auth, symbols list, get-tick-data, version, heartbeat); anything else raises
  `ForbiddenMessage` before it reaches the wire (tests in `tests/test_backfill.py`).
* One connection, at most 2 requests/s (API limit is 5/s for historical data). Rate-limit
  answers are retried with 5/20/60 s backoff, any other error aborts the run.
* No token refresh: an expired token aborts. Credentials come from the collector env files
  (`--env-file`), are parsed in-process and never logged.
* Reuses the vendored client in `/root/data-mining-project/src` (override with
  `CTRADER_OPEN_API_SRC`).

## Usage (from the repo/worktree root)
    venv/bin/python -m tools.ctrader_backfill --env-file /etc/ctrader-collector/icmarketssc-48664595-XAUUSD.env --from 2025-12-11 --to 2026-11-20
    tools/ctrader_backfill/run_all.sh            # active brokers (icmarketssc; BROKERS=... to override)
    FROM=2026-11-21 tools/ctrader_backfill/run_all.sh   # daily top-up (re-fetches today's partial day)

Resumable: completed (broker, side, UTC day) units are appended to
`tools/ctrader_backfill/checkpoint.jsonl` (gitignored) and skipped on rerun. A day that ends
within 1 h of "now" is written but not checkpointed ("partial"), so it is fetched again next
time; QuestDB `DEDUP UPSERT KEYS(ts, broker, symbol_id, side, price)` makes re-writes harmless.
The broker-side symbol name is the first entry of `symbols` in the env file
(`XAUUSD` on icmarketssc, `XAUUSD.pro` on acgmarkets); `ct_tick.symbol` is always `XAUUSD`.
acgmarkets was backfilled from 2025-12-11 to 2026-11-20 and its collector was retired on 2026-11-21: its rows
stay in `ct_tick` (and in Fabric) as history, and the daily top-up only fetches icmarketssc.

## API behaviour (verified by experiment)
* Response is **newest first**; `tickData[0]` holds the absolute timestamp (ms) and price
  (1e-5 units), every later element is a delta against the previous one (timestamp deltas
  are negative).
* Max **10000 ticks per response**; `hasMore=true` when the window holds more. Next page:
  `to = oldest timestamp seen` (bounds are inclusive; the duplicate boundary tick is dropped).
* Windows of 1 minute to 8 days were accepted (docs say 1 week max); the tool uses 1 UTC day.
* Quiet weekend days return 0 ticks (status `empty` in `ct_backfill_log`).

## Tables
See `ilp.py` for the DDL. `ct_backfill_log` has one row per (broker, side, day) per run.

## Tests
    venv/bin/python -m pytest tools/ctrader_backfill/tests
