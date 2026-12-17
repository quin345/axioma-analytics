# v6 real-data result: no predictor supported

`PREREGISTRATION_v6.md`, after the v6 gate passed (`FINDINGS_v6_GATE_PASSED.md`). Target `fwd_ret_24h`, Newey-West with
the v5 lag rule (5 lags), threshold p < 0.025, supported = significant AND the same sign in both halves of the sample.
Output: `research/output/macro_factors/v6_results.csv`.

| predictor | n | beta (sd units) | SE | p | half 1 | half 2 | supported |
| --- | --- | --- | --- | --- | --- | --- | --- |
| vix_chg1 | 543 | -0.00039 | 0.00057 | 0.49 | -0.00134 | +0.00096 | no |
| ret_24h | 402 | -0.00010 | 0.00070 | 0.89 | +0.00003 | -0.00032 | no |

Neither test is significant. The VIX coefficient also changes sign between the two halves, so there is no stable
relation in either half of the sample.

Sample note: the pre-registration's power note assumed 687 sampled points. The tests used 543 and 402, because
pairs with missing VIX history or hourly gaps are dropped. The power for these tests is therefore lower than stated.

Conclusion: under v6 there is no evidence that VIX changes or the 24-hour XAUUSD return predict the next 24-hour XAUUSD
return. The study has not shown that such predictors cannot exist; it has shown that these tests do not find them in
about 2.8 years of gold data.
