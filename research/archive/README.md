# Research archive

Closed studies with no positive outcome, archived 2026-12-17. Nothing live imports this folder. Each study keeps its
pre-registration, findings and code, so a result can be checked and nobody tests the same idea twice.

| Study | Question | Verdict | Where to read it |
| --- | --- | --- | --- |
| `leadlag/` | Does Binance gold lead the cTrader gold CFD? | No tradeable lead | `INTERPRETATION.md` |
| `binance5m/` | 21 hypotheses on Binance 5-minute bars | None supported. The screen's "confirmed" labels came from its statistic, not the market | `FINDINGS.md` |
| `macro_factors/` | Do VIX and gold's own 24-hour return predict gold? | No predictor supported (v6, the only version whose gate passed) | `FINDINGS_v6_RESULT.md` |
| `xmarket_leadlag/` | Do 12 other markets predict gold's next hour or 4 hours? | No predictor supported | `FINDINGS.md` |
| `xmarket_all/` | Hourly lead-lag across 43 instruments | 4 pairs picked, none confirmed | `FINDINGS.md` |
| `grid_martingale/` | Grid with martingale sizing, with and without a $500 kill switch | No claimable edge; BTCUSD and ETHUSD accounts ruined without the switch | `strategy_catalog/*-grid-*/card.md` |
| `tp_study.py` | Does a take-profit at 2 x the stop help? | No: it lowered net per trade (ETHUSD not significant) | `docs/CHANGELOG.md` |
| `strategy_catalog/*-rev1-rng60`, `*-rng60-rev1` | Three factory strategies | No edge after costs: XAUUSDT -1.16, BTCUSDT -0.33, ETHUSDT -8.11 bp a trade | `strategy_catalog/INDEX.md` |

## Not archived, and why

| Kept in `research/` | Reason |
| --- | --- |
| `binance1m/`, `binance_wide/` | One confirmed effect: Binance activity predicts the CFD's next-minute volatility. Its sealed confirmation (2027-01-08) can no longer run as registered, because collection stopped |
| `studies/` | Two of its three ideas were rejected, but order-flow momentum is "promising, not proven" |
| `pipeline/`, `strategy_factory/` | Machinery that the bots import |
| `leadlag/`, `binance5m/bars.py` | Only the loaders and statistics that active code imports |
| `strategy_catalog/poc_reversion_*` | Settings of the original bots, not study results. Their expected P&L is negative |
| `embeddings/` | Not run yet, so no outcome |

## Running an archived study

From the repo root, for example `venv/bin/python -m research.archive.leadlag.run --help`. Tests:
`venv/bin/python -m pytest -q research/archive`. `strategy_catalog/` here has the same layout as the live catalog, but the
admin deploy page does not read it. To offer a strategy again, move its folder back to `research/strategy_catalog/`.
