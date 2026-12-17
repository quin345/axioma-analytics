# Grid + martingale, no stop loss (research only)

**RESEARCH ONLY - demo-only at most - NOT deployable to live.** No bot, config, unit, cron job or deploy-catalog
entry runs this. The catalog folders `research/archive/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-martingale/` hold
`card.md` and `results.json` only: no `strategy.toml` (the admin deploy loader lists only folders with one) and no
`card.json` (the strategy factory's `regenerate` / `write_index` read only those), so the cards are not deployable
and are not in `INDEX.md` / `index.json` (factory-generated files).

Rules, split, costs, ruin definition and the choice rule: `PREREGISTRATION.md` (gm-v1, fixed before the run).

**$500 kill switch variant (ks500, addendum A of `PREREGISTRATION.md`).** Same engine with an account kill switch:
at equity <= 9,500 USD (loss of 500 USD from the 10,000 USD start, marked to market) everything is closed at the
market price, all grid orders are cancelled and the account stops. Spacing and factor re-picked on in-sample only.
Cards `research/archive/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-killswitch500/` (card.md + results.json only),
headed "RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog." The switch is a `Params`
field (`kill_loss_usd`, default None = off: the gm-v1 engine bit for bit; `kill_mode` "tick" or "bar_close").

| File | Purpose |
|---|---|
| grid.py | the engine: level sizes and prices, average price, ladder (doubling vs equity, ruin price), drawdown, underwater spells, `simulate` (two baskets on 1m bars, exact ruin crossing) |
| data.py | Binance 1m klines from the main checkout's parsed archive caches (read-only, no download) and funding prints (cached; REST top-up into `research/output/grid_martingale/cache`) |
| run.py | one symbol: in-sample grid and choice, held-out run, rolling starts, block bootstrap, cost sensitivities, ladder, claim rule |
| card.py | card.md + results.json (never strategy.toml / card.json) |
| killswitch.py | ks500 run in two phases: in-sample grid + choice (switch on), then held-out after the choice is written into addendum A.6; reproduction check of the gm-v1 runs with the switch off |
| card_ks.py | the ks500 card (card.md + results.json; never strategy.toml / card.json) |
| tests/ | arithmetic on hand-made paths (sizes, averaging, take-profit, costs, funding, ladder ruin price, drawdown, gaps, ceiling, refined-path invariance), the kill switch (fires at 500 USD, flatten and cancel, no trade after the stop, gap / funding / fill-cost overshoot, bar-close mode, switch-off output pinned to the gm-v1 engine) and both cards |

```bash
cd /path/to/checkout
venv/bin/python -m pytest research/archive/grid_martingale/tests -q
nice -n 10 venv/bin/python -m research.archive.grid_martingale.run --symbol XAUUSD    # also BTCUSD, ETHUSD (about 1 h each)
nice -n 10 venv/bin/python -m research.archive.grid_martingale.killswitch --symbol XAUUSD --phase in_sample
# record the chosen cell in PREREGISTRATION.md A.6, then
nice -n 10 venv/bin/python -m research.archive.grid_martingale.killswitch --symbol XAUUSD --phase held_out
```

Outputs (gitignored): `research/output/grid_martingale/<SYMBOL>/` (results.json, daily equity per variant and
window, rolling-start tables). Runtime is dominated by the rolling starts and the bootstrap (single-threaded
Python, about 10-15 us per 1m bar).
