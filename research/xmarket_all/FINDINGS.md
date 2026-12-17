# Hourly lead-lag across all 43 acgmarkets instruments: result

Protocol: `PREREGISTRATION.md` (committed d13bf8e before any full-universe statistic). Data: Fabric `bars.ctrader_ohlcv`, H1,
acgmarkets 49208255, 43 `.pro` instruments (H1 history from the broker's first bar, about 2024-02 to 2026-12-02). Grid of
24,403 hours; 17,237 decision rows; train 10,342 (cut 2025-10-20 14:36 UTC); holdout 6,871 after a 24-hour embargo.
1,849 tests (43 targets x 43 predictors, including each instrument's own last hour). 1,849 pairs had enough rows to test.

## Gate (day-block permutation null, 100 paths)

10 of 100 null paths had at least one selected pair: rate 0.10 against a limit of 0.15. Passed. The real run followed.

## Real run

- Train: 4 pairs selected at Benjamini-Hochberg q = 0.10 (q about 0.044 each).
- Holdout: none confirmed. The Bonferroni threshold is 0.05 / 4 = 0.0125.

| predictor -> target | train beta | train p | holdout beta | holdout p | confirmed |
| --- | --- | --- | --- | --- | --- |
| EURJPY -> EURGBP | -0.049 | 0.00010 | +0.022 | 0.16 | no (sign flips) |
| UK100 -> EURGBP | -0.069 | 0.00010 | +0.007 | 0.65 | no (sign flips) |
| AUDNZD -> NZDCAD | +0.056 | 0.00004 | -0.036 | 0.050 | no (sign flips) |
| USDSGD -> USDSGD (own hour) | -0.050 | 0.00008 | -0.044 | 0.014 | no (above 0.0125) |

Read-out: no pair held up on holdout. USDSGD's own-hour reversal kept its sign and was closest to confirmation (p 0.014 against a
threshold of 0.0125). The three cross-market pairs flipped sign on holdout. The EURJPY/UK100 -> EURGBP pairs share the euro
leg, and AUDNZD -> NZDCAD shares the NZD leg. A shared leg can produce a relationship from timing differences in quotes or
from the cross-rate arithmetic, and that is a hypothesis to check, not a result.

Conclusion: across all 43 instruments and 1 hour of horizon, no lead-lag predictor is confirmed on holdout.

## Limits

- Holdout is about 6,900 hours. Detectable holdout effects are about 0.04 standardised at the Bonferroni level.
- Instruments are correlated, so the 4 train selections are a family, not independent findings.
- Only the next hour is tested. Horizons other than 1 hour, daily and weekly data, and the `.raw` feed are not covered.
