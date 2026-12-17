# v1 result: invalid (weekly-block IC protocol fails its null check)

Run: `python -m research.macro_factors.run --refresh`, protocol in `PREREGISTRATION.md` (committed 4f05964 before any
run). The run produced 30 selected tests, 15 "confirmed" on the holdout, with block t-statistics up to about -11. All
of them are artifacts of the statistic, not findings.

## Why it is invalid

Null check, `null_check.py` (output `research/output/macro_factors/null_check_v1.json`): the same statistic on random
walk price paths with the same timestamps, gaps and volatility gives the same effect.

| feature ~ target | real data, weekly-block IC | 5 random walks, weekly-block IC |
| --- | --- | --- |
| ret_120h ~ fwd_ret_24h | -0.383 (t -12.6) | -0.35, -0.42, -0.40, -0.38, -0.43 |
| ret_24h ~ fwd_ret_24h | -0.318 (t -11.6) | -0.31, -0.31, -0.39, -0.34, -0.37 |
| d1_mom5 ~ fwd_ret_24h | -0.244 (t -8.5) | 0.01, -0.06, 0.00, -0.07, 0.00 |

Full-sample IC with one decision per 24 H1 bars (no blocks), real data: ret_120h +0.027, ret_24h +0.029, d1_mom5 -0.005.
So the big block numbers do not come from gold.

Cause: within a block, a feature (a price change ending at t) and the target (a price change starting at t) share
the price level at t. Weekly blocks then produce a large, systematic rank correlation that does not depend on any
predictive content. The block-t assumes the block-IC values are independent draws around the true IC; they are not.

## What happens next

The protocol is not edited after the first real run (its rule). v1 stays on record here and in CHANGELOG. The study
continues as v2 with a new pre-registration (`PREREGISTRATION_v2.md`), committed before its first run, using a
null that the artifact cannot pass: circular time-shift of each feature against the targets.
