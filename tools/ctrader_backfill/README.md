# ctrader_backfill

One-off tool that downloads historical XAUUSD bid/ask ticks from the cTrader Open API
(`ProtoOAGetTickDataReq`) into Fabric `market.ct_tick` / `market.ct_backfill_log` (primary, P7b) and, while it still exists, the local
QuestDB tables `ct_tick` and `ct_backfill_log`.

## Safety
* Read-only. `guard.py` whitelists the payload types that may be sent (application auth,
  account auth, symbols list, get-tick-data, version, heartbeat); anything else raises
  `ForbiddenMessage` before it reaches the wire (tests in `tests/test_backfill.py`).
* One connection, at most 2 requests/s (API limit is 5/s for historical data). Rate-limit
  answers are retried with 5/20/60 s backoff, any other error aborts the run.
* No token refresh: an expired token aborts. App credentials, host and symbol come from the collector env file
  (`--env-file`), parsed in-process and never logged. The access token comes from the per-account store
  `/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json` when that file exists (`TOKEN_DIR` / `AXIOMA_TOKEN_DIR`;
  read only, shared flock, account id checked, the `ctrader_collector/collector/token_source.py` rule); the env file's
  `access_token` is only the fallback when there is no store file (or `TOKEN_SOURCE=env`). The store dir is
  axioma 0700, so run as root (the cron does) or as axioma. The log shows the source and the sha256 fingerprint.
* Reuses the vendored client in `/root/data-mining-project/src` (override with
  `CTRADER_OPEN_API_SRC`).

## Usage (from the repo/worktree root)
    venv/bin/python -m tools.ctrader_backfill --env-file /etc/ctrader-collector/icmarketssc-48664595-XAUUSD.env --from 2025-12-11 --to 2026-11-20
    tools/ctrader_backfill/run_all.sh            # default BROKERS=icmarketssc-48449283 (live host); BROKERS=icmarketssc-48664595 for the demo account
    FROM=2026-11-21 tools/ctrader_backfill/run_all.sh   # daily top-up (re-fetches today's partial day)

Resumable: completed (broker, side, UTC day) units are appended to
`tools/ctrader_backfill/checkpoint.jsonl` (gitignored) and skipped on rerun. A day that ends
within 1 h of "now" is written but not checkpointed ("partial"), so it is fetched again next
time; QuestDB `DEDUP UPSERT KEYS(ts, broker, symbol_id, side, price)` makes re-writes harmless.
The broker-side symbol name is the first entry of `symbols` in the env file
(`XAUUSD` on icmarketssc, `XAUUSD.pro` on acgmarkets); `ct_tick.symbol` is always `XAUUSD`.
acgmarkets was backfilled from 2025-12-11 to 2026-11-20 and its collector was retired on 2026-11-21: its rows
stay in `ct_tick` (and in Fabric) as history. Since 2026-11-23 the daily top-up fetches account 48449283 (live host,
XAUUSD symbol 41, the collected data account) instead of the demo account 48664595; the checkpoint is keyed by
(broker, side, day) and the dedup key has no account column, so both accounts' ticks of the same quote fall together.

## API behaviour (verified by experiment)
* Response is **newest first**; `tickData[0]` holds the absolute timestamp (ms) and price
  (1e-5 units), every later element is a delta against the previous one (timestamp deltas
  are negative).
* Max **10000 ticks per response**; `hasMore=true` when the window holds more. Next page:
  `to = oldest timestamp seen` (bounds are inclusive; the duplicate boundary tick is dropped).
* Windows of 1 minute to 8 days were accepted (docs say 1 week max); the tool uses 1 UTC day.
* Quiet weekend days return 0 ticks (status `empty` in `ct_backfill_log`).

## Targets (P7b)
`sinks.py`: Fabric first, then QuestDB. `BACKFILL_FABRIC=0` / `BACKFILL_QDB=0` switch a target off (at least one
must stay on). `BACKFILL_QDB` unset = auto: the QuestDB target is on only while QuestDB still has `ct_tick`; P9 drops it, so the cron line needs no change (`BACKFILL_QDB=1` would create it again). Fabric's PRIMARY KEY
`(ts, broker, symbol_id, side, price)` WITH `IGNORE_DUP_KEY = ON` makes a re-run harmless; the run counts the rows of
the (broker, symbol, side, UTC day) slice before and after each bulk insert and logs
`rows=N inserted=I duplicate=D` per day/side (also in the `detail` of the Fabric `ct_backfill_log` row) and
`finished: fetched=.. inserted=.. duplicate=..`. The count is exact when the backfill is the only writer of that slice.
Gate: `--expect-zero-new` exits 3 if anything new was inserted, e.g. a re-run of 7 days with a fresh checkpoint:
    BACKFILL_QDB=0 venv/bin/python -m tools.ctrader_backfill --env-file ... --from 2026-11-14 --to 2026-11-20 \
        --checkpoint /tmp/ck.jsonl --expect-zero-new
Fabric writes run in a worker thread so a slow bulk insert does not stall the broker connection. A day is only
checkpointed after every enabled target has written it.

## Tables
See `ilp.py` for the DDL. `ct_backfill_log` has one row per (broker, side, day) per run.

## Tests
    venv/bin/python -m pytest tools/ctrader_backfill/tests
