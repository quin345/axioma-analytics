# v2 gate: failed on random paths, real run NOT executed

`PREREGISTRATION_v2.md` requires a null check before the real run: on random walks, fewer than 2 tests selected and
none confirmed, in each of 5 runs. Result (`research/output/macro_factors/null_check_v2.json`):

| run | selected | confirmed |
| --- | --- | --- |
| 0 | 0 | 0 |
| 1 | 0 | 0 |
| 2 | 2 | 0 |
| 3 | 0 | 0 |
| 4 | 0 | 0 |

Run 2: `macro_x_ret` vs `fwd_ret_1h` (IC 0.228, shift p 0.0005) and vs `fwd_ret_4h` (IC 0.209, p 0.0005). The two
targets overlap, so one chance feature produced both selections. Across all runs, the share of tests with p < 0.05
was 0.015 to 0.059 (mean near 0.03), so the shift null is close to calibrated overall; the gate's rule ("fewer than 2
selected per run") is what the family of 68 correlated tests fails on.

Two harness notes, both recorded:
1. The first gate attempt randomized only the H1 closes and left the real M1 and D1 bars in place (so `d1_mom20` and
   `macro_x_ret` were not null). Fixed so that every price series comes from one random path. Protocol unchanged.
2. The gate threshold was not changed to pass. Under the rule, the real run does not happen. The next protocol (v3)
   calibrates selection against the random-path distribution of the best test, see `PREREGISTRATION_v3.md`.
