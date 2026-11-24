# Binance-wide hypotheses for the XAUUSD CFD

Can anything on Binance (gold perp XAUUSDT, its index/mark/premium, funding, positioning metrics,
archived depth, other perps: XAG, XPT, PAXG, XAUT, BTC, SPY, QQQ, CL) predict the XAUUSD CFD's
returns, volatility, spread, quote rate or reopen gaps at 1-60 minutes and per session?
59 pre-registered hypotheses in 10 families (`registry.py`, fixed 2026-11-20), a three-tier design
with an untouched, sealed confirmation tier (`PREREGISTRATION.md`), results in `FINDINGS.md`.

## Layout

| File | Role |
| --- | --- |
| `registry.py` | the pre-registration (docstring) and the hypothesis objects; `CHANGES` log |
| `PREREGISTRATION.md` | tiers, confirmation design, selection and pass rules, power, hypothesis table |
| `sealed/` | sealed confirmation lists (`confirm_v*.json`) and their SHA-256 |
| `tiers.py` | the Tier B guard (no data >= 2026-11-21 outside `--tier confirm`), seal checks |
| `archive.py` | data.binance.vision monthly/daily archives (checksum-verified, pandas-only parsing), funding REST |
| `fetch.py` | download/parse everything the study needs (respects the guard and a cache size cap) |
| `minute.py` | Binance 1-minute bucket grid: klines per symbol, XAUUSDT aggTrades micro-aggregates |
| `features.py` | feature builders per family (F1-F9) and calendar masks; the no-look-ahead rule lives here |
| `own.py` | the target price: proxy index (`ProxyIndex`) or CFD quotes (`CfdQuotes`); targets, controls, closures |
| `ctick.py` | `ct_tick` loader (bid/ask as-of merge) for the historical cTrader quotes: Fabric `market.ct_tick` for old days, QuestDB for recent ones (`source=auto`) |
| `live.py` | live-only F3 features (H18, H19) from the QuestDB / Fabric `bn_*` collector tables |
| `panel.py` | panel / closure (F7) / funding-settlement (H24) tables for a tier |
| `stats.py` | partial block IC with day clusters, HAC, walk-forward by month, event tests, Simes/BH, Li-Ji |
| `screen.py` | cells, hierarchy, frozen best cells, validation, selection |
| `overlay.py` | F10: filters on the 1m and 5m bots with their execution simulator (binance1m/econ.py) |
| `run.py` | CLI `--tier {explore,proxy,cfd}`; `confirm.py` for Tier B |
| `seal.py` | writes the next sealed confirmation list from a Tier A run (rule in `PREREGISTRATION.md` section 5) |
| `freeze_extract.py`, `FROZEN_MANIFEST.json` | D10: parquet extract of the confirmation window's live inputs (QuestDB would drop them after 48 h) with sha256 checksums; the extract itself lives in the main checkout, only the manifest is committed |
| `f7split.py` | F7 closure robustness split (descriptive) |
| `DEVIATION_fabric.md`, `equivalence_2026-11-21.json` | note and evidence for reading Fabric instead of QuestDB / Kusto in the sealed tests |
| `report.py` | markdown report |

## Run

```bash
cd research
export DB_PATH=/root/axioma-analytics/webapp/data/axioma.db            # SQLite bars, opened read-only
export LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache     # shared aggTrades/Kusto cache (read)
export LEADLAG_ENV_FILE=/root/axioma-analytics/.env                    # Fabric (and legacy Kusto) credentials
nice -n 10 ../venv/bin/python binance_wide/fetch.py --start 2025-12-01 --end 2026-11-19   # ~2.6 GB cache
nice -n 10 ../venv/bin/python binance_wide/run.py --tier proxy --stale1                   # ~6 min, < 4 GB
nice -n 10 ../venv/bin/python binance_wide/run.py --tier cfd --broker icmarketssc         # needs ct_tick
nice -n 10 ../venv/bin/python binance_wide/run.py --tier explore --broker acgmarkets      # + bot overlays
nice -n 10 ../venv/bin/python binance_wide/confirm.py --seal confirm_v1.json              # on/after 2027-01-08
../venv/bin/python -m unittest discover -s binance_wide/tests -t .                        # synthetic tests
```

Every process caps its own address space (`--max-mem-gb`, default 8): this host is production.
`LEADLAG_CACHE` is WRITTEN by leadlag/binance1m loaders (Kusto days, aggTrades parquet). Point it at a
writable copy when the shared cache must stay untouched (this study used
`binance_wide/cache/leadlag_copy`, a copy of the shared kusto/ and binance/ folders).
The archive cache lives in `binance_wide/cache/` (gitignored; `BW_CACHE` overrides).

## Data sources

- Recent data (last 47 h): QuestDB `bn_*`, `ct_depth`. History: Fabric SQL `axioma-research` (`market.bn_*`,
  `market.ct_tick`), through `research/common/fabric.py` with the `source = questdb | fabric | auto` switch (env
  `AXIOMA_RESEARCH_SOURCE`; `auto` sends windows starting more than 44 h ago to Fabric). Fabric chunks older than
  48 h are cached as parquet under `research/output/fabric_cache`.
- Binance history: the data.binance.vision archives (`archive.py`), cached in `binance_wide/cache/`.
- CFD quotes of the sealed confirmation and the Tier A-cfd / explore runs come through `leadlag.kusto.load_cfd`
  (`run.py:66`, `confirm.py:55`, `freeze_extract.py`): local parquet cache, then Fabric
  `archive.kusto_agg_dom_*`, then live Kusto `agg_dom`. **This Kusto reader is being retired**: `agg_dom` has had no
  new rows since the 2026-11-23 cutover, so every window the studies use (up to 2026-11-20 for the CFD) is served by
  the cache or Fabric archive and the live Kusto call is only a fallback. `freeze_extract.py` still pulls Kusto
  quotes (`freeze_extract.py:132`).
- The sealed confirmation (`confirm.py`, seals `confirm_v1.json` and `confirm_v2.json`) is not runnable before
  2027-01-08 (guard in `tiers.py`). Nothing in `binance_wide/` has been re-pointed to `market.ct_depth` yet.

## Timing rules (no look-ahead)

Bar close T; the bots decide ~T + 2.1 s and fill ~T + 2.75 s. Binance inputs are aggregated into
1-minute buckets; a bucket ending at T is usable at the decision time T + 2 s - 250 ms, so every
feature at T uses buckets ending <= T (robustness: `--stale1` drops the last bucket). Stamped rows:
metrics at create_time + 60 s, bookDepth at stamp + 1 s (age <= 120 s), funding at fundingTime, all
<= T + 1.75 s. CFD targets start at T + 2.75 s; proxy (index) targets start at T + 60 s. Tests perturb
every input after the cut-off and assert that no feature changes (`tests/test_binance_wide.py`).

## Data notes

* Index as proxy: the XAUUSDT index is a spot-gold composite. It froze during spot closures until mid-May
  2026 and creeps (~0.07 bp/min) during closures afterwards; proxy closures follow the New York schedule.
  At 1 minute it tracks the acgmarkets CFD with corr 0.94 (2026-11-05..19) and no lead/lag beyond
  corr 0.10 at one minute.
* Monthly archives exist through 2026-10 for every symbol; metrics and bookDepth are daily-only.
  bookDepth misses 2026-01-14 and 2026-10-08. SPY/QQQ/CL start 2026-04, XAUT 2026-03, XAG 2026-01, XPT 2026-01-30.
* Funding is 4-hourly for the metal perps (8-hourly for BTC/SPY/QQQ).
* `ct_tick` (cTrader history, per side) is merged into quotes by an as-of join of the two sides. On
  2026-11-20 (06:00-21:00 UTC, 10 s grid) the merged icmarketssc mid equals the Kusto agg_dom mid exactly on
  100 % of points at zero clock shift: Tier A-cfd and Tier B see the same quote stream.
* `metrics` rows are stamped at the START of their 5-minute window (see registry CHANGES): usable at
  create_time + 5 min + 60 s. research/binance1m (B7) used create_time + 60 s.
