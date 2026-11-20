# Changelog

Dated record of changes, decisions and findings, newest first. The current state is in
[SYSTEM_MAP.md](SYSTEM_MAP.md); this file is append-only.

## 2026-11-20

### Merges
- Owner approved merging and deploying each pending branch after review and tests.
- Merged into `main`: `chore/docs-system-map` (includes `chore/worktree-rule`), `feat/binance-collector`, `feat/research-timeframes`, `research/leadlag-orderflow`, `research/binance-1m-factors`.
- `main` no longer carries uncommitted duplicates. A pre-merge backup is in `/root/axioma-premerge-backup-20261120`.
- Tests on `main`: collector 16, lead-lag 19, binance1m 12, research 44, all passing.

### Execution and timeframe programme (started)
- Started: bots for every screen timeframe (ax15m, ax30m, ax1h, demo), on branch `feat/autotrade-timeframes`.
- Started: journal enrichment (broker timestamps, quotes at send and fill, latency legs, reject codes), on branch `feat/autotrade-exec-journal`.
- Started: trade warehouse (all instance journals in QuestDB `at_*`), cost decomposition, execution playbook and the timeframe keep/drop rule, on branch `research/execution-analysis`.
- Added `docs/SYSTEM_MAP.md` (current state) and this changelog. `CLAUDE.md` now requires both to be updated with every task.
- Observed: ax5m hit its 150 bp daily loss latch at 15:57 UTC and was blocked for the rest of the day. ax1m stopped at the Friday close.

### Binance research
- Wide hypothesis study started (≥40 hypotheses in 10 families), on branch `research/binance-wide-hypotheses`. Confirmation will use data from 2026-11-21 on; 2026-11-05..20 is exploratory only.
- Historical cTrader XAUUSD tick backfill started (both brokers, from 2025-12-11), writing to QuestDB `ct_tick`, on branch `feat/ctrader-tick-backfill`.
- Live Binance collection extended to XAGUSDT, PAXGUSDT and XAUTUSDT (`binance-collector@` instances).
- Finding: 1-minute Binance factors (B1–B11, pre-registered). No factor makes the 1m bot's entry profitable. Only B8 (Binance activity → CFD volatility) is confirmed. The base 1m signal loses about −1 bp per trade. Branch `research/binance-1m-factors`.
- Finding: lead-lag. Binance XAUUSDT does not lead the CFD in a tradeable way. Offsets are at the broker-clock noise floor, and order-flow edges are below the spread. Branch `research/leadlag-orderflow`.

### Research timeframes
- Added 15m, 30m and 1h research and export timeframes: 4 h feature windows, z-window floored at 12 bars, IC block of at least 12 bars (4 h / 6 h / 12 h). Added cron exports for each. Branch `feat/research-timeframes`.
- Finding: 15m and 30m agree in sign with 5m and 1m, but no edge survives costs. 1h is too thin to judge.

### Infrastructure
- QuestDB 10.1.0 runs in Docker (`questdb`, localhost only, data in `/var/lib/questdb`).
- Binance XAUUSDT collector deployed as `binance-collector@XAUUSDT` (branch `feat/binance-collector`).
- Removed the broken `spot-collector.service` (old Binance BTC/ETH/SOL spot collector). Its venv and script were gone and it had been crash-looping since 2026-11-17. Its archive in `/root/.openclaw/.../spot_l2_trades/data/archive` was kept.
- Rule: one git worktree per feature or task (branch `chore/worktree-rule`).
