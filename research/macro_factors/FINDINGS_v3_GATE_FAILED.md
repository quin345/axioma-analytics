# v3 gate: failed, real run NOT executed. No predictive-factor claim can be made from this study yet.

`PREREGISTRATION_v3.md`: family-wise calibration of the selection threshold on random paths, then a gate on 20 fresh
random paths (at most 3 with any selection), then the real run. Output: `research/output/macro_factors/v3_calibration.json`,
log of the run in the session scratch folder.

Calibration (100 random paths, the minimum train time-shift p over the 68 tests):
- 26 of 100 paths had a minimum p of exactly 0.0005, the smallest value B = 2000 shifts can give;
- median minimum p = 0.008 (for 68 independent valid tests the median would be about 0.015).
So the 5th percentile of the minimum is the floor itself, and no threshold above the floor gives a 5% family-wise rate.

Gate: 7 of 20 fresh random paths selected at least one test (limit 3). Failed.

## What the three attempts show

| version | what failed | status |
| --- | --- | --- |
| v1 weekly-block IC | the statistic: the block IC on random walks gives about -0.35 to -0.43 (same as real data, -0.38) | invalid (`FINDINGS_v1_INVALID.md`) |
| v2 per-test time-shift p, fixed threshold | gate: 1 of 5 random paths selected 2 (overlapping targets of one feature) | gate failed (`FINDINGS_v2_GATE_FAILED.md`) |
| v3 family-wise calibration | the time-shift null is anti-conservative for these features: about 26% of random paths have a test at p <= 0.0005 (about 3% expected) | gate failed (this file) |

The time-shift null, which the v2 and v3 protocols depend on, does not behave as a null for these 17 features and 4
targets. The likely reason is that these features are slowly moving or rolling sums of one price path, and shifting
them does not remove the shared-price structure that links them to the targets. This has not been fully diagnosed.

## What this means for the question

No feature has been shown to predict XAUUSD returns or volatility with any of the three protocols. The data are not
evidence against prediction either: the real-data runs were never executed under a valid protocol.

Not established: that VIX, the 10-year yield, or any multi-timeframe price feature predicts gold. Established: the
tests we would use to answer that give false positives on random price paths at the rates above.

## Options (for the owner to choose; each one needs a new pre-registration before any real run)

1. A null that is closer to the data-generating process: a parametric bootstrap from a fitted model of the real
   returns (for example AR plus GARCH on H1 log returns, macro held fixed), with the calibration on that null.
2. Prediction with HAC standard errors (Newey-West) on non-overlapping samples, using only a few pre-chosen features
   (for example VIX change and the 24-hour return), with no search.
3. More data before any test: XAUUSD bars before 2024-02-19 are not in the broker's history we have collected; the
   macro series do go back to 1990.
