# Grid + martingale, no stop loss (research only)

**RESEARCH ONLY - demo-only at most - NOT deployable to live.** No bot, config, unit, cron job or deploy-catalog
entry runs this. The catalog folders `research/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-martingale/` hold
`card.md` and `results.json` only: no `strategy.toml` (the admin deploy loader lists only folders with one) and no
`card.json` (the strategy factory's `regenerate` / `write_index` read only those), so the cards are not deployable
and are not in `INDEX.md` / `index.json` (factory-generated files).

Rules, split, costs, ruin definition and the choice rule: `PREREGISTRATION.md` (gm-v1, fixed before the run).

| File | Purpose |
|---|---|
| grid.py | the engine: level sizes and prices, average price, ladder (doubling vs equity, ruin price), drawdown, underwater spells, `simulate` (two baskets on 1m bars, exact ruin crossing) |
| data.py | Binance 1m klines from the main checkout's parsed archive caches (read-only, no download) and funding prints (cached; REST top-up into `research/output/grid_martingale/cache`) |
| run.py | one symbol: in-sample grid and choice, held-out run, rolling starts, block bootstrap, cost sensitivities, ladder, claim rule |
| card.py | card.md + results.json (never strategy.toml / card.json) |
| tests/ | arithmetic on hand-made paths (sizes, averaging, take-profit, costs, funding, ladder ruin price, drawdown, gaps, ceiling, refined-path invariance) and the card |

```bash
cd /path/to/checkout
venv/bin/python -m pytest research/grid_martingale/tests -q
nice -n 10 venv/bin/python -m research.grid_martingale.run --symbol XAUUSD    # also BTCUSD, ETHUSD (about 1 h each)
```

Outputs (gitignored): `research/output/grid_martingale/<SYMBOL>/` (results.json, daily equity per variant and
window, rolling-start tables). Runtime is dominated by the rolling starts and the bootstrap (single-threaded
Python, about 10-15 us per 1m bar).
