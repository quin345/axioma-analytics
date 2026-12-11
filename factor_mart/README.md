# Factor mart (Portfolio Analytics System, piece 1)

A point-in-time dataset of four risk factors for factor research and backtests: raw files kept as received,
an append-only raw table of every value version, and dbt models and tests on top. It runs on DuckDB today; the
same dbt project has a Snowflake target for the next piece (Airflow, S3, Snowflake).

| Factor | Definition | Inputs |
|---|---|---|
| `yield_curve_slope` | 10-year minus 2-year US Treasury yield, percentage points | FRED `DGS10`, `DGS2` |
| `global_equity` | Daily simple return of the MSCI World ETF (adjusted close) | Yahoo `URTH` |
| `momentum` | 12-month minus 6-month cumulative return, `P/P(-252) - P/P(-126)` | Yahoo `URTH` |
| `carry` | Annualised 3-month forward premium of the base currency against USD, from spot and overnight rates | Yahoo `EURUSD=X`, `GBPUSD=X`; FRED `SOFR`, €STR, SONIA |

## Run it

```bash
python -m venv factor_mart/.venv && factor_mart/.venv/bin/pip install -r factor_mart/requirements.txt pytest
factor_mart/.venv/bin/python -m factor_mart.ingest fetch        # real data (needs FRED and Yahoo reachable)
factor_mart/.venv/bin/python -m factor_mart.ingest sample       # or: synthetic data in the same file formats
cd factor_mart/dbt && DBT_PROFILES_DIR=. ../.venv/bin/dbt build # seeds, models, 42 tests
DBT_PROFILES_DIR=. ../.venv/bin/dbt source freshness
../.venv/bin/dbt docs generate && ../.venv/bin/dbt docs serve   # lineage graph
cd ../.. && factor_mart/.venv/bin/python -m pytest -q factor_mart/tests
```

Paths: `FACTOR_MART_DB` (default `factor_mart/data/factor_mart.duckdb`), `FACTOR_MART_LANDING`
(default `factor_mart/data/landing`). Snowflake: `FACTOR_MART_TARGET=snowflake` plus the `SNOWFLAKE_*` variables in
`dbt/profiles.yml`; `raw.observations` must exist there first (piece 2 loads it from S3).

## Layout

```
factor_mart/
├── ingest/            # fetch -> landing file (never rewritten) -> raw.observations (new or changed values only)
│   ├── sources.py     #   series to fetch; tests check it matches dbt/seeds/series_catalog.csv
│   ├── fred.py yahoo.py store.py sample.py __main__.py
├── dbt/
│   ├── seeds/         # series_catalog (publication lag, day count), fx_pairs, factor_catalog
│   ├── models/staging/       stg_observations
│   ├── models/intermediate/  int_series_vintages, int_series_first_release, int_series_latest, int_factor_*
│   ├── models/marts/         fct_factor_daily, dim_factor_lineage
│   ├── macros/factors_as_of.sql   # the only way a backtest should read the mart
│   └── tests/         # generic: unique_combination, known_on_or_after, within_range; 4 singular tests
└── tests/test_ingest.py
```

## Point in time

1. **Every version is kept.** The loader inserts a row only when a value is new or changed, stamped with
   `fetched_at`. A FRED revision becomes vintage 2; vintage 1 stays. Reloading the same file inserts nothing.
2. **Each vintage has a window.** `int_series_vintages.known_from` is the assumed publication time for the first
   vintage (`obs_date + publication_lag_days` at `publish_hour_utc`, or the fetch time if that was earlier), and the
   fetch time for a revision. `known_to` is when the next vintage replaced it.
3. **Factors use first-release values** and carry `known_at`, the time every input was public (for a window, the
   latest input in it).
4. **Backtests read through `factors_as_of(ts)`**, which returns only rows with `known_at <= ts`.

Tests that guard it: `known_on_or_after` (nothing is known before the day it describes),
`assert_vintage_windows_ordered`, `assert_as_of_excludes_later_data`, and `assert_momentum_from_past_prices`
(recomputes momentum from earlier prices only). Planting a forward-looking window or a negative publication lag
makes the build fail (checked 2026-12-11).

## Assumptions to check

- **Publication times** in `series_catalog.csv` are estimates: Treasury yields and overnight rates one day after the
  observation, ETF and FX closes the same evening UTC. A history loaded today is treated as known at those times.
- **Series ids**: `ECBESTRVOLWGTTRMDMNRT` (€STR) and `IUDSOIA` (SONIA) are written from documentation and were not
  fetched from this code yet. The first `fetch` on a host with access settles them.
- **Carry** uses simple interest with each currency's day count (USD and EUR ACT/360, GBP ACT/365) and the latest
  rate at most 7 days old. The case study also lists JPY, CHF, CAD, AUD and NZD overnight rates (TONAR, SARON, CORRA,
  AONIA, BKBM); add a row to `series_catalog.csv`, `sources.py` and `fx_pairs.csv` once each has a source.
- **Momentum** is computed on URTH only, as the case study defines it.

## Not built yet

S3 landing, Airflow DAG and the Snowflake load (piece 2); the factor exposure page in Axioma (piece 3).
