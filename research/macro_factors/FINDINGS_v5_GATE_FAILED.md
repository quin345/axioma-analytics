# v5 gate: failed on 200 random paths, real run NOT executed

`PREREGISTRATION_v5.md`: v4 with the Newey-West automatic lag rule (6 lags at T about 687, against 2 in v4). Gate: each
test's rejection rate at p < 0.0125 at most 5% on 200 random-walk paths. Output:
`research/output/macro_factors/v5_null_check.json`.

| test | v4 (2 lags) | v5 (6 lags) | gate (max 5%) |
| --- | --- | --- | --- |
| vix_chg1 ~ fwd_ret_24h | 2.5% | 4.0% | pass |
| vix_chg1 ~ fwd_absret_24h | 5.5% | 5.5% | **fail** |
| ret_24h ~ fwd_ret_24h | 1.5% | 1.5% | pass |
| ret_24h ~ fwd_absret_24h | 0.5% | 0.5% | pass |

More lags did not reduce the false-positive rate of the failing test: serial dependence in the residuals is therefore not
the cause. The random paths keep the real VIX series, the real timestamps and gaps, and the real sampling; the most
likely source is a dependence between the real VIX changes and the calendar structure that the random walk inherits
(for example the gap pattern around US holidays), which affects the absolute-return target but not the signed return.
Not diagnosed.

## Status

Four estimators or protocols have now been run through a gate on this question (v1 to v5). Each pre-registered gate
has failed or the result was invalid. No predictive factor for XAUUSD is established, and no real-data result for v4 or
v5 is reported.

The only test that fails in v4 and v5 is the absolute-return target for VIX change. The owner may decide to pre-register
a v6 that drops that target (the other three tests have passed the gate in both versions), or to stop the study here.
Either choice needs a new pre-registration committed before any further gate run.
