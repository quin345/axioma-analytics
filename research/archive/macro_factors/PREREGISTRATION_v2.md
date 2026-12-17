# PRE-REGISTRATION v2: macro and multi-timeframe predictors of XAUUSD

Supersedes the statistics of `PREREGISTRATION.md` (v1). Reason: v1's weekly-block IC fails a random-walk null
(`FINDINGS_v1_INVALID.md`). Written and committed before any v2 statistic was computed. Do not edit after the first
v2 run; a change would be a v3 with a recorded reason.

## Unchanged from v1

- Question, data, availability rule (no look-ahead; FRED known from d + 1 day 00:00 UTC; bars known at close).
- The 17 features and the 4 targets (`features.py`, `build()`), including the 24-hour embargo.
- Chronological split at the 60% decision-time quantile (train) and the rest (holdout), with a 24-hour embargo.
- FDR q = 0.10 (Benjamini-Hochberg) over the 68 train tests; alpha = 0.05; holdout confirmation uses Bonferroni.

## Changed in v2

1. Decision sample: one decision per 24 H1 decision rows (the table's rows are hourly closes with data; every 24th
   row is taken in time order). Targets of neighbouring sampled points then (almost) do not overlap, so the
   effective number of observations is the number of sampled points, not the number of hours.
   Sample size: about 687 points over the full period, about 410 in train and 250 in holdout after the embargo.
2. Statistic: the full-sample Spearman rank IC of feature vs target, computed separately on train and on holdout.
   No weekly blocks.
3. Significance (the null): the time-shift null. For each feature x target, the feature column is circularly
   shifted against the target by a random number of sampled points k, drawn uniformly from [20, N - 20] (N is the
   number of sampled points in the sample used), so the shift is at least 20 points (about 20 days) away from
   alignment. Repeat B = 2000 times (seed 0). The two-sided p-value is
   p = (1 + #{|IC_shift| >= |IC_real|}) / (B + 1). This keeps each feature's own autocorrelation and distribution and
   removes only its timing link with the target.
4. Selection (train only): BH q <= 0.10 over the 68 train p-values.
5. Confirmation (holdout, once): a selected test is confirmed if its holdout IC has the same sign as its train IC AND
   its holdout time-shift p-value is below 0.05 / k, where k is the number of selected tests.
6. Reported: every test (train IC, p, q; holdout IC, p; selected; confirmed), not only the selected ones.

## Null check (required before the real run)

`null_check_v2`: on 5 random-walk price paths with the same timestamps, gaps and volatility, the v2 pipeline must
select fewer than 2 tests in total at q <= 0.10 across all 68 tests, and must confirm none. If it fails, v2 is not
run on real data; the protocol is revised and re-pre-registered as v3.

## Power (stated before running)

Each target at about 687 sampled points: the standard error of a full-sample IC is about 0.038; the holdout
standard error is about 0.063. An IC of about 0.12 is the smallest effect the holdout can confirm at the Bonferroni
level. Smaller effects cannot be ruled out. Results rest on about 2.8 years of gold.

## Out of scope

Trading costs and execution; cross-asset data beyond the two FRED series; any feature beyond the 17 listed.
