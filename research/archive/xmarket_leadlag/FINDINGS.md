# Hourly cross-market lead-lag into XAUUSD: result

Protocol: `PREREGISTRATION.md` (committed 560e8d5 before any statistic). Data: Fabric `bars.ctrader_ohlcv`, H1, acgmarkets
49208255, 2024-02-19 to 2026-12-02: 15,779 hourly decision rows (train 9,467; holdout 6,310 after a 24-hour embargo).

## Gate (day-block permutation null, 100 paths)

13 of 100 null paths selected at least one test, rate 0.13 against the limit of 0.15. Passed, but close to the limit.
The real run was executed after the gate passed.

## Real run

- Train: 26 tests (13 predictors x 2 targets). Benjamini-Hochberg at q = 0.10: 0 selected. Smallest train p-value 0.08
  (USD/JPY last hour vs next hour, beta +0.021, q 0.99).
- Holdout: nothing selected, so nothing to confirm.

Conclusion: no cross-market predictor of XAUUSD's next hour or next four hours is supported in the 2.8 years of hourly data
from our broker.

## What this does not cover

- The daily and weekly new data (FRED real yield, breakeven inflation, 2-year yield, dollar index, gold volatility, CFTC
  positioning) were not tested here. A daily test has only about 700 gold observations, the same limit as before, unless
  a longer gold price history is available. FRED no longer publishes its gold price series.
- Power: the hourly test can detect an effect of about 0.03 standardised on train, not smaller.
