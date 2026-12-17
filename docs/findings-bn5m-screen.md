# Findings: the Binance 5-minute hypothesis screen (run 2026-12-11, NOT VALID)

**Status: the screen ran and passed its coverage rule. Its verdicts are not valid and are not a finding.** The three hypotheses
it marked "confirmed" fail a random-walk null and show no pooled predictive content. Do not act on them.

## Run

`research/run_screen_binance5m.py --out research/output/screen_bn5m` (main checkout), exit 0, powered. Window 2026-11-20 to
2026-12-11. Full UTC days: BTCUSDT 19, ETHUSDT 19, XAUUSDT 20, XAUTUSDT 10 (needs 10; its 10 are 11-21, 11-22, 12-03 to 12-10,
with a gap 11-24 to 12-01 where no data was collected). Pre-registered rule met, as written.

## What the screen reported

| hypothesis | IC (discovery, block) | t | verdict |
| --- | --- | --- | --- |
| poc_reversion_4h_quote | 0.349 | 18.1 | confirmed |
| range_reversal_1h | 0.259 | 14.8 | confirmed |
| reversal_5m | 0.118 | 14.6 | confirmed |

## Why these are not findings

1. **The statistic is the block IC the gold study showed to be invalid.** `pipeline/screen.py` takes a rank IC per 4-hour block
   and a t-statistic across blocks. A feature that contains the price at t and a target that contains the price at t with the
   opposite sign produce a large, systematic block correlation with no information. The gold study's v1 showed the same
   artifact (`research/macro_factors/FINDINGS_v1_INVALID.md`).
2. **Random-walk null (same features and timestamps, price path replaced by a random walk built from shuffled real returns):**
   `range_reversal_1h` IC 0.250 (t 13.8) and `reversal_5m` IC 0.105 (t 12.7). These match the real-data values, so the
   "signal" is produced by the statistic, not by the market.
3. **Pooled rank IC does not support the three hypotheses** (rank correlation of signal and next-hour-ahead 12-bar return):

| hypothesis | discovery pooled | discovery non-overlap | holdout pooled | holdout non-overlap |
| --- | --- | --- | --- | --- |
| poc_reversion_4h_quote | +0.007 | -0.012 | -0.005 | -0.015 |
| range_reversal_1h | +0.013 | +0.034 | -0.003 | -0.018 |
| reversal_5m | +0.010 | +0.015 | -0.005 | -0.073 |

The 12-bar forward return, 1-hour horizon. The holdout values are near zero or negative for all three.

The random-walk null did not reproduce `poc_reversion_4h_quote`. Its anchor comes from real quote activity, so breaking the
price path also breaks the anchor. The null is therefore not a clean test for that hypothesis, but the pooled IC (about zero on
both samples) is.

## Other caveats

- XAUTUSDT meets the 10-day rule with exactly 10 full days and an 8-day gap, so its evidence is thin.
- The screen's own pre-registration keeps `pipeline/screen.py` unchanged. Any new screen with a valid statistic needs a new
  pre-registration, a null gate before the real run, and a recorded reason for the change.

## Conclusion

No Binance 5-minute hypothesis is supported. The screen's "confirmed" verdicts reflect the block-IC statistic, not the market.
