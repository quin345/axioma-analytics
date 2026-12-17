# PRE-REGISTRATION: hourly lead-lag between all acgmarkets instruments

Extends `research/xmarket_leadlag/PREREGISTRATION.md` (13 predictors, XAUUSD target) to every instrument of the broker.
Written and committed before any statistic from the full-universe data was computed. Do not edit after the first run; a
change is a new study with a recorded reason.

## Universe

All 43 instruments whose symbol ends in `.pro` on acgmarkets 49208255: AUDCAD AUDCHF AUDJPY AUDNZD AUDUSD CADCHF CADJPY
CHFJPY EURAUD EURCAD EURCHF EURGBP EURJPY EURNZD EURUSD EUSTX50 GBPAUD GBPCAD GBPCHF GBPJPY GBPNZD GBPSGD GBPUSD GER30
HK50 JPN225 NAS100 NZDCAD NZDCHF NZDJPY NZDUSD UK100 UKOIL US30 US500 USDCAD USDCHF USDHKD USDJPY USDSGD USOIL XAGUSD
XAUUSD. The `.raw` variants and the bare-name copies (EURUSD, GBPUSD, NZDUSD, USDJPY, USDHKD) are excluded: they are the same
instruments on a different price feed. Store symbol = the name without `.pro`. H1 bars, all history the broker has.

## Data and grid

- Bars: Fabric `bars.ctrader_ohlcv`, period H1. Each bar is known at its close (open + 1 h).
- Grid: every hour from the first to the last bar close across the universe. An instrument's missing hour is NaN.
- Return r_i(t): log(close_i(t) / close_i(t-1h)) on the grid (the hour ending at t).

## Pairs and target

- Target j (43 targets): fwd_1h_j(t) = log(close_j(t+1h) / close_j(t)).
- Predictors for target j: r_i(t) for every i != j (42 cross-instrument predictors) and r_j(t) (own last hour, control).
  That is 43 predictors per target, 43 x 43 = 1,849 tests.
- Horizon: the next hour only. The 4-hour target of the XAUUSD study is not repeated here (to limit the number of tests).

## Sample, split and statistic

- Decision rows: grid hours where the target's forward return and the predictor both exist. A pair is only tested if it has
  at least 3,000 rows in the train sample; otherwise it is recorded as "not tested".
- Chronological split at the 60% quantile of decision time (train). Holdout starts 24 hours after the cut (embargo).
- Per test: OLS of target on predictor, both standardised within the sample. Standard errors: Newey-West (HAC) with
  maxlags = floor(4 * (T / 100) ** (2 / 9)), T = rows in the sample.

## Selection (train only)

Benjamini-Hochberg over the tested train p-values at q = 0.10. Selected tests must have a train coefficient of the sign used
for the holdout check.

## Confirmation (holdout, once)

A selected test is confirmed if its holdout coefficient has the same sign as its train coefficient AND its holdout p-value is
below 0.05 / k, k = number of selected tests (Bonferroni). If k = 0, nothing is confirmed. Confirmations are reported as
pairs (predictor -> target), with holdout coefficient and p-value.

## Null check (required before the real run)

One random permutation of calendar days per path (seed 9000 + i, 100 paths): every target's day block is moved to another day,
aligned on hour of day (the same permutation for all targets, so the target-to-target correlation is kept). Predictors are not
changed. This breaks the predictor-target link while keeping each day's shape.

Gate: on the 100 null paths, the train-selection procedure (BH at q = 0.10 over the tested pairs) must select at least one
pair on at most 15% of paths. If it fails, the real run is not executed and the result is recorded as a finding.

## Dependence caveat

Instruments are correlated (USD pairs, index pairs, commodities). BH assumes the tests are positively dependent; the null check
is the empirical control for this. Confirmed pairs share information and should be read as a family, not as independent
findings.

## Power (stated before running)

Train rows per pair are roughly 8,000 to 9,500 (depends on the pair's hours). A standardised coefficient has a standard error
of about 0.01, so an effect of about 0.03 is detectable at the BH threshold on the train sample; holdout confirmation needs a
larger effect, about 0.04 at the Bonferroni level. Smaller effects are not detectable.

## Out of scope

Trading costs, execution, horizons other than 1 hour, predictors other than the same-hour return of each instrument, daily
or weekly data, the `.raw` feed.
