# v6 gate: passed on 200 random paths. Real run NOT yet executed.

`PREREGISTRATION_v6.md`: 2 predictors (`vix_chg1`, `ret_24h`) x 1 target (`fwd_ret_24h`), Newey-West with the v5 lag rule,
threshold p < 0.025, gate limit 5% per test on the same 200 random paths (seed 20260101). Output:
`research/output/macro_factors/v6_gate.json`.

| test | rejections on 200 random paths | rate | gate (max 5%) |
| --- | --- | --- | --- |
| vix_chg1 ~ fwd_ret_24h | 9 | 4.5% | pass |
| ret_24h ~ fwd_ret_24h | 4 | 2.0% | pass |

The VIX test is close to the limit: 9 of 200 is within sampling noise of 5%, so the margin is thin. The pre-registration
counts this as a pass.

The gate was run only; the real-data run has not been executed and no real-data result exists for v6.
