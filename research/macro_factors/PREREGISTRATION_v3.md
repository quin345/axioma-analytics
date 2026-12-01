# PRE-REGISTRATION v3: macro and multi-timeframe predictors of XAUUSD (family-wise calibration)

Supersedes the selection and gate rules of v2 (`PREREGISTRATION_v2.md`). Reason: v2's gate failed on random paths
(`FINDINGS_v2_GATE_FAILED.md`): 68 tests are correlated (the same feature against 1h, 4h and 24h targets), so
a fixed per-test threshold lets one chance feature select several tests. Written and committed before any v3
statistic was computed. Do not edit after the first v3 run.

## Unchanged from v2

Question, data, availability rule, the 17 features and 4 targets, the decision sample (every 24th hourly decision
row), the chronological split with the 24-point embargo, the time-shift p-value (B = 2000 shifts, minimum shift 20
points, seed 0, two-sided, p = (1 + #{|IC_shift| >= |IC_real|}) / (B + 1)), and the holdout confirmation rule.
The null generator is the coherent random path of v2 (every price series from one random walk).

## Changed in v3: family-wise selection

1. Calibration (before the real run): simulate C = 100 random paths (seed 1000 + i). On each, compute the train
   time-shift p-value for all 68 tests and record M = the minimum of the 68 p-values.
2. Critical value c = the 5th percentile of the 100 values of M. A test is selected if its real train p-value
   is <= c. This controls the probability that a random path selects any test at about 5%.
3. Holdout confirmation, as v2: same sign as train, and holdout time-shift p < 0.05 / k, k = number of selected tests.
   If k = 0, nothing is confirmed.

## Gate (before the real run)

On G = 20 fresh random paths (seed 5000 + i), the family-wise rule must select at least one test on no more than
3 paths (15%, against a target of 5%). Failing the gate stops the real run and is recorded as a finding.

## Reporting

Every test (train IC, train p, holdout IC, holdout p, selected, confirmed), the calibration value c, the null
distribution of M (summary quantiles), and the gate result.

## Power and scope

As in v2: about 687 sampled points, holdout about 250. Results can confirm only large effects (holdout IC of about
0.12 and up). No trading costs or execution. No features beyond the 17 listed.
