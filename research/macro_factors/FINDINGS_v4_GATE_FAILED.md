# v4 gate: failed on 200 random paths, real run NOT executed

`PREREGISTRATION_v4.md`: two fixed predictors (`vix_chg1`, `ret_24h`), two targets (`fwd_ret_24h`, `fwd_absret_24h`),
standardised OLS with Newey-West SE (2 lags), gate on random paths: each test's rejection rate at p < 0.0125 must be
at most 5%. Output: `research/output/macro_factors/v4_null_check.json`.

| test | rejection rate on 200 random paths (expected about 1.25%) | gate (max 5%) |
| --- | --- | --- |
| vix_chg1 ~ fwd_ret_24h | 2.5% | pass |
| vix_chg1 ~ fwd_absret_24h | 5.5% (11 of 200) | **fail** |
| ret_24h ~ fwd_ret_24h | 1.5% | pass |
| ret_24h ~ fwd_absret_24h | 0.5% | pass |

The failing test is about four times its nominal rate. Given 200 paths, a rate of 5.5% against a true 1.25% is very
unlikely to be chance. The likely cause is serial dependence that 2 Newey-West lags does not absorb (the predictor is
a daily step, the target is an absolute return with clustering around the same calendar structure), but this is not
diagnosed. Per the pre-registration, no real-data result is reported for v4.

## Where the research stands

- v1, v2, v3 (time-shift and block methods): invalid or failed gates (see the earlier findings files).
- v4 (standard HAC regression, fixed predictors): gate failed on one of four tests.

No predictive factor for XAUUSD is established. The next step needs an owner decision and a new pre-registration.
Candidate fixes, each to be pre-registered and gated before any real run: more Newey-West lags with a data-driven
bandwidth; a block bootstrap of the regression residuals; or dropping the absolute-return target.
