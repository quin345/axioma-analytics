# Changelog

Dated record of changes, decisions and findings, newest first. The current state is in
[SYSTEM_MAP.md](SYSTEM_MAP.md); this file is append-only.

## 2026-12-17

### The Vultr VM is gone
- The owner reported the VM removed and treats it as a loss. No collector, bot, store or job is running. `SYSTEM_MAP.md` §1 to §5 rewritten; the former setup moved to the new `REBUILD_REFERENCE.md`; `MIGRATION_PLAN.md` marked superseded.
- Fabric SQL is now the only copy of the tick history and was not checked since the removal.
- The sealed confirmation planned for 2027-01-08 cannot run as registered: its CFD source ended 2026-11-23 and collection stopped before its window closed.

### Research without a positive outcome archived (branch `chore/archive-negative-research`, not merged)
- Moved to `research/archive/` (verdicts in its README): the lead-lag study, the Binance 5-minute screen, grid and martingale, the take-profit study, the gold macro and both cross-market studies, and the three factory strategies. Merged `research/xmarket-all` (which contains `research/xmarket-leadlag` and `research/xauusd-macro-factors`) and `research/bn5m-screen` to bring their results in.
- Loaders and statistics that active code imports stay in `research/leadlag` and `research/binance5m` (`bars.py`, new `constants.py` with the values `bars.py` took from the pre-registration; a test checks that they agree).
- The admin deploy page now lists only the five `poc_reversion_*` artifacts. Bots already deployed run from their own configs.

### Dual Investment positions moved to the portfolio repo (same branch)
- Removed `/admin/dual-investment/positions` (`admin_app/dual_positions.py`, `dual_positions_pages.py` and their tests). Personal positions belong to the portfolio dashboard: `crypto-quant-platform`, branch `feat/dual-investment-positions`.
- The APR ranking `/admin/dual-investment` stays: it lists the products on offer, not personal positions.

## 2026-12-15

### Tick data analytics model (branch `docs/tick-data-model`, based on `docs/data-model`, uncommitted, not merged)
- New `docs/data-model/tick-analytics/`: `README.md` (scope, index, process), `01-REQUIREMENTS.md` (questions mapped to route, function and panel), `02-CONCEPTUAL.md`, `03-LOGICAL.md`, `04-PHYSICAL.md` (QuestDB, Fabric, SQLite tables, logical-to-physical mapping), `05-DATA-FLOW.md` (flowchart, sequence, services and jobs, rates, stall behaviour), `06-QUALITY-AND-ISSUES.md`. Docs only; no code changed.
- `docs/data-model/README.md` gains a row for the folder; `docs/data-model/PHYSICAL.md` load-path row for historical ticks now says the QuestDB `ct_tick` copy was dropped in P9 (`dataplane/p9.py:59`). The expected stale QuestDB `ct_tick` entry was not found there.
- Findings (recorded, not fixed): `/etc/cron.d/axioma-ctrader-backfill` differs from `deploy/axioma-ctrader-backfill.cron` only in its three-line header comment (the live file still says "into QuestDB ct_tick"; it equals the repo file of commit `dfafce2`, the repo comment was rewritten by `2e7a915`); the schedule and command are identical and the target is set by `tools/ctrader_backfill/sinks.py`. The `valid` flag is constant `True` and read by nothing. `webapp/build_vap.py` (Kusto) and `webapp/export_vap_run.py` have no cron on this host. VAP responses carry `source: "kusto"` under `WEBAPP_RAW_SOURCE=platform`. `dataplane/check_p5.py` has no reference left. `deploy/axioma.service` differs from the live unit (user and paths). Details: `docs/data-model/tick-analytics/06-QUALITY-AND-ISSUES.md`.

## 2026-12-14

### Data model documentation set (branch `docs/data-model`, not merged)
- New `docs/data-model/` with the three modelling levels: `CONCEPTUAL.md` (entities, relationships, diagram), `LOGICAL.md` (identifiers, grain, rules, entity-to-table mapping, relationship diagram) and `PHYSICAL.md` (engines, storage rules, retention, load paths), plus `README.md` (index and traceability).
- `PHYSICAL_CATALOG.md` is generated from the live catalogs (Fabric `sys.*`, QuestDB `tables()` and `table_columns()`, SQLite) by `tools/datamodel/gen_physical.py`: 2,277 lines covering all tables and columns with row counts.
- Findings recorded in `LOGICAL.md`, not fixed: no instrument, account or venue dimension; the account and symbol id types differ across tables (`bigint`, `varchar(32)`, `varchar(256)`); `bars.metrics_*` has `slot_end` as text in its primary key; Fabric declares no foreign keys or check constraints (only the embeddings store does); three tables are heaps without a primary key; `meta.datasets` does not list the newer tables.
- All 23 QuestDB tables carry a 47-hour TTL, the `at_*` trading tables included.

## 2026-12-12

### Public site deployable on Vercel (branch `feat/vercel-deploy`, not merged, not deployed)
- Reason: the VM budget has run out. `vercel.json` builds both Vite apps, serves `landing/dist` from the CDN and rewrites every other path to one Python function, `api/index.py`, which runs `webapp/app.py` unchanged behind its login wall; `terminal/dist`, `webapp/`, `tools/fabric_sink/` and `deploy/ctrader_streams.toml` are bundled into it. `.vercelignore` leaves out the VM-only code.
- `api/index.py` defaults `WEBAPP_RAW_SOURCE=platform`, `DB_PATH=/tmp/axioma.db` and the dist paths, and loads `webapp/symbols_manual.csv` into the fresh record store on each cold start. `api/requirements.txt`: Flask, Werkzeug, azure-identity, azure-kusto-data (VM versions) and mssql-python 1.19.0.
- `webapp/config.py`: `KUSTO_*` are optional when `WEBAPP_RAW_SOURCE=platform` (no `KustoReader` is built, `webapp/app.py`); any other source still requires them. `tools/fabric_sink/config.py`: with no `.env` file the Fabric settings come from the environment (`FABRIC_SERVER`, `FABRIC_DATABASE`, `AZURE_*`), as they already did when `.env` was unreadable.
- Not movable to Vercel: QuestDB, NATS, collectors, writers, autotrade bots, cron jobs, token refresh, admin app. On Vercel the terminal reads Fabric history only and no new data arrives once the VM is off. Deploy steps and environment variables: README "Deploying to Vercel".
- Checked 2026-12-12: `vercel build` (CLI, Python 3.12, pinned in `.python-version`) succeeds; `terminal/dist` and `webapp/` are in the function bundle (about 116 MB unzipped). The entry run without `.env`, QuestDB or Fabric: login wall holds (`/terminal/` 302, `/api/*` 401), sign-in works, `/api/symbols` lists 12 instruments with names from the CSV, `MAINTENANCE_MODE=1` gives the 503 holding page. Without Fabric a cTrader series request answers 500 (the same as on the VM when both stores fail). `webapp/tests/test_backend.py`: 169 tests, the same 4 fail on `main` (date-bound trades-report checks and the pyodbc login test), none new.

## 2026-12-11

### Binance 5-minute screen: powered run, verdicts invalid (branch `research/bn5m-screen`)
- Recheck after XAUTUSDT was re-created (active since 2026-12-02 03:02 UTC): screen ran, exit 0, powered (BTCUSDT 19, ETHUSDT 19, XAUUSDT 20, XAUTUSDT 10 full UTC days). The XAUTUSDT count includes an 8-day gap (11-24 to 12-01).
- Verdicts: `poc_reversion_4h_quote`, `range_reversal_1h`, `reversal_5m` marked "confirmed" with block IC 0.12 to 0.35. Not valid: on a random-walk price path the same statistic gives IC 0.25 and 0.10 for two of them, and pooled rank IC on holdout is about zero (-0.005 to -0.003). See `docs/findings-bn5m-screen.md`.
- Lesson recorded: the block-IC statistic in `pipeline/screen.py` shares the artifact found in the gold study (`research/macro_factors/FINDINGS_v1_INVALID.md`). The screen is not changed here; any future screen needs a null gate before the real run.

## 2026-12-02

### XAUTUSDT Binance collector re-created for the 5-minute screen (branch `research/bn5m-screen`)
- Owner asked to activate what the screen needs. The screen was missing XAUTUSDT (not XAUUSDT, which already runs with 11 full days). `/etc/binance-collector/XAUTUSDT.env` had been removed when the instance was removed on 2026-11-23, so the unit failed on start. Re-created with `binance-collector-ctl create XAUTUSDT` (same env form as XAUUSDT, no secrets). Active since 03:02 UTC; rows arrive in QuestDB `bn_book_ticker`. Host load was about 10.5 on 8 cores; this collector uses about 1% of a core.
- Earliest valid screen: 2026-12-11 00:00 UTC (8 more full UTC days). A reminder is set for 01:00 UTC that day to recheck coverage and run the screen if it has passed.

### Binance 5-minute screen: run, UNDERPOWERED (branch `research/bn5m-screen`)
- `research/run_screen_binance5m.py` on the 2026-11-20 to 12-02 window: exit 3, `UNDERPOWERED.md`; nothing ranked or confirmed. Full UTC days: BTCUSDT 10, ETHUSDT 10, XAUUSDT 11 (all met). XAUTUSDT 2 of 10: `binance-collector@XAUTUSDT` has been stopped since 2026-11-23 13:56 UTC (owner removed it from the admin page), so its days will not accumulate on their own.
- The screen's stated earliest valid date (2026-12-11) assumes XAUTUSDT collection resumes. Options for the owner: re-enable the XAUTUSDT collector, or pre-register a screen without XAUTUSDT (a new screen with a recorded reason). No findings were written.

### Hourly lead-lag across all 43 acgmarkets instruments: none confirmed (branch `research/xmarket-all`)
- H1 bars backfilled for the 30 instruments not yet collected at H1 (the 13 earlier ones were already in Fabric). Pre-registered first (`research/xmarket_all/PREREGISTRATION.md`, d13bf8e): 1,849 pairs (43 targets x 43 predictors, own-hour control included), next-hour target.
- Gate on 100 day-permutation null paths: 10% had a selection (limit 15%). Real run: 4 pairs selected on train at BH q 0.10; 0 confirmed on holdout (threshold 0.0125). Closest: USDSGD own-hour reversal, holdout p 0.014. See `research/xmarket_all/FINDINGS.md`.

### Hourly cross-market lead-lag into XAUUSD: no predictor supported (branch `research/xmarket-leadlag`)
- Pre-registered first (`research/xmarket_leadlag/PREREGISTRATION.md`, 560e8d5). 13 predictors (last-hour returns of 12 other broker symbols and gold itself) x 2 targets (next hour, next 4 hours); 15,779 hourly rows.
- Gate on 100 day-permutation null paths: 13% had a selection (limit 15%); passed. Real run: 0 selected at BH q 0.10 on train; nothing to confirm. Smallest train p 0.08 (USDJPY). See `FINDINGS.md`.

### XAUUSD predictors, v6 real-data run: no predictor supported (branch `research/xauusd-macro-factors`, not merged)
- `vix_chg1 ~ fwd_ret_24h`: beta -0.00039, p 0.49; `ret_24h ~ fwd_ret_24h`: beta -0.00010, p 0.89. Neither significant at p < 0.025; VIX sign flips between halves (`FINDINGS_v6_RESULT.md`).
- Samples were 543 and 402 points, below the 687 assumed in the pre-registration's power note.

### XAUUSD predictors, v6 gate (2 predictors x signed 24-hour return): passed (branch `research/xauusd-macro-factors`, not merged)
- Gate on 200 random-walk paths (`PREREGISTRATION_v6.md`): `vix_chg1 ~ fwd_ret_24h` 4.5%, `ret_24h ~ fwd_ret_24h` 2.0%, both under the 5% limit. The real-data run has not been executed (`FINDINGS_v6_GATE_PASSED.md`).

### XAUUSD predictors, option 1 (v5: Newey-West automatic lags): gate failed (branch `research/xauusd-macro-factors`, not merged)
- Pre-registered v5 (`PREREGISTRATION_v5.md`, committed before running): v4 with 6 Newey-West lags (the automatic rule at T about 687) instead of 2.
- Gate on 200 random-walk paths: `vix_chg1 ~ fwd_absret_24h` still rejected in 5.5% (limit 5%); more lags did not change it. The real run was not executed (`FINDINGS_v5_GATE_FAILED.md`).
- Result: no predictive factor established. The owner must choose between a v6 without the absolute-return target and stopping the study.

### Dual Investment positions: interest precision (branch `fix/dual-positions-interest`, not merged)
- Estimated and realised interest were rounded to 4 decimals, so small positions showed 0.0000. They now use the same adaptive format as amounts (at least 2, at most 8 decimals). Applied to the table columns and the tiles.
- Tests: `admin_app/tests/test_dual_positions.py` (30); full `admin_app/tests` run: 335 passed.

### Dual Investment positions: amount precision (branch `fix/dual-positions-amount`, not merged)
- Amounts on `/admin/dual-investment/positions` were rounded to 2 decimals, so small CALL positions in ETH or BTC showed as 0.06 or 0.00. Amounts now show as many decimals as they need (at least 2, at most 8, trailing zeros dropped), in the table, the by-invest and by-target totals, and the settle amount. USDT totals in the tiles are unchanged.
- Tests: `admin_app/tests/test_dual_positions.py` (30 positions tests, including the formatter and a rendered page with a small amount); full `admin_app/tests` run: 335 passed.

### Dual Investment positions: filters (branch `feat/dual-positions-filter`)
- `/admin/dual-investment/positions` filters, as GET query params, applied to the cached read (no Binance call): status (active / settled), type (CALL / PUT), invest coin and target coin (repeatable), exercised (yes / no; matches settled positions only). Invalid values are ignored.
- The summary tiles and the counts follow the filtered rows; the page shows "Showing N of M". Coin choices come from the full read, so a filter never hides its own options.
- Refresh keeps the filters the user had on the page (sent as a hidden query string, redirect back with the same query).
- Tests: `admin_app/tests/test_dual_positions.py` (28 positions tests, including filter combinations, the summary over filtered rows, and refresh keeping the filters); full `admin_app/tests` run: 333 passed.

## 2026-12-01

### XAUUSD predictors, option 2 (fixed predictors, HAC regression): gate failed (branch `research/xauusd-macro-factors`, not merged)
- Pre-registered v4 (`PREREGISTRATION_v4.md`, committed before running): two fixed predictors (VIX daily change, 24-hour XAUUSD return), two targets (forward 24-hour return and absolute return), standardised OLS with Newey-West 2 lags, gate on 200 random-walk paths.
- Gate: three of four tests within the 5% limit; `vix_chg1 ~ fwd_absret_24h` rejected in 5.5% of random paths (expected about 1.25%). The real run was not executed (`FINDINGS_v4_GATE_FAILED.md`).
- Result: no predictive factor established. Next step needs a new pre-registration (candidate fixes listed in the findings).

### XAUUSD macro and multi-timeframe predictors: three protocols, none passes its null check (branch `research/xauusd-macro-factors`, not merged)
- Pre-registered v1 (`research/macro_factors/PREREGISTRATION.md`, committed before any return was computed), then ran it on Fabric data. It selected 30 of 68 tests, and 15 "confirmed", with block t up to about -11. A null check on random-walk price paths gave the same effect, so v1 is invalid (`FINDINGS_v1_INVALID.md`). Cause: weekly-block IC with a price-level feature and a forward return that share the price at t.
- v2 (`PREREGISTRATION_v2.md`): time-shift null, one decision per 24 hourly rows. Gate on random paths failed (1 of 5 runs selected 2; `FINDINGS_v2_GATE_FAILED.md`). The null generator was also fixed to use one random path for all price series; protocol unchanged.
- v3 (`PREREGISTRATION_v3.md`): family-wise calibration of the threshold. Calibration: 26 of 100 random paths reach the p floor (0.0005); gate: 7 of 20 fresh random paths select a test (limit 3). Failed; the real run was not executed (`FINDINGS_v3_GATE_FAILED.md`).
- Result: no predictive factor is established. The time-shift null, used by v2 and v3, is anti-conservative for these features. Next step needs a new pre-registration and an owner decision (options in the findings file).

### Dual Investment positions: APR x100, exercise outcome and realised interest (branch `feat/dual-positions-exercise`, not merged)
- APR units corrected: the positions endpoint's `apr` is a decimal fraction, shown as apr x 100 (2.2074 = 220.74 % p.a.). Checked on a settled position: 114 USDT at 220.74 % for 1 day gives an estimate of 0.689 USDT; the settled amount was 114.684 USDT (0.684 realised).
- Settled positions now show the outcome from the API: `isExercised`, `settlePrice`, `settleAsset`, `settleAmount`. The page shows Exercised yes/no, settle price, settle amount with asset, and realised USDT (settle amount - subscribed, only when not exercised and settled in the invest coin). Tiles: realised interest and exercised / not exercised counts. Active positions carry no outcome fields and show blanks.
- Read at the time of the change: 12 settled, all not exercised (settled in USDT), realised interest 19.08 USDT; 9 active (879 USDT). Estimated interest now 25.59 USDT over all positions (was 0.26 with the wrong APR units).
- Tests: `admin_app/tests/test_dual_positions.py`; full `admin_app/tests` run: 321 passed.

### Dual Investment: my positions dashboard (merged to `main` as `1b7e4e6`, not deployed)
- New page `/admin/dual-investment/positions` (linked from the admin dashboard, the APR ranking page and the positions page itself): summary tiles (invested total, active, settled, estimated interest, amount-weighted APR), totals by status / invest coin / target coin, and a table of every position (status, type, amount, target coin, strike, APR, days, settle, subscription and purchase-end times, id).
- Data: signed read of `GET /sapi/v1/dci/product/positions` (all pages), module `admin_app/dual_positions.py`; credentials from `BINANCE_API_KEY` / `BINANCE_API_SECRET` as for the APR ranking. Read on the first view, then only on Refresh (POST, CSRF-checked); a failed refresh keeps the previous read and shows the error.
- Units and limits: `apr` is assumed to be an annual percentage (not verified against a payout). Interest is an estimate (amount x APR x days / 365). The positions list does not carry the settlement outcome or the actual payout, so the page does not show realized returns.
- Read at the time of the change: 21 positions, 12 settled (1,955 USDT), 9 purchased not yet settled (879 USDT).
- Tests: `admin_app/tests/test_dual_positions.py` (no network); full `admin_app/tests` run: 320 passed.

### Dual Investment: option to keep one listing per strike (branch `feat/dual-investment-dedupe-strike`, not merged)
- New query param `dedupe=1` (checkbox "Only one listing per strike (keep highest APR)", default off; any other value means off). Duplicate key = (optionType, investCoin, exercisedCoin, strikePrice), the strike compared numerically ("1705" = "1705.00"); the highest APR is kept, ties by earlier settle date, then lower id. The expiry is not part of the key, so the same strike on a different expiry is collapsed too (intended). APR is compared as shown (2 decimals) and the settle date to the minute, since the cached rows carry those.
- Applied to the cached result at display time, after the purchasable filter and before ranking and the other filters: no request changes and no refresh needed. Ranks are re-numbered over the deduped list; the count line reads "N of M listings match; dedupe hid K; showing top ..." (`duplicates_removed` = K, M = cached listings before dedupe). `dedupe=1` is kept by Apply, the top 10 / top 100 links, the Refresh form and the redirect after refresh.
- Tests: `admin_app/tests/test_dual_investment.py` (46, no network); full `admin_app/tests` run before commit.

### Dual Investment: rank all listings again, show top 10 / top 100 (branch `feat/dual-investment-rank-all`, not merged)
- Pagination is back: each product-list query reads `pageSize=100`, `pageIndex` 1, 2, ... until a page has fewer than 100 listings, is empty, or the collected count reaches `total` (so exactly 100 listings cost one request). The single-batch rule and `truncated_pairs` (and its page note) are removed: every purchasable listing is ranked. The time budget is also checked before each page; when it runs out the pair is left unfinished and the result is partial (pairs done / total). Unchanged: 60 s budget, 4 workers, 429/418 stop, signing, failure counting, multi-select filters, scoped refresh.
- Page: top 10 by default; `show=top100` shows the top 100 (any other `show` value means top 10; no "all"). A link switches between the two and keeps the filters; Apply and the Refresh redirect keep `show=top100`. Ranks stay those of the full ranking. Line: "N of M listings match; showing top K of N matching".
- Request count of an unfiltered refresh: 1 (exchangeInfo) + pairs x 4 + one extra request per additional page. The last single-batch sweep (862 pairs, 3,449 requests) had 14 requests with `total` above 100, so at least 14 extra pages, about 3,463 requests or slightly more.
- Tests: `admin_app/tests/test_dual_investment.py` (36, no network); full `admin_app/tests` run before commit.

### Dual Investment: multi-select Type, Invest coin and Target coin filters (branch `feat/dual-investment-multifilter`, not merged)
- `GET /admin/dual-investment` takes repeated params `optionType` (CALL|PUT), `invest` (investCoin) and `target` (exercisedCoin), plus `minapr` and `tenor` as before; plain `<select multiple size=8>` lists, none selected = any. A listing matches when its type, investCoin and exercisedCoin are each in their selection. Coins are upper-cased, empty / unknown values ignored (coins not in the cached result or coin universe are dropped once a result exists). The old single `coin` param is dropped (no alias); the `show` param was already gone.
- Refresh posts the selections as repeated hidden fields and queries only requests that can match: (optionType, exercisedCoin, investCoin) is sent only if the type is selected, exercisedCoin is in `target` and investCoin in `invest` (empty = allow all); pairs with no such request are skipped and not counted in `pairs_total`. No selection = everything, as before. The result also carries `universe_coins`, which fills the coin lists. The fetched-for note lists the selected types and coins. Signing, 60 s budget, 4 workers, 429/418 stop, failure counting, one batch of 100 per request and the 100-row cap are unchanged.
- Tests: `admin_app/tests/test_dual_investment.py` (34, no network); full `admin_app/tests` run before commit.

### Dual Investment: one batch per request, 100-row cap, per-filter refresh (branch `feat/dual-investment-cap100`, not merged)
- Each product-list request asks one batch only (`pageSize=100`, `pageIndex=1`); the pagination loop is gone. The API returns listings in its own order, not by APR, so a request whose `total` exceeds the 100 returned may hide higher-APR listings: counted as `truncated_pairs` and shown as a note on the page (not fixed by paginating).
- The page shows at most the top 100 purchasable listings by APR among those matching the filters ("showing top N of M matching"); ranks stay those of the full ranking. The top 10 / all toggle (`show`) is removed.
- Refresh posts the page's filter values (optionType, coin, tenor, minapr). Only optionType and coin shape the requests (CALL or PUT only; only pairs having that coin as base or quote); tenor and minapr stay post-filters. The result is stored with the filters it was fetched for and the page shows "fetched for: type=..., coin=...". An unfiltered refresh makes 1 (exchangeInfo) + pairs x 4 requests (was up to several pages each). Budget 60 s, 4 workers, 429/418 stop, signing and failure counting unchanged.
- Tests: `admin_app/tests/test_dual_investment.py` (32, no network); full `admin_app/tests` run before commit.

### Dual Investment page: filters and top 10 / all (branch `feat/dual-investment-apr`, not merged)
- `GET /admin/dual-investment` filters the cached result server-side; query params `optionType` (CALL|PUT), `coin` (investCoin or exercisedCoin), `minapr` (percent, >= 0), `tenor` (duration days), `show` (`top10` default | `all`). Invalid or unknown values fall back to the default, never an error. Plain GET form with Apply and Clear; "N of M listings match" above the table; Show all / Show top 10 link keeps the filters. Rank # stays the position in the full ranking (not re-numbered after filtering), stated on the page. Refresh is still the only POST (CSRF).
- The APR unit is confirmed by the owner as a decimal fraction shown as percent (live sweep: 862 pairs, 0 failures, 8348 purchasable listings).
- Tests: `admin_app/tests/test_dual_investment.py` (24, no network); full `admin_app/tests` run before commit.

### Binance Dual Investment APR ranking (branch `feat/dual-investment-apr`, not merged, not deployed)
- New `admin_app/dual_investment.py` (+ CLI `python -m admin_app.dual_investment [--quotes] [--budget] [--top] [--json]`) and admin page `/admin/dual-investment` (`admin_app/dual_investment_pages.py`, linked from the dashboard). The page shows the last in-process cached result; the Refresh button (POST `/admin/dual-investment/refresh`, login + CSRF, then redirect) runs one refresh synchronously. Read-only toward Binance: only the public `GET /sapi/v1/dci/product/list`; no subscribe, no orders, no signed endpoints.
- Pair universe: spot `exchangeInfo` symbols with status TRADING and quote asset in a configurable set (default USDT, USDC, FDUSD, BTC, ETH, BNB). Per pair 4 queries (CALL and PUT, each with both coin orientations, since the spec reads exercisedCoin / investCoin per product type), pageSize 100 until `total` or an empty page; 4 worker threads.
- Ranking: dedupe by listing id, keep `canPurchase == true` (the rest is counted as excluded), sort by apr descending, ties by settleDate ascending; apr assumed a decimal fraction, shown as percent with 2 decimals.
- Time budget 60 s per refresh (inside the gunicorn 90 s worker timeout); when it runs out, or on HTTP 429/418, the result is marked partial (pairs done / total). A failing request (non-200, negative `code`) is counted, not fatal.
- Signed requests: `/sapi/v1/dci/product/list` answers -2014 keyless (and -1002 with the key header only), so every request carries `timestamp` + HMAC-SHA256 `signature` and the `X-MBX-APIKEY` header. `BINANCE_API_KEY` / `BINANCE_API_SECRET` are read from the environment, else from the main checkout `.env` (read-only, only those two names); missing credentials fail with an error and never fall back to an unsigned call. Values are never logged or printed. APR unit still to be checked against the live sweep (a positions row shows "2.0941" for a 2-day PUT).
- Tests: `admin_app/tests/test_dual_investment.py` (19, no network, no real secrets); full `admin_app/tests` 278 passed.

## 2026-11-28

### Binance liquidations, trading session and optional 20-level book (branch `feat/bn-extra-streams`, not deployed)
- bn-collector: subscribes `<sym>@forceOrder` on `/market` for every instance -> `binance.forceorder` on `md.binance.forceorder.<SYMBOL>` (ts_exch = o.T, ts_event = E, key `SYMBOL:T:E`). New switch `BN_TRADING_SESSION` (default 0): subscribes `tradingSession` on `/market` -> `binance.trading_session` on `md.binance.trading_session.<MARKET>` (market = Binance `e` verbatim, key `MARKET:E`), meant for one instance (XAUUSDT). New `BOOK_LEVELS_STORED` (default 5 = previous output, 5..20): above 5 publishes `binance.book_l20` (top N per side, on change) on `md.binance.book_l20.<SYMBOL>`. `BOOK_LEVELS` (1..5, the `bn_book_l5` depth) is unchanged.
- Routing verified on the live endpoints (the Binance docs page could not be read from the host: JavaScript challenge): both streams on `/market`, none on `/public`; `tradingSession` carries a seventh market, `TW_EquityUpdate`, besides the six documented in the brief; `forceOrder` carries extra fields `ps`, `st` (ignored).
- bn-qdb-writer: tables `bn_force_order` (DEDUP ts, symbol, side), `bn_trading_session` (DEDUP ts, market; stored on change only, last stored session per market, seeded from the table at start), `bn_book_l20` (DEDUP ts, symbol, final_update_id); HOUR partitions, TTL 47 h. Python row builders and DDL in `dataplane/rows/questdb.py` (`BN_EXTRA_DDL`), also listed by `qdb_writer.ddl_statements`; `rows/ilp.py` TS_COLUMNS gains `start_ts`, `end_ts`.
- dataplane: types, JSON schemas, goldens, adapters (`binance_extra_from_ws`, `binance_book_l20`; `binance_from_ws` unchanged), `p9.BN_TABLES` (+3), fabric-shipper `NOT_SHIPPED_YET` (acks and skips the three types until their Fabric tables exist; without it the shipper would fail the batch). The Python rollback collector does not produce the new types.
- Evidence: existing goldens and parity fixtures unchanged; new parity fixtures `extra_parity_*`; `tools/equivalence.py` EQUIVALENT (Rust vs Python collector, default settings); `tests/extra.rs::default_levels_stored_output_is_unchanged`.

## 2026-11-26

### Gate follow-up: P4 catch-up passes, qdb-check on the signal account, XAUUSD feed silent (status only)
- **P4 forced-stop catch-up** (`check_p4 --since 2026-11-25T12:00Z`): PASS. Every minute of the bn_* tables matches between QuestDB and Fabric for 2026-11-25 12:00 UTC to 2026-11-26 20:39 UTC (the window starts after the accepted 2026-11-23 15:00-16:00 mismatch). MD_BINANCE shipping is within 300 s of the window end.
- **qdb-check** (`--hours 40 --symbol-ids 41` on `config.xauusd-bot.toml`): now reads the signal account. Header: `account 48449283 ([signal] account)`. Fix merged 2026-11-25 (`64f16de`); verified on the live config.
- **P5**: still vacuous for account 48449283 (no agg_dom rows), as recorded on 2026-11-24.
- **XAUUSD feed silent**: the depth and spot streams for 48449283/41 stopped at 2026-11-26 19:29:58 UTC. The collector process stayed connected and subscribed, while the other streams on the same account kept flowing. Restarted `ctrader-collector@icmarketssc-48449283-XAUUSD` at 20:43 UTC; after the restart it logged `XAUUSD: no spot timestamp yet, skipping depth event`, so the broker is not sending gold prices. The acgmarkets streams (49208255) have also had no rows since 17:59:59 UTC. Cause not established (broker halt or schedule not verifiable from the repo). The bot's `qdb_stale` gate is the protection while the feed is silent; recheck the feed later and confirm against the broker's XAUUSD trading hours.
- Owner decisions in force, unchanged: no bot source switch, no es-forwarder retirement, no Eventhouse change without owner approval.

## 2026-11-25

### Grid + martingale with a $500 kill switch: research-only backtest and cards (branch `research/grid-killswitch`, not merged)
- Engine: `grid.Params.kill_loss_usd` (default None = off) and `kill_mode` ("tick": exact crossing inside a bar, the open after a gap; "bar_close": checked and filled at each 1m close). At equity <= equity0 - 500 USD (marked to market) it closes both baskets at that price (closing fills pay the normal cost), cancels every order and the account holds cash for the rest of the run. With the switch off the engine is the gm-v1 engine bit for bit: pinned synthetic outputs, and 34 gm-v1 runs per symbol (all in-sample cells, chosen in-sample and held-out runs) re-run identical to the gm-v1 cards (max abs diff 0.0).
- Pre-registration addendum A (PREREGISTRATION.md) written 02:28 UTC before any kill-switch run: same data, costs, split (in-sample 2025-12-11 .. 2026-07-31, embargo 08-01, held-out 08-02 .. 11-19), same grid; spacing / factor re-picked on in-sample only (eligible = switch not fired; else the cell that fired latest, flagged); claim rule uses mean (not median) rolling and bootstrap returns. A.6 (chosen cells) appended 03:01 UTC after the in-sample runs and before the held-out runs; the held-out phase refuses to run without it.
- Chosen (in-sample): XAUUSD 400 bp / x1.3 (only cell not stopped), BTCUSD 50 bp / x1.6 and ETHUSD 400 bp / x1.3 (all 15 cells stopped in-sample; fired latest; flagged).
- Result: no claimable edge on any symbol. Held-out: XAUUSD -0.6 % (max DD 0.9 %, switch never fired, 1 % of bootstrap 90-day paths hit it); BTCUSD -5.5 % (DD 7.1 %, fired 2026-08-19 15:06, realised loss 549.78 USD; 21 / 21 rolling 90-day starts and 99 % of bootstrap paths hit it); ETHUSD -5.0 % (DD 5.1 %, fired 2026-09-11 13:59, realised 502.93 USD; 21 / 21 and 44 %). No ruin anywhere.
- Overshoot: worst realised loss over every simulated account XAUUSD 502.98, BTCUSD 934.44, ETHUSD 504.10 USD. No switch fired on a price gap on Binance perp 1m bars; the at-fire excess was at most 30 USD (BTCUSD, the fee of the fill that crossed the threshold); the rest is the cost of closing the gross position (BTCUSD in-sample closed 535,144 USD of notional, 252.59 USD of cost). Checked once a minute instead (sensitivity), the in-sample BTCUSD stop realised 2,028.78 USD.
- Cards `research/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-killswitch500/` (card.md + results.json only, headed "RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog."), with the gm-v1 results alongside. Checked: `deploy_catalog.list_templates()` still lists the 8 existing artifacts; `catalog.regenerate` on a copy touches no grid folder. Tests: `research/grid_martingale/tests` 35 passed; `admin_app/tests/test_deploy.py` + `research/strategy_factory/tests` 78 passed. No bot, config, unit, cron job, service or account touched.

### Grid + martingale, no stop loss: research-only backtest and cards (branch `research/grid-martingale`, not merged)
- New `research/grid_martingale/` (engine `grid.py`, loaders `data.py`, `run.py`, `card.py`, 21 tests) and three cards `research/strategy_catalog/{XAUUSD,BTCUSD,ETHUSD}-grid-martingale/` holding card.md + results.json only. No strategy.toml and no card.json, so the admin deploy loader and the factory's regenerate / index skip them (checked: `deploy_catalog.list_templates()` still lists the 8 existing artifacts; `catalog.regenerate` on a copy writes nothing into the grid folders). Every card is headed "RESEARCH ONLY - demo-only at most - NOT deployable to live". No bot, config, unit, cron job or service touched.
- Pre-registration gm-v1 (`research/grid_martingale/PREREGISTRATION.md`, sha256 `b7545a13024b`), fixed before the run: in-sample 2025-12-11 .. 2026-07-31, embargo 08-01, held-out 08-02 .. 11-19, forward sealed; spacing {25..400 bp} x factor {1.3, 1.6, 2.0} chosen on in-sample by return / max drawdown among non-ruined cells; ruin = equity <= 0.5 % of gross notional; Binance taker costs (4.5 bp/side + half spread + delay) and funding prints; CFD costs and a 5 bp fee as sensitivities.
- Data choice: all three on Binance perp 1m klines. ETHUSD has no cTrader price series (Fabric `market.ct_tick` is XAUUSD only; no ETHUSD stream in `market.ct_depth` or QuestDB `ct_depth`); BTCUSD cTrader depth covers only 2026-11-07 .. 11-23.
- Result: no claimable edge on any symbol. Headline (no stop, no cap), held-out: BTCUSD (100 bp, x2) ruined 2026-08-21 after 19 days, ETHUSD (100 bp, x1.6) ruined 2026-11-08 after 99 days, XAUUSD (100 bp, x1.6) +6.4 % with max DD 3.8 % but 20 % of bootstrap 90-day paths ruined. In-sample, 9 / 9 / 10 of 15 cells (XAU / BTC / ETH) were ruined on the single path. Ceiling variant (<= 5x equity per basket, still no stop): XAUUSD -0.6 %, BTCUSD +0.5 %, ETHUSD ruined 2026-08-21.

## 2026-11-24

### qdb-check reads the signal account (branch `fix/qdbcheck-signal-account`)
- `autotrade qdb-check` (and its `--verify` / `--against-kql` paths) now keys QuestDB and KQL by the `[signal]` venue = "ctrader" account instead of the execution (.env) account; with no cTrader `[signal]` it falls back to the execution account. The header names the account, where it came from and the symbol ids. Several distinct signal accounts: the check refuses (one account per run). Binance signal venues are not covered by qdb-check (`data-check` does those).
- Not changed: without `--symbol-ids` the CLI takes ids from the journal `bars` (execution symbol ids), which differ from the signal symbol ids when the signal account is not the execution account.

### Docs brought to the current state (branch `chore/docs-system-map`, not merged)
- Rewritten to the state of 2026-11-24: `docs/SYSTEM_MAP.md` (services, seven running autotrade units, data stores, Kusto readers, open decisions), `README.md`, `docs/OPERATIONS.md`, `docs/EXECUTION_PLAYBOOK.md`, `docs/DATA_PLATFORM.md`, `dataplane/README.md`, the Rust READMEs (`rust/bn-collector`, `rust/bn-qdb-writer`, `rust/ct-collector`), `ctrader_autotrade/README.md`, `ctrader_autotrade/DESIGN.md`, `ctrader_collector/README.md`, `deploy/admin-app/INSTALL.md`, `research/README.md`, `research/strategy_factory/README.md`, `research/binance_wide/README.md`, `docs/MIGRATION_PLAN.md`, `docs/STRATEGY_ARTIFACTS.md`, `docs/volume-at-price.md`, `docs/flat-export.md`.
- Corrections found while checking against the code and the live host (read-only): the MD_BINANCE stream limit is 200 GiB live but 150 GB in `dataplane/streams.py`; QuestDB retention is 47 h TTL, not 23 h; the Binance collector runs at the 200 GiB cap; the Rust collectors and writers are in production; the Kusto path has no new rows.
- Open code issues found, not fixed in this change: `dataplane/p9.py` `writer_of` maps `ct_depth`/`ct_spot` to the Python writer unit; `webapp/status.py` does not check `ct_writer`; `autotrade/qdbcheck.py` reads the execution account; `dataplane/streams.py` still provisions the idle `MD_CTRADER/qdb_writer`; `deploy/ctrader-collector@.service` still describes Event Hub; the `axioma-trades-report` cron has no job lines.

### Gate review after ~48 h of open market: not passed (status only)
- **P5** (`check_p5 --hours 40`): PASS, but it proves almost nothing. Only 65 minutes were compared, and only account 48664595 (demo, collectors removed 2026-11-23 11:51). Every 48449283 stream and the 49208255 streams are "no reference": Kusto `agg_dom` has no rows for them. So the live account is not verified by P5.
- **P4** (`check_p4 --hours 72`): FAIL. The 72 h window is longer than QuestDB's 48 h retention, so the older hours show `questdb=0` by design. Within the horizon (`--hours 40`) two hours differ, 2026-11-23 15:00 and 16:00 UTC: QuestDB has fewer rows than Fabric for `bn_book_ticker` (13.88 M vs 14.98 M at 15:00), `bn_agg_trade`, `bn_book_l5` and `bn_mark_price`. The `dp_gap` log (Binance gaps 14:51-14:59 only) does not explain 15:00-16:00. Hour 16:00 spans the Rust Binance writer cutover (16:05). **Cause not found.** The forced-stop catch-up test (`--since`) was not run.
- **P6** (`autotrade qdb-check --hours 40`): not verified. Run with `config.xauusd-bot.toml`, it reads the execution account 48664595, which has no `ct_depth` rows since 2026-11-22 21:00. The bot takes its signal from 48449283 / symbol 41 (`[signal]`), so the check looked at the wrong stream. Parity for the 1-minute bot is still open.
- Not done, by design: no `source` switch on any bot, no change to the es-forwarder, no Eventhouse or Eventstream change (owner approval needed for the deletion).
- **Owner decisions 2026-11-24:** (a) the Binance mismatch on 2026-11-23 15:00-16:00 UTC is accepted as data loss in QuestDB; it is not to be investigated. (b) The es-forwarder stays in place until no Kusto reader remains. (c) Once P6 passes, QuestDB is the default warm-up source for the bots.
- Next: rerun the gates in 2-3 days (P4 cause, the forced-stop test, `qdb-check` against the signal account). The check should read the signal account, not the execution account.

### Optional take-profit for the autotrade bot, off by default (branch `feat/autotrade-take-profit`, not merged)
- New `[strategy] take_profit_k` (float). Absent or 0 = off, the bot exactly as before: no `relativeTakeProfit` on any order, the broker call unchanged, server-side closes still journalled `stop`, `runs.config_json` without the key. Set: a finite number 0.5..10, else `config.load` refuses (`strategy.take_profit_k must be a number ...` / `... must be 0 (off) or between 0.5 and 10 ...`).
- Entry orders then carry `relativeTakeProfit = max(round(k x relativeStopLoss), broker minimum)`, rounded up to whole ticks and capped below the price like the stop (`execution.take_profit_rel`); the broker minimum is `ProtoOASymbol.tpDistance`, now read into `SymbolSpec.tp_distance` (default 0) and printed by `autotrade probe`, read with the same POINTS / PERCENTAGE rule as `slDistance` (the PERCENTAGE reading is the same unconfirmed one as for the stop). Exit and orphan-close orders never carry one. The entry transition detail adds `stop_rel=... tp_rel=...` only when set.
- Journalling: the existing broker-side close path (`OrderManager._on_exit_report` while OPEN, and the sweep's `position_vanished`) records `broker_close` instead of `stop` while a take-profit is configured. The execution event has no close reason the bot can read reliably (stop and take-profit both close through a `STOP_LOSS_TAKE_PROFIT` order), so take-profit is not told apart from stop; the transition row keeps `order_type`, fill price, entry price and gross so the first real fills can show whether a reliable rule exists. No new table or column.
- Time exit / flip after a broker close: the symbol is IDLE, the exit timer is cancelled, a later EXIT intent is ignored (not OPEN) and a FLIP becomes a plain entry; tests cover hedged and netted. Unchanged: kill switch, PAUSE / KILL files, lock, spread guard, broker minimum stop distance. Dry run (`SimBroker`) simulates the take-profit on quotes like the stop.
- Not on the admin deploy form / `autotrade-ctl` key list (hand-edited configs only). No running config changed. Tests (`ctrader_autotrade/tests`): main baseline 609 passed / 2 failed / 1 skipped; branch 650 passed / 2 failed / 1 skipped (+41 in `tests/test_take_profit.py`); the 2 failures are the pre-existing `test_qdb_binance::test_shipped_config_5m_bn` and `::test_data_check_run_and_verify`. `admin_app/tests`: 259 passed.

### cTrader streams keyed by (broker, account, symbol_id); any account with a token file can be collected (branch `feat/ctrader-broker-account-keys`, not merged)
- Owner requirement: every account with a token file in `/etc/axioma/tokens/accounts/` may be collected, and a symbol id to name mapping is per (broker, account), never per account or per broker alone. Branch built on `fix/ctrader-stream-names` (`e29f60f`) with `main` merged in (it needs `admin_app/collector_guard.py`).
- Account restrictions: none found in code (`admin_app`, `webapp`, `ctrader_collector`, `dataplane`, `ctrader_autotrade`, `rust/`); the ids left there are comments, docs, the symbol catalogue (`webapp/symbols_manual.csv`), the Binance-to-CFD display map (`webapp/binance_source.py`) and research/tool defaults. collector-ctl `create` keeps the token-file ownership proof (`account_id` matches, `is_live` matches the host) and has no other account check; tests show an account with a token file and no collector (48249112-like) is accepted.
- Stream identity is now the triple everywhere: `deploy/ctrader_streams.toml` entries carry `broker` (evidence per entry: `/etc/ctrader-collector/<instance>.env` `broker=`, unit names `<broker>-<account>-<SYMBOL>`, the `ct_depth` broker column; all nine entries had evidence, none left unnamed); collector-ctl overlay entries are written with `broker` and create/stop/start/remove key them by (broker, account, symbol_id) (broker from the collector env, else the instance name); `deploy_catalog.load_streams` / `retired_streams` return triples; the deploy page reads `SELECT DISTINCT broker, account, symbol_id FROM ct_depth`, offers `ct:<broker>:<account>:<symbol_id>` (the old `ct:<account>:<symbol_id>` value is refused), names a stream only from its own entry, refuses a pair collected under two brokers (the bot's `[signal]` has no broker and reads by account + symbol id) and resolves "same" per (broker, account); `collector_guard` looks up the name with the collector's own broker and still fails closed when it is unknown; `webapp/status.py` names streams per triple only (it used to copy a label to every collector broker) and retires per triple.
- Legacy entries (no `broker`): never name a stream (the guard then fails closed, the deploy page shows the stream unnamed); their `retired` mark still holds for that account + symbol id under every broker; collector-ctl refuses every write while the overlay has one ("add broker to each entry by hand"), so nothing is rewritten with a guessed broker.
- Host action (root; nothing under `/etc` was changed by this work). The overlay has 8 legacy entries; evidence gives every broker (48449283, 21643149, 48664595: icmarketssc; 49208255: acgmarkets). Retired marks unchanged (48664595/41, 48664595/10026, 48449283/114). Do it together with installing the new helper, with no collector action in between (the old helper drops `broker` when it rewrites the file; the new one refuses the legacy file):
  1. `cp -a /etc/axioma/ctrader_streams.local.toml /etc/axioma/ctrader_streams.local.toml.bak-broker`
  2. write the content below to a temp file and `install -o root -g axioma -m 0640 <file> /etc/axioma/ctrader_streams.local.toml`
  3. after the merge: `install -o root -g root -m 0755 /root/axioma-analytics/ctrader_collector/ops/collector_ctl.py /usr/local/sbin/collector-ctl`
  4. `systemctl restart axioma-admin axioma` (deploy page, guard, status read the new keys)
  Rollback: restore the `.bak-broker` file and the previous helper (old readers ignore the `broker` key, so the migrated file also works with the old code).

```toml
# cTrader streams added by collector-ctl (overlay on deploy/ctrader_streams.toml; no secrets).

[[stream]]
broker = "icmarketssc"
account = "48449283"
symbol_id = 1
name = "EURUSD"

[[stream]]
broker = "icmarketssc"
account = "21643149"
symbol_id = 2
name = "GBPUSD"

[[stream]]
broker = "icmarketssc"
account = "48664595"
symbol_id = 10026
name = "BTCUSD"
retired = "2026-11-23"

[[stream]]
broker = "icmarketssc"
account = "48664595"
symbol_id = 41
name = "XAUUSD"
retired = "2026-11-23"

[[stream]]
broker = "icmarketssc"
account = "48449283"
symbol_id = 114
name = "BTCUSD"
retired = "2026-11-23"

[[stream]]
broker = "acgmarkets"
account = "49208255"
symbol_id = 146
name = "USOIL.pro"

[[stream]]
broker = "acgmarkets"
account = "49208255"
symbol_id = 145
name = "US500.pro"

[[stream]]
broker = "acgmarkets"
account = "49208255"
symbol_id = 141
name = "NAS100.pro"
```
- Also found: the overlay retires 48449283/114 BTCUSD (2026-11-23, no unit left, last `ct_depth` row 2026-11-23 13:56) but the repo file does not; left as is (retired status not changed). Seven admin deploy tests failed before because they read this live overlay; they now read the repo file alone (`local=None`), which is what they meant to test.
- Tests (after `main` was merged in): admin_app 7 failed / 239 passed before (2 tests + 5 subtests, all from the live overlay) -> 248 passed, 0 failed (7 new tests); ctrader_collector 106 passed, 1 skipped -> 113 passed, 1 skipped (7 new); ctrader_autotrade 2 failed / 609 passed before and after (`test_qdb_binance` shipped-config and data-check, unrelated); webapp 4 failed / 164 passed before and after (trades-report cron and SQL-mirror ODBC tests that depend on the host, unrelated; 3 stream tests rewritten for the triple).

### MD_BINANCE shipping to Fabric restored (live 2026-11-24 01:11 UTC)
- Owner decision (reversing the 2026-11-23 14:13 stop): all QuestDB market data goes to Fabric. Merged `feat/ship-binance-fabric` (commit `b6fe0ab`) into `main`; `SHIP_STREAMS` now `MD_BINANCE,OPS,MD_CTRADER` (`/etc/dataplane/fabric-shipper.env`, old file `.bak-binance`).
- Durable `MD_BINANCE/fabric_shipper` created with `dataplane.tools.ship_durable --start-seq 227657337 --apply` after re-reading `meta.ship_offset` (last Fabric seq 227657336, 14:04:07 UTC). Shipper restarted 01:11; first minute: 300 000 messages in three batches, no errors; backlog 110 M messages.
- Expect about 15 h of catch-up at 5 k/s against 2.9 k/s live. Memory: the shipper uses about 0.6 GB more while behind (bench). This does not reduce QuestDB's memory, which is the largest user.
- Rollback: restore the old env (`SHIP_STREAMS=OPS,MD_CTRADER`) and restart. The durable is kept; it only accrues pending. Nothing is deleted; replays are idempotent through the Fabric primary key.

### MD_BINANCE stream cap raised to 200 GiB (NATS file store 240 GB)
- The `MD_BINANCE` stream had reached its 150 GiB cap (161.1 GB) and was discarding the oldest messages (about 56 h retained, not the 72 h in the docs). Raised `max_bytes` to 200 GiB via a JetStream update (messages and consumers kept; `bn_writer` 0 pending). That needed `max_file_store` 200 GB → 240 GB (reservation 213 GiB) in `deploy/nats/nats-server.conf` (also `/etc/nats/`), so the NATS container was restarted once (collectors and writers reconnected; `write_errors` 0).

### cTrader moved to the Rust writer and collector (deployed)
- **Writer:** `dataplane-ct-writer` (Rust, `bn-qdb-writer` with `WRITE_CTRADER=1`, durable `MD_CTRADER/ct_writer`, deliver new, no lag cap) started 00:14:41 UTC and writes `ct_depth`/`ct_spot`. `/etc/dataplane/qdb-writer.env`: `WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER` (old file kept as `.bak-ctcutover`), `dataplane-qdb-writer` restarted 00:14:58 and now consumes OPS only. Its `MD_CTRADER/qdb_writer` durable is idle, not deleted. `/usr/local/bin/bn-qdb-writer` replaced; the running Binance writer keeps its old binary until its next restart.
- **Collector:** `/usr/local/bin/ct-collector` installed. Canary `ctrader-collector@icmarketssc-48449283-EURUSD` (own drop-in `rust.conf`) restarted 00:15:15 UTC; then the template drop-in `/etc/systemd/system/ctrader-collector@.service.d/rust.conf` and restarts of `icmarketssc-48449283-XAUUSD`, `icmarketssc-21643149-GBPUSD`, `acgmarkets-49208255-{NAS100,US500,USOIL}.pro` at 00:17 UTC. All six run `impl: rust`, depth/spot acked, `depth_dropped` 0, no rejects. Every instance had `SINK=bus`.
- Interruption: each restarted collector lost its feed for about a minute, and each restart starts new run ids and eventSeq bases (as any restart does). The owner accepted data loss for minutes during the cutover.
- Found while checking: no `ctrader-collector@icmarketssc-48449283-BTCUSD` unit exists on the host (the system map listed it as running); it was not restarted by this cutover. Status recorded in `docs/SYSTEM_MAP.md`.
- Rollback (either side): exclude MD_CTRADER back on the Python writer and restart it, then `systemctl disable --now dataplane-ct-writer`; for collectors remove `rust.conf` (instance or template), daemon-reload, restart.

### Ship MD_BINANCE to Fabric again (branch `feat/ship-binance-fabric`, merged, deploy pending)
- Owner request: all market data that lands in QuestDB also in Fabric (analytics and backup). MD_BINANCE shipping was switched off 2026-11-23 14:13 UTC and its `fabric_shipper` durable deleted 16:43; the live env is `SHIP_STREAMS=OPS,MD_CTRADER`.
- State measured (read-only): `meta.ship_offset` MD_BINANCE `last_seq` 227 657 336 (recv 14:04:07, written 14:12:42); the stream was at 334.5 M at 00:46 UTC 11-24, so about 107 M messages (about 10.5 h) are unshipped and still on the bus (retained from 2026-11-21 16:14, 162 GB of the 200 GiB cap). Hourly counts of QuestDB and Fabric are equal for every `bn_*`, `ct_depth` and `ct_spot` hour 2026-11-22 03:00 -> 11-23 14:00 (0 mismatches).
- Code: `SHIP_STREAMS` default is now MD_BINANCE,OPS,MD_CTRADER; new `dataplane/tools/ship_durable.py` creates a durable at a start sequence or time (dry run by default, never touches an existing one); `streams.ensure_consumer` no longer treats `deliver_policy` as drift (the server refuses to change it, so a re-run of `provision` would have failed on a durable made at a chosen start); `dataplane/tools/ship_bench.py` replays synthetic MD_BINANCE messages through the real consumer and sink on a throwaway NATS. Deploy files: `deploy/dataplane-fabric-shipper.env.example`, `deploy/dataplane-fabric-shipper.service.d/priority.conf` (the live `Nice=19` drop-in, not in the repo before), unit header.
- Throughput (throwaway NATS, 600 k synthetic messages in the production mix, Fabric copy emulated at 3 s per 100 k rows): the shipper's own path (decode, validate, Arrow, ack) drains 5.0 k msgs/s with the copy emulated (5.7 k/s without) at 82-96 % of one core, batches at the 100 000 cap, at most 83 k un-acked (durable window 500 k). Live MD_BINANCE is 173 k msgs/min (2.9 k/s, measured 01:00 UTC), so the margin is 1.7x, not the 2.3x of the 2.2 k/s in the brief. The old production log shows 200 k msgs/min as the ceiling it reached while behind (one 100 k batch per about 30 s) and a lag of 184-375 s at the 14:00 peak on 11-23. Catch-up of the 107 M backlog in one durable: net 0.4 k/s at the production ceiling (days) to 2.1 k/s at the bench rate (about 14 h). Memory: the shipper's RSS grows by about 580 MB while consuming MD_BINANCE at the 100 k cap (79 -> 658 MB in the bench); today 239 MB RSS, `MemoryMax=2G`. Shipping does not reduce QuestDB or NATS memory.
- Fabric: database `axioma-research`, 40.8 GB allocated of a 3 TB maximum; `market.bn_book_ticker` costs 56 B per row (12.4 GB for 231.7 M rows), so MD_BINANCE at 173 k msgs/min is about 250 M rows and 14 GB per day. Compute (CU) headroom of the trial capacity cannot be read with the service principal (Capacity Metrics app): not determined.
- Coverage (QuestDB tables 2026-11-24): all of `bn_*` (collector events through OPS), `ct_depth`, `ct_spot` and `at_*` are in Fabric; `bn_*` lacks 2026-11-23 14:04 onward until the backfill; `dp_gap`, `dp_visibility`, `dp_writer_event` are writer diagnostics (47 h TTL) with no Fabric table, not needed; `ct_tick` and `ct_backfill_log` are no longer in QuestDB (dropped by P9, Fabric is their only copy; the 03:23 cron top-up reached 2026-11-23 03:23).

### Deploy page: collected cTrader streams without a name (branch `fix/ctrader-stream-names`, not merged)
- Finding: the "cTrader collected streams" dropdown labels (account, symbol_id) pairs only from `deploy/ctrader_streams.toml` (+ the `/etc/axioma/ctrader_streams.local.toml` overlay); QuestDB `ct_depth` has ids only. The repo has no automatic id -> name catalog usable at runtime (`symbols_manual.csv` has only 136 for 49208255 and the 48449283/48664595 pairs; ids are per broker), so the table stays hand-maintained.
- Added the six collected pairs, verified from each collector's log line `Resolved symbols`: 48449283/1 EURUSD, 21643149/2 GBPUSD, 49208255/141 NAS100.pro, /145 US500.pro, /146 USOIL.pro (acgmarkets). No `retired` mark added.
- Bug fixed: `load_streams` silently dropped names with lowercase letters (`NAS100.pro`) because it reused the bot-symbol regex; it now accepts the collector's `[A-Za-z0-9._]{1,24}`.
- Unresolved: the TOML header says only 48449283 is collected since 2026-11-23, yet 21643149 (GBPUSD) and 49208255 (3 symbols) have running collectors (`collector-ctl`) and rows in the last 24 h; the header comment was not changed. 7 tests in `admin_app/tests/test_deploy.py` fail on this machine before and after (the live overlay retires 48449283/114).

### Autotrade instances page: Start action and broker-symbol signal label
- A stopped bot had no Start button (only the shell could restart it). New `autotrade-ctl start <name>` (helper) and a Start button on `/admin/instances` for every bot that is not running and has a unit. The helper does `systemctl start` only: it is a no-op when the unit already runs and refuses without a unit, when the instance lock is held outside the unit, and when `state/KILL` exists (a bot with KILL exits at once; the helper never removes KILL). PAUSE is kept (a paused bot starts paused). Needs a re-install of `/usr/local/sbin/autotrade-ctl` and a restart of `axioma-admin`.
- The "Signal source" column of a `[signal]` bot now reads `<broker>-<symbol>` (e.g. `icmarketssc-BTCUSD`, `binance-BTCUSDT`) instead of `signal: BTCUSD`. The broker of a cTrader signal comes from the optional `broker` key of the collected-stream table (`deploy/ctrader_streams.toml` plus `/etc/axioma/ctrader_streams.local.toml`) by (account, symbol_id); with no row the label is `?-<symbol> (account <a> id <sid>)`. The four repo stream rows now carry `broker = "icmarketssc"`.

### Finding: a 2R take-profit makes the 1m bots worse (research only, nothing deployed)
- Backtest of a take-profit at 2 x the stop distance against the current exits (stop 4 sigma, hold 15, rollover, flip) on the strategy-factory simulator, after reproducing the BTCUSD / ETHUSD / XAUUSD verdict runs trade for trade. Opt-in `tp_r` / `tp_mode` / `tp_first` in `research/strategy_factory/backtest.py` (default off = registered simulation), driver `research/strategy_factory/tp_study.py`.
- Primary-path net bp/trade, 2R minus current (paired day-block 5-95 %): BTCUSD validation -0.36 [-0.57, -0.16], test -0.20 [-0.42, +0.03] (worse); XAUUSD -0.18 [-0.29, -0.07] / -0.19 [-0.26, -0.12] (worse); ETHUSD -0.25 / -0.31, intervals cross 0 (inconclusive, leaning worse). TP-first and close-only fills do not change the sign consistently. All verdicts stay "no edge after costs".
- US500 not testable: legacy poc_reversion_1h-1m artifact, no factory template or verdict, US500 quotes collected only since 2026-11-23 23:46 UTC. Report: `research/output/tp2r_backtest.md` (gitignored, copied to the main checkout).

## 2026-11-23

### Rust cTrader writer and collector merged to `main` (not deployed)
- `feat/rust-ct-writer` and `feat/rust-ctrader-collector` merged into `main` as they were tested (the two entries above describe them). Nothing is deployed: the Python qdb-writer still reads MD_CTRADER, the `ctrader-collector@` units still run Python. Cutover runbooks: `rust/bn-qdb-writer/README.md` ("cTrader cutover runbook") and `rust/ct-collector/README.md` ("Deploy"), each with a rollback.

### Rust writer can write the cTrader tables (`feat/rust-ct-writer`, not deployed)
- `rust/bn-qdb-writer` gains `WRITE_CTRADER=1`: `ctrader.depth` / `ctrader.spot` become `ct_depth` / `ct_spot` rows identical to `dataplane/rows/questdb.py` (symbols account, symbol_id, broker; `ts_recv` timestamp; levels as `json.dumps` text; nulls dropped; prefix only, never the shadow suffix), the ct DDL (HOUR, TTL 47 h, DEDUP keys) is created at start, and the ct_depth visibility probe has its own slot as in `PROBE_GROUP`. A second instance with `BN_STREAM=MD_CTRADER` (durable `ct_writer`; unit template `deploy/dataplane-ct-writer.service`, no lag cap) can take MD_CTRADER over from `dataplane-qdb-writer`; `BN_STREAM=MD_CTRADER` without the switch is refused.
- Default off: the deployed MD_BINANCE writer is unchanged (dump, batch bodies and DDL byte-identical to the deployed binary on 54 043 Binance messages in three configurations; hot path about 5-10 % slower from the larger payload struct).
- Tests: Rust/Python parity on 3 020 ct cases from the goldens, `golden_cases` and synthetic edge values (`tests/fixtures/ct_parity_*`, `tests/ct_parity.rs`, live `tests/parity/test_parity.py`); loop tests for a ct instance; end to end on a throwaway QuestDB 10.1.0 + NATS (`tests/parity/e2e_ct.py`): same columns, DEDUP keys and rows as the Python writer.
- Known differences: an object inside the levels is a bad message (never sent by the collector); the order of the per-table requests inside one batch can differ from Python when the first message of a table is bad or QDB_SKIP-dropped (pre-existing, also on MD_BINANCE; rows and bodies unchanged).

### Rust cTrader collector `ct-collector` (branch `feat/rust-ctrader-collector`, not merged, not deployed)
- New standalone crate `rust/ct-collector` (binary `ct-collector`), a drop-in for `ctrader_collector/collector/main.py` with `SINK=bus`, laid out like `rust/bn-collector` (its `bus.rs`, `nats.rs`, `log.rs`, `pyjson.rs` copied): same subjects on MD_CTRADER, `Nats-Msg-Id`, envelope v1 bytes, payloads, two publishers (`ctrader-collector@<instance>` and `.../spot`, own run id and pseq each), same env contract, token rules (`token_source.py` ported: store under shared flock, read-only, env fallback, 10 min watch, exit 0 onto a fresher token before expiry), session flow, 5 msg/s send queue, heartbeats, stall check and exit codes (0 SIGTERM / planned restart, 1 every fatal incl. messages left unsent at exit). `SINK=eventhub`/`both` (and an unset SINK) exit 78: Event Hub is not ported. The protocol types come from the FileDescriptorProtos embedded in the vendored `*_pb2.py` (`tools/gen_descriptors.py` -> `proto/openapi.fds` -> prost-build, no protoc). Deploy drop-in `deploy/ctrader-collector-rust.conf` (canary one instance; rollback = remove it). The Python collector is unchanged.
- Parity: `ctrader.depth`/`ctrader.spot` envelopes byte-identical to `dataplane/tests/golden/`; `tools/equivalence.py` feeds about 60 k synthetic cTrader frames (handshake, depth/spot edge cases incl. empty/one-sided books and sizes up to 2^63, every fatal/token message, unknown and corrupt payloads, stall checks) to the real Python session/collector/BusSink and to the Rust core: 48 037 output lines (requests, fatal reasons, bus messages) all byte-identical; 200 000 random int true divisions identical to Python; 20 token-store cases identical. End to end on a throwaway JetStream (port 14223) with a fake cTrader server: Rust and the unchanged Python collector each published 3 000 messages, all valid (`Envelope.validate`, `qdb_rows`, Msg-Id header, contiguous pseq), identical after normalising the clock-derived seq bases; both exited 0 on SIGTERM.
- Known differences: full outbox drops the newest message (Python: oldest); one NATS connection instead of two; JSON log lines with the Python messages; no `No reply to ProtoHeartbeatEvent` noise; malformed messages of ignored types are not fatal; TLS certificates are verified (Twisted's `ssl:` endpoint does not). Not verified without the live broker: the TLS handshake with `*.ctraderapi.com` under rustls/webpki roots, and the server's behaviour towards the Rust client. Cutover steps in `rust/ct-collector/README.md` ("Deploy").

### Binance cutover step 5: old MD_BINANCE durables deleted
- 16:43, after 30 min clean: bn_writer 0 pending, lag ≈ 8 ms, 0 write errors, no lag skips, all 4 collectors Rust with 0 dropped, load ≈ 10): deleted the abandoned durables MD_BINANCE/qdb_writer (10.0 M behind) and MD_BINANCE/fabric_shipper (46.5 M behind); only `bn_writer` remains on MD_BINANCE; MD_CTRADER/OPS consumers untouched. Status page: bus ok except the MD_BINANCE stream size (92 % of 150 GB, discard-old, warns above 80 %); visibility back to ok (p99 210 ms); "gaps" stays down until the backlog-period gaps leave its 24 h window.

### Rust Binance cutover (collector + writer) deployed
- Merged `feat/rust-bn-qdb-writer`, `feat/rust-bn-collector` and `fix/bn-writer-provision` (`dataplane/streams.py` provisions no MD_BINANCE consumer; `p9.writer_of` names `dataplane-bn-writer` for the bn_* market tables).
- 16:05 UTC: `bn-qdb-writer` installed (`/usr/local/bin`), `dataplane-bn-writer` enabled (durable `bn_writer`, deliver new: the ≈ 7.7 M-message Python backlog of ≈ 1 h was skipped, as the owner accepted); `WRITER_EXCLUDE_STREAMS=MD_BINANCE` set and `dataplane-qdb-writer` restarted onto OPS + MD_CTRADER. Within 1 min: every symbol's `bn_book_ticker` current to the second, lag ≈ 12 ms, 0 write errors, ≈ 10 % of a core.
- 16:08 BTCUSDT canary on `bn-collector` (impl rust, snapshot synced, 81 k acked in the first minute, 0 dropped, 8.5 % CPU, 11 MB; the Python process had dropped 223 k since its start, most likely in the burst); 16:10–16:11 template drop-in `binance-collector@.service.d/rust.conf` and ETHUSDT, XAUUSDT, SOLUSDT restarted: all Rust, 0 dropped, ≈ 23 % of one core for all four. Load ≈ 20 → ≈ 11, CPU pressure ≈ 65 % → ≈ 30 %. `axioma` restarted (status page shows `dataplane-bn-writer` and `bn_writer`).
- Pending (scheduled 16:43): delete the abandoned durables MD_BINANCE/qdb_writer (≈ 4 M behind) and MD_BINANCE/fabric_shipper (≈ 40 M behind); until then the status page reports them down. The visibility and gap items show the backlog period until it leaves their windows.

### Rust Binance collector `bn-collector` (branch `feat/rust-bn-collector`, not merged, not deployed)
- Owner decision after the burst overload: rewrite the Binance collector in Rust (the writer separately). New standalone crate `rust/bn-collector` (binary `bn-collector`), a drop-in for `python -m binance_collector` with `SINK=bus`: same subjects, `Nats-Msg-Id`, envelope v1 bytes, payloads, per-stream `(src, run, pseq)` and OPS events; same env vars (only `SINK=bus`; anything else exits 78). Single-threaded tokio, bounded outbox that drops the NEWEST message on overflow (pseq still consumed, so the writer sees the gap), counted as `md_dropped` and reported at most every 10 s as a log line plus a `collector_event` of kind `error`; SIGTERM flushes acks for up to 10 s.
- Parity: byte-identical to `dataplane/tests/golden/binance.*.v1.json`; `rust/bn-collector/tools/equivalence.py` replays about 61 k synthetic inputs through the Python modules and the Rust core: 56 463 published messages identical (96 differ only in the JSON-decoder wording of `bad message` details), float repr identical on 300 k doubles. Found on the way: Python 3.12+ `sum()` is compensated, which the Rust `*_qty_sum_5` reproduces.
- Benchmark (local fake Binance feed, throwaway NATS on 14222): at 2 k msgs/s Python 48 % of a core, Rust 10 %; at about 8.7 k msgs/s Rust 30 % (34 % per 10 k msgs/s, 15 MB RSS) while Python saturates (88 %), falls behind and drops. 60 s live smoke test on SOLUSDT into a scratch stream: 27 658 messages, all valid, no pseq gap. Deploy: `deploy/binance-collector-rust.conf` (ExecStart override, canary one symbol); rollback is removing the drop-in.

### Rust MD_BINANCE writer `bn-qdb-writer` (branch `feat/rust-bn-qdb-writer`, not merged, not installed)
- New standalone crate `rust/bn-qdb-writer` (binary `bn-qdb-writer`, proposed unit `deploy/dataplane-bn-writer.service`, `CPUQuota=50%`, `Nice=0`): pulls MD_BINANCE with its own durable `bn_writer` (created with deliver `new`, AckPolicy::All: one ack per batch, only after QuestDB answered 2xx for every chunk), writes the `bn_*` tables over hand-rolled ILP/HTTP with the same rows as `dataplane/qdb_writer.py`, keeps gap tracking (`dp_gap`), the visibility probe (`dp_visibility`), start/stop rows (`dp_writer_event`), rejects to `ops.reject.md_binance` and a Python-shaped metrics line.
- Lag cap (default on): a message older than 120 s (server store time) or more than 2 M pending makes it write and ack the batch in hand and re-create the durable at the end of the stream; the skipped stream sequences go to `dp_gap` with `src=lagskip:MD_BINANCE` (replayable from the stream for 72 h) and `dp_writer_event kind=lag_skip`.
- Parity with the Python writer: 4 043 envelopes (the goldens, 4 000 synthetic edge cases, every reject rule) give byte-identical ILP lines and request bodies (`cargo test`, `tests/parity/test_parity.py` live against `dataplane/`); 4.2 M random doubles format like Python `repr`; DDL identical; 30 k messages written end to end by both writers into scratch `zz_bench_*` tables (dropped) gave identical tables.
- Benchmark on the live MD_BINANCE mix (13:15-14:15 row counts: book_ticker 91.8 %, agg_trade 7.0 %, book_l5 1.0 %): end to end through a throwaway NATS 103 k msgs per CPU-second vs 9.5 k for the Python writer (10.9x), 54 k vs 6.7 k msgs/s wall; hot path alone 202 k vs 21.7 k (9.3x).
- `dataplane/qdb_writer.py`: new `WRITER_EXCLUDE_STREAMS` (default empty, nothing changes until set; a name not among the consumers or excluding everything is a startup error); the cutover sets `WRITER_EXCLUDE_STREAMS=MD_BINANCE` so the Python writer keeps OPS and MD_CTRADER.
- `webapp/status.py`: `dataplane-bn-writer.service` in the qdb_writer section (n/a until installed), durable `MD_BINANCE/bn_writer` judged like `qdb_writer` (60 s / 300 s), the gaps item no longer counts `lagskip:*` rows and a new "lag skips" item warns when the cap fired in 24 h.
- Cutover runbook (build, install, unit, env, start order, verification queries, rollback, when to delete the old `MD_BINANCE/qdb_writer` durable) in `rust/bn-qdb-writer/README.md`. Follow-ups: `dataplane/streams.py` still provisions `MD_BINANCE/qdb_writer` (deliver all) and `p9.writer_of` still names only the Python unit for `bn_*` swaps.
- Tests: cargo 29 passed; `dataplane/tests` 248 passed, 2 failed as on `main` (`test_p9`: `test_check_p9_passes_on_a_healthy_hot_store`, `test_readers_tell_a_young_symbol_from_a_retention_cut`); `webapp/tests` 166 passed, 4 failed as on `main` (three trades-report status tests, `test_sql_mirror_login_failure_names_the_grant`).

### Binance no longer shipped to Fabric; Rust Binance collector and writer started
- Owner decision 14:10 UTC after the market-burst backlog: the Binance collector and its bus → QuestDB writer move to Rust (bus kept); Binance stops going to Fabric; losing minutes to hours of data is accepted.
- Applied 14:13: `/etc/dataplane/fabric-shipper.env` `SHIP_STREAMS=OPS,MD_CTRADER` (was `MD_BINANCE,OPS,MD_CTRADER`; backup `fabric-shipper.env.bak-20261123`), shipper restarted (starting: streams=['OPS', 'MD_CTRADER']). Fabric `market.bn_*` keeps its history, no new rows; its MD_BINANCE backlog (≈ 3.2 M) is abandoned. Rust crates in progress on `feat/rust-bn-collector` and `feat/rust-bn-qdb-writer`.

### Finding: Binance qdb-writer backlog from a market burst (not from stopping a collector)
- From 13:56 UTC every Binance symbol in QuestDB looked stopped (newest rows minutes old) right after XAUTUSDT was stopped/removed and SOLUSDT created from the admin page. Cause: BTCUSDT/ETHUSDT trades jumped ~40x at 13:55 (≈ 1.3 k → ≈ 50 k per minute each); `dataplane-qdb-writer` could not keep up on the CPU-starved host (load ≈ 20 on 8 cores, CPU pressure ≈ 65 %, QuestDB ≈ 3.8 cores), so its MD_BINANCE backlog grew from 0 to > 1 M messages (lag > 100 s and rising at 14:02). The collectors, SOLUSDT included, kept publishing and the bus acked everything; nothing is lost (MD_BINANCE keeps 72 h). The cTrader path was unaffected. The XAUTUSDT stop was coincidental; SOLUSDT adds a little load.

### Helper log rotation; system map brought up to date
- New `deploy/axioma-helpers.logrotate`, installed as `/etc/logrotate.d/axioma-helpers`: weekly, 26 kept, compressed, `create 0640 root root` for the collector-ctl, binance-collector-ctl and autotrade-ctl audit logs (no copytruncate: each helper opens its log per write). Dry run clean; a forced rotation of a scratch copy renamed the log and created an empty 0640 one.
- SYSTEM_MAP corrections (checked against the host 13:50 UTC): no autotrade bot is deployed (the test-btc-eurusd / test-ct-btcusd rows and the timeframe-experiment description removed; all bots archived in `/root/axioma-archive/`); cTrader collectors are 48449283 XAUUSD/BTCUSD/EURUSD and 21643149 GBPUSD, the 48664595 ones removed 11:51; Binance XAGUSDT/PAXGUSDT removed from the admin page 13:00; the token store row describes the two cTrader IDs and six accounts; `feat/ctid-login`, `chore/token-store-only` and `feat/delete-default-instance` were already merged, so nothing is pending.

### Collector controls deployed
- `feat/collector-controls` merged; `/usr/local/sbin/binance-collector-ctl` (root 0755) and `/etc/sudoers.d/axioma-binance-collector-ctl` installed (`visudo -c` OK); `axioma-admin` restarted. Checks: helper `list` via sudo as axioma returns the 6 Binance collectors; a bad symbol is a usage error (exit 2); running without sudo as axioma is refused (exit 1); `/admin/collectors` and `/admin/api/collectors` require login.

### Admin: collector controls for both venues (branch `feat/collector-controls`, not merged, not installed)
- `/admin/collectors` now has controls: per row Stop (with a confirmation), Start, and Remove (the collector name must be typed), for cTrader and Binance collectors; stopped collectors that still have an env file are listed too (from the helpers' `list`, merged with the status payload). "Add a collector": a Binance symbol form and an "Add cTrader collector" link per connected account (the existing `/admin/collectors/new?account=<id>` flow). The page gets its CSRF token from the new login-required `GET /admin/api/collectors` (token, both helpers' listings with the running bots that use each collector, connected accounts); all mutations are plain form POSTs. Payload text is still inserted with textContent only; the re-render pauses while a Remove name is typed.
- New root helper `binance_collector/ops/binance_collector_ctl.py` (to be installed as `/usr/local/sbin/binance-collector-ctl`, own sudoers file `deploy/admin-app/sudoers.d/axioma-binance-collector-ctl`): `list`, `create|stop|start|remove <SYMBOL>` with SYMBOL = `[A-Z0-9]{1,16}` + `USDT`/`USDC`. Fixed env content (`QUESTDB_HTTP`, `SINK=bus`) written O_EXCL/O_NOFOLLOW through a dir fd of `/etc/binance-collector` (must be root-owned, not world-writable), flock, log `/var/log/axioma/binance-collector-ctl.log`, cap 12 collectors, rollback when the unit fails or restarts within 15 s, Stop = `disable --now`, Remove only when inactive/failed and archives the env file and any drop-in dir into `/root/axioma-archive/`. No network access: the admin app checks Binance exchangeInfo (TRADING perpetual) before calling it and suggests near names when the symbol does not exist. A separate helper rather than a collector-ctl subcommand group: different unit, env dir and content (no secrets, no streams overlay), so collector-ctl's argv, tests and sudoers scope stay unchanged.
- New routes `POST /admin/binance-collectors/new` and `POST /admin/binance-collectors/<SYMBOL>/<stop|start|remove>` (login, CSRF). Stop and Remove of a collector of either venue (the existing cTrader routes too) are refused, naming the bot, while a RUNNING autotrade bot takes its signal from it (`admin_app/collector_guard.py`: `[signal]` entries, `data.binance_symbol(s)`, and bots without `[signal]` conservatively block every cTrader collector of a traded symbol; a `[signal]` cTrader symbol id whose stream name is unknown blocks every collector of that account; unreadable bot list = refused).
- `docs/OPERATIONS.md` section 1: the admin page is now the normal way to add/stop/start/remove a Binance collector; the manual steps stay as the fallback. Busy symbols still need the `CPUQuota=150%` drop-in by hand.
- Tests: `binance_collector/tests/test_binance_collector_ctl.py`, `admin_app/tests/test_binance_collectors.py`. `admin_app/tests/test_deploy.py::NameAndSignalTests::test_the_repo_streams_file_retires_the_demo_streams` still fails as on `main`.

### Admin: read-only collector status page
- New page `/admin/collectors` ("Collector status", `admin_app/static/collectors.html`): summary counts by status, a table of the cTrader depth collectors (unit state, uptime, restarts, last-event age, rows in 15 min, ingestion lag, detail) and one of the Binance collectors, worst status first, auto-refresh every 15 s with a stale-data banner. It reads the existing `/admin/api/status` JSON (no new data source or proxy), shows no start/stop buttons, and has a dark mode. Linked from the dashboard and from `/admin/status`. Goes live after merge and `systemctl restart axioma-admin`.
- `admin_app/tests/test_deploy.py::test_the_repo_streams_file_retires_the_demo_streams` fails on `main` too (not caused by this change).
- Merged and deployed (`axioma-admin` restarted 2026-11-23).

### Status page reads the collector streams overlay
- `webapp/status.py` now reads `/etc/axioma/ctrader_streams.local.toml` after `deploy/ctrader_streams.toml` (an overlay entry replaces the repo entry for the same account + symbol id; a missing or malformed file only loses its own entries). Retired marks include the overlay, so a collector stopped from the admin page shows n/a instead of stale/down. Stream-file names fill the gaps where the symbol catalogue has no row, so a collector made from the admin page gets its symbolId and a real data status instead of "symbol not in the catalogue". Merged and deployed (`axioma` restarted 2026-11-23); live status confirms the EURUSD and GBPUSD collectors ok.

### Status page: EURUSD and GBPUSD collectors showed "unknown"
- `ctrader-collector@icmarketssc-48449283-EURUSD` (symbol id 1) and `@icmarketssc-21643149-GBPUSD` (symbol id 2), made from the admin page with collector-ctl, were running and publishing, but the status page rated their data "unknown: symbol not in the catalogue": it names a collector's stream from the SQLite symbol catalogue, which had no rows for these (account, symbol id) pairs. Added both to `webapp/symbols_manual.csv` (FX) and loaded them into `symbol_manual` in the live DB (`load_symbols.py`); no restart needed. Both now show ok / live. The status page now also reads the streams overlay (entry above), so later admin-made collectors need no catalogue row.

### collector-ctl refused an empty streams overlay
- "Make collector" failed with "ctrader_streams.local.toml has no valid [[stream]] list": the overlay created empty by the install step parsed as no list at all. An empty file is now an empty list; a `stream` key that is not a list-of-tables is still refused. Needs a re-install of `/usr/local/sbin/collector-ctl`.

### collector-ctl read the wrong app-credential keys
- First real "Make collector" (EURUSD on 48449283 and on 48935994) was refused with "app credentials missing": the helper looked for `ctrader_client_id`/`ctrader_client_secret`, but `/etc/axioma/ctrader-app.env` uses `CTRADER_APP_CLIENT_ID`/`CTRADER_APP_CLIENT_SECRET` (quoted). Fixed (`APP_ENV_KEYS`, same keys as `admin_app/ctrader_oauth.load_app_creds`); tests now use the real format. Nothing was written by the refused attempts. Needs a re-install of `/usr/local/sbin/collector-ctl`.

### Unified cTrader ID login (branch `feat/ctid-login`, not merged)
- Owner request: one login per cTrader ID (id.ctrader.com, or Google via `id.ctrader.com/connect/google?keepAuth=1`), every account of the ID added automatically with demo/live and broker, one shared access/refresh pair, several IDs, delete an ID, any account usable as a collector or for autotrade.
- Finding: `openapi.ctrader.com/apps/auth` already redirects through `openapi.ctrader.com/sso/login` to `id.ctrader.com/api/login`; only the Open API code exchange yields tokens. The Google link signs in to cTrader ID but never returns to us, so the admin page opens it in a popup and then continues to the authorize step (which reuses the cTrader ID session). The owner's four `/auto-trade/start` attempts 09:32-09:34 UTC never reached the callback.
- Design: architect spec; the cTrader ID key is `ProtoOACtidProfile.userId`; accounts listed on both hosts and merged; broker from `ProtoOATrader.brokerName` (best effort, 30 s budget, "Refresh account details" fills gaps). Tokens stay in `accounts/<id>.json` (new fields `ctid_user_id`, `broker_name`) so collectors, bots, backfill and the refresh timer are unchanged; token-free records `ctids/<userId>.json`. Both registered redirect URIs kept; the old start routes redirect to `/ctrader/login`.
- Owner-level defaults taken (changeable): deleting an ID destroys its token files (no archive) and is refused while any bot or collector (or the tick backfill) uses one of its accounts, failing closed when either list cannot be read; bots on a shared pair keep today's SAFE behaviour on a rejected token; new collectors' streams go to `/etc/axioma/ctrader_streams.local.toml` (outside git, read by the deploy page); the status page does not read that overlay yet.
- New root helper `collector-ctl` (`ctrader_collector/ops/collector_ctl.py`, sudoers `deploy/admin-app/sudoers.d/axioma-collector-ctl`): list / create / stop / start / remove `ctrader-collector@<broker>-<account>-<SYMBOL>` with `SINK=bus` env files. Security review: no escalation or secret leak; fixed before merge: create rollback on a broken overlay or a systemctl timeout, remove fail-closed on unknown unit state, crash-loop detection, a global flock, a cap of 16 collectors, hardened token-file read, exact backfill guard, no silent overlay rewrite.
- Fixed in passing: a race in `refresh_accounts` (a refresh during a login could split a shared pair); it now rescans its group under the locks.
- Existing accounts 48449283 and 48664595 hold two separate pairs and show as "Unassigned" until the owner presses "Identify" (metadata only, no token change); one login afterwards unifies them.

### ax5m deleted
- The owner deleted ax5m from the admin page at 09:36 UTC (the first use of the default-instance delete): archived to `/root/axioma-archive/ax5m-20261123T093601Z/` (config, logs, state, unit); `state/` and `logs/` keep only `test-btc-eurusd` and `test-ct-btcusd`; `ctrader-autotrade.service` is gone. `config.toml` removed from git and ax5m's two report lines removed from `deploy/axioma-trades-{report,live}.cron` (installed into `/etc/cron.d`). Running bots: the owner's test bots only.

### Default instance deletable; a missing --config is an error; stale report crons removed
- Merged `feat/delete-default-instance`: the root helper can delete ax5m (`config.toml`, unit `ctrader-autotrade.service`, only the top-level files of `state/` and `logs/`; other instances' subdirectories stay), names `ax5m` and `axq-poc4h-v1` stay reserved, tests read fixture copies of the shipped configs, and the six tracked configs of the bots the owner deleted are removed from git. Installed `/usr/local/sbin/autotrade-ctl` from the repo and restarted `axioma-admin`; `autotrade-ctl delete-check ax5m` → "delete allowed: stopped, broker shows 0 open positions and 0 pending orders".
- `autotrade.config.load`: an explicit `--config` naming a missing file is now a `ConfigError` ("config file not found: <name>") instead of silently running on the defaults (state dir `state/` = ax5m's journal); found because the report crons still named the deleted bots' configs.
- Removed the report lines of ax1m, ax15m, ax30m, ax1h, ax5m-bn, ax1m-bn from `deploy/axioma-trades-report.cron` and `deploy/axioma-trades-live.cron` and installed both into `/etc/cron.d`; only ax5m's lines remain (they fail with the error above once ax5m is deleted: remove them then). Dropped the two "install the cron" open decisions (done).

### Default instance (ax5m) deletable; tests decoupled from the live configs
- **Why:** the admin page refused to delete ax5m (`ctrader-autotrade.service`): its `state/` and `logs/` contain the other instances' dirs and `config.toml` is the CLI default.
- **Helper (`ops/autotrade_ctl.py`):** `delete-check`/`delete` accept the default instance. Same preconditions (unit stopped, instance lock free, broker open-count 0). It archives only `config.toml`, the unit (disable, move, daemon-reload) and the top-level regular files of `state/` and `logs/` into `/root/axioma-archive/ax5m-<UTC>/`; sub-directories and symlinks stay, so the other instances are untouched. A second instance whose state/log dir IS `state`/`logs` still refuses. `deploy` refuses `ax5m` and `axq-poc4h-v1` (`RESERVED_NAMES`, mirrored from `deploy_catalog.py`; the deploy page's `taken_names` already reserved them without `config.toml`).
- **CLI:** `autotrade` without `--config` and without `config.toml` fails with `config error: config.toml not found; pass --config` instead of running the empty defaults. An explicit `--config` naming a missing file still loads the defaults (existing test `test_no_toml_uses_defaults`): a cron line naming a deleted instance's config therefore runs `trades-report` on the defaults (ax5m's name). The installed `/etc/cron.d/axioma-trades-report` and `axioma-trades-live` still have lines for ax1m, ax15m, ax30m, ax1h (and the repo copies also ax5m-bn, ax1m-bn): remove them.
- **Admin page:** ax5m has Delete like the others; no more "default instance" block.
- **Tests:** copies of the seven shipped configs in `ctrader_autotrade/tests/fixtures/shipped/` (`tests/shipped.py`: `SHIPPED_DIR`); every test reads them, none reads the live `config*.toml`. `git rm` of the live `config.{1m,15m,30m,1h,5m-bn,1m-bn}.toml` (owner-deleted instances; archived copies in `/root/axioma-archive`). `config.toml` stays tracked until ax5m is deleted. `ctrader_autotrade/.gitignore` ignores `/config.*.toml` (live deploy-page configs are deployment state, not source).
- **After merge:** `install -o root -g root -m 0755 ctrader_autotrade/ops/autotrade_ctl.py /usr/local/sbin/autotrade-ctl`, restart the admin app; the merge deletes the six tracked configs from the checkout.

### Token refresh verified; static token copies deleted; bots deleted by the owner
- **Refresh was broken:** `/etc/axioma/ctrader-app.env` was 0 bytes since 2026-11-23 04:00:01 (all four files in `/etc/axioma` were rewritten then, consistent with re-running `deploy/admin-app/INSTALL.md` steps 1-4, whose step 2 recreates the file empty). `token_refresh --accounts` failed with `OAuthError` ("app credentials incomplete") before calling cTrader, so the daily timer could never refresh; the stores were left untouched. The owner restored the file at 08:43 (values copied from the collector env files). `INSTALL.md` step 2 now creates the file only when it does not exist.
- **Forced refresh, 08:50:** `runuser -u axioma -- venv/bin/python -m token_refresh --accounts --force`: both accounts `refreshed`, status ok. 48449283 4618c1368a → 840fa844fa, 48664595 406e26e6c3 → dc763ec55a, both new pairs expire 2026-12-23 18:50 UTC. cTrader did not invalidate the old access tokens (collectors kept streaming; their 10-min watch logged the newer store token). Restarted both 48449283 collectors at 09:00:52 and 09:01:08: authorized with `token=store:840fa844faf3ddc8`, data resumed in ~8 s. Demo token checked read-only with `autotrade --config config.test-ct-btcusd.toml probe` (account 48664595 verified, not live).
- **Merged `chore/token-store-only`** (every bot config `[execution] account = "48664595"`; tick backfill reads the account store and its default data account is now `icmarketssc-48449283`, live host; tests 608 passed + 2 known).
- **Deleted static tokens (09:02):** the `access_token`, `refresh_token`, `access_token_expires_in`, `obtained_at_epoch` lines from `ctrader_autotrade/.env` (also `ctidTradeAccountId`), all four `/etc/ctrader-collector/*.env` and `/etc/ctrader-collector/disabled/acgmarkets-49208255-XAUUSD.env.disabled`; the legacy stores `/etc/axioma/tokens/{collector,autotrade}.json` (+ `.lock`, `.migrated.json`); the `.prev` copies in `accounts/` (recreated at each refresh); the units `token-refresh-{collector,autotrade}.{service,timer}` (disabled, daemon-reload). The account store is now the only token source; the collector's `TOKEN_SOURCE=env` rollback no longer has a token to fall back to.
- **Bots (owner, admin page, 08:26–08:38):** flattened and stopped all bots, deleted ax15m, ax15m-bn, ax5m-bn, ax30m, ax1m-bn, ax1h, ax1m (archived under `/root/axioma-archive/<name>-<UTC>/` with config, logs, state and unit), stopped ax5m, and deployed `test-btc-eurusd` (EURUSD on a Binance BTCUSDT signal) and `test-ct-btcusd` (BTCUSD on cTrader 48449283/114). The 08:49 merge restored the deleted bots' tracked config files in the checkout (no units). A restart of the 7 bot units at 08:49 found 6 units gone and started `ctrader-autotrade` (ax5m), which the owner had stopped; it was stopped again at ~08:52 with no trades, 0 orders, 0 positions.

### Every cTrader consumer on the account token store (branch `chore/token-store-only`)
- Bots: `[execution] account = "48664595"` added to `config.toml` (ax5m), `config.1m.toml`, `config.15m.toml`, `config.30m.toml`, `config.1h.toml`, `config.5m-bn.toml`, `config.1m-bn.toml` (`config.ax15m-bn.toml` had it). `autotrade --config X check` passes for all (account file read, demo). After this the bot's `.env` needs only `clientID`, `clientSecret` (and `KUSTO_*` / `AZURE_*` when `[data] source = "kql"`; none of the eight configs uses it today). It no longer reads `access_token`, `refresh_token`, `access_token_expires_in`, `obtained_at_epoch`, `ctidTradeAccountId` (`config._load_execution_secrets`); `state/token.json` (the `.env` path's refreshed-token cache) does not exist.
- Tick backfill: `tools/ctrader_backfill/config.py` loads `ctrader_collector/collector/token_source.py` and takes the access token from `/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json` when it exists (shared read-only flock, account id checked, env `access_token` only without a store file or with `TOKEN_SOURCE=env`; source and fingerprint logged). The env file no longer needs `access_token`. The cron runs as root, which reads the 0700 axioma store dir; no change needed.
- Backfill data account switched from 48664595 (demo host) to 48449283 (live host, XAUUSD 41; `run_all.sh` default `BROKERS=icmarketssc-48449283`; `session.py` already supported `CTRADER_HOST=live`). The checkpoint is keyed (broker, side, day) and the dedup key has no account, so the 7-day re-fetch adds only ticks not already in `ct_tick`; the feeds of the two accounts agree (10 s mids differ by +0.002 bp). `BROKERS=icmarketssc-48664595` reverts. First run after deploy: 03:23 UTC next cron.
- Remaining readers of the token keys: bots (store), collector (`token_source.py`: store, env only without a store file), backfill (same), admin app and `token_refresh --accounts` (store writers), `token_refresh --consumer` and the admin page's legacy table (`collector.json` / `autotrade.json`, `.migrated.json` markers; only the disabled timers `token-refresh-collector` / `token-refresh-autotrade` run it). `webapp/status.py` and `webapp/sql_mirror.py` read none.
- Deletable once the bots and collectors run on this branch and the next backfill ran (static pair fingerprint `3925c3a959`): the four token lines in `ctrader_autotrade/.env` and in each `/etc/ctrader-collector/icmarketssc-{48449283,48664595}-{XAUUSD,BTCUSD}.env` (the 48664595 ones hold only `access_token`), and the legacy stores. Commands (root; key names only, no values printed):
  `sed -i -E '/^(access_token|refresh_token|access_token_expires_in|obtained_at_epoch)=/d' /root/axioma-analytics/ctrader_autotrade/.env /etc/ctrader-collector/icmarketssc-*-*.env`
  `sed -i '/^ctidTradeAccountId=/d' /root/axioma-analytics/ctrader_autotrade/.env` (optional, no longer read)
  `rm -f /etc/axioma/tokens/{collector,autotrade}.json{,.lock} /etc/axioma/tokens/{collector,autotrade}.migrated.json`
  `systemctl disable --now token-refresh-collector.timer token-refresh-autotrade.timer; rm -f /etc/systemd/system/token-refresh-{collector,autotrade}.{service,timer}; systemctl daemon-reload` (they only drive the legacy `--consumer` mode). `/etc/ctrader-collector/disabled/acgmarkets-*.env.disabled` still holds its own retired token lines.
- Deploy: merge, restart the seven `ctrader-autotrade*` units that changed (`ctrader-autotrade`, `-1m`, `-15m`, `-30m`, `-1h`, `-5m-bn`, `-1m-bn`); the backfill picks the change up at its next cron run. Collectors need no restart.

### Collector token from the account store: deployed
- Merged `fix/collector-token-store` and `feat/all-strategies-deployable`; restarted `axioma-admin`. Restarted `ctrader-collector@icmarketssc-48449283-XAUUSD` at 05:48:23 and `-BTCUSD` at 05:48:57 UTC: both log `access token from account store ... fingerprint 4618c1368a3ce197, expires 2026-12-22 16:30:36 UTC`, `token=store:4618c1368a3ce197`, application and account authorized on the live host, subscribed; `ct_depth` rows for 41 and 114 resumed within about 8 s. CFD bots: 0 restarts, no `qdb_stale`/`qdb_gap`. The env-file tokens (expiring 2026-12-02) are now unused; removing those lines from `/etc/ctrader-collector/icmarketssc-48449283-*.env` is an owner step (keep them until 12-02 if wanted as a `TOKEN_SOURCE=env` fallback).

### Collector reads the account token store; refresh threshold 72 h (branch `fix/collector-token-store`)
- Finding: the live collectors (48449283 XAUUSD and BTCUSD) authenticate with the env `access_token` (fingerprint `3925c3a959fcd9d3`, expires 2026-12-02 21:54 UTC) and never refresh; the account store `/etc/axioma/tokens/accounts/48449283.json` already holds a newer pair (access `4618c1368a3ce197`, obtained 2026-11-22 07:30, expires 2026-12-22 16:30 UTC).
- `ctrader_collector/collector/token_source.py` (new): at every start the access token comes from `<TOKEN_DIR>/accounts/<ctidTraderAccountId>.json` when the file exists (read only, shared flock on `<id>.json.lock` if present, never created or written; `account_id` must match; an invalid store stops the start), else from the env `access_token` (`TOKEN_SOURCE=env` forces env). Source and fingerprint are logged, never the value; `Config` no longer shows the token or client secret in its repr.
- Invalidation: `CH_ACCESS_TOKEN_INVALID` / `OA_AUTH_TOKEN_EXPIRED`, `ProtoOAAccountsTokenInvalidatedEvent` for the account and `ProtoOAAccountDisconnectEvent` flush and exit 1 (systemd restarts in 10 s onto the store's token); the log says whether the store holds a newer token or is stale. `ProtoErrorRes` and `ProtoOAClientDisconnectEvent` are now fatal too (they were ignored).
- Proactive: every 10 min the store is re-read; if the token in use expires within 1 h and the store holds a newer token that does not, the collector flushes and exits 0 to switch before expiry.
- Finding: `token-refresh-accounts.timer` is `OnCalendar=daily` + `RandomizedDelaySec=1h` (runs 23-25 h apart) and refreshed only below 24 h: a pair with 24-25 h left at one run expired before the next, and a single failed run meant expiry. `admin_app/account_tokens.py` `THRESHOLD_S` is now 72 h (at least two attempts before expiry; one rotation about two days earlier per ~30-day token). Code change only: no unit change needed (descriptions in `deploy/token-refresh-*.service` updated to say 72 h; the installed copies keep the old text until re-installed, cosmetic).
- Tests: `ctrader_collector/tests/test_token_source.py` (store read, mismatch, fallback, lock, invalidation exit codes, proactive restart, no token in logs); admin threshold tests. The `test_bus_sink` reactor timing test (100 ms bound) also flakes on `main` under host load.
- Deploy (main session): merge; restart `ctrader-collector@icmarketssc-48449283-XAUUSD`, check, then BTCUSD (10-20 s gap each). Check: journal shows `access token from account store ... fingerprint 4618c1368a3ce197`, `Account authorized`, `Subscribed`; QuestDB `ct_depth` rows for 48449283/41 and /114 within 30 s. Rollback: revert the merge and restart, or `TOKEN_SOURCE=env` in the env file and restart. Owner afterwards: remove the env token lines (/etc).

### All strategies deployable: deploy status separated from the research verdict
- Owner: "make all strategies deployable for forward and discretionary purposes". Branch `feat/all-strategies-deployable`.
- Every artifact (3 research, 5 legacy) now carries `deploy_status = "DEPLOYABLE"` and `deploy_purpose = "forward test / discretionary"`; the factory emits both for future runs (`research/strategy_factory/deploy.py`). The research verdict stays as information: `research_grade` is worded "no edge after costs" for the three research strategies (card.json results unchanged, byte-identical; the grade string "NOT DEPLOYABLE" stays there) and "no factory verdict" for the legacy five (reason: expected P&L negative per DESIGN.md).
- Admin pages (/admin/research, /admin/catalog, deploy form and preview): the big green badge is the deploy status; the research verdict is neutral grey beside it. No red "NOT DEPLOYABLE" any more. card.md and INDEX.md show both.
- Deploy form: legacy artifacts get a note naming the collected cTrader account (48449283); "same as execution account" is offered only when a tradable account has a collected stream (the demo 48664595 streams are retired).
- Offline end-to-end test of all 8 artifacts: deploy form build (render + bot loader), root helper `check_staged`, bot `config.load`, execution account 48664595; research artifacts with Binance signals (XAUUSDT->XAUUSD, BTCUSDT->BTCUSD, ETHUSDT->ETHUSD), legacy ones with cTrader 48449283/41 and /114. No blocker found; the root helper is unchanged (no re-install).

### Cutover executed: cTrader data from 48449283 only, Event Hub ingestion stopped
- Owner (2026-11-23): stopping all bots is fine as long as data and strategy artifacts are kept; transition everything, merge, delete finished worktrees.
- 04:58 pre-check: QuestDB `ct_depth` fresh for 48449283/41, /114 and 48664595/41, /10026. Merged `feat/ct-source-48449283`; `autotrade check` OK on all 8 configs.
- 04:59 stopped all 8 bots (`close_on_shutdown`); `open-count` = 0 orders, 0 positions on every config. Journals (`ctrader_autotrade/state/`), logs and `research/strategy_catalog/` untouched.
- Loaded `webapp/symbols_manual.csv` (5 rows) into `symbol_manual` (as `axioma`).
- Installed `/etc/cron.d/axioma-flat` from `deploy/axioma-flat.cron` (only change: `EXPORT_FLAT_SOURCE=questdb`) and `/etc/systemd/system/axioma.service.d/raw-source.conf` (`WEBAPP_RAW_SOURCE=platform`); restarted `axioma`.
- 05:01:14 stopped and disabled `ctrader-collector@icmarketssc-48664595-{XAUUSD,BTCUSD}`: Event Hub ingestion ended (last 48664595 rows 05:01:10–05:01:12). Env files kept (the tick backfill uses the XAUUSD one). Deleted the `MD_CTRADER/es_forwarder` durable (consumers now fabric_shipper, qdb_writer).
- 05:01:30 started all 8 bots. CFD bots log "trade 48664595 XAUUSD, signal ctrader 48449283 id 41" and decide with `data=qdb`; 0 restarts, no `qdb_stale`/`qdb_gap`/Kusto errors by 05:06; ax1m entered at 05:05. The warm-up line still says "KQL buckets" (a legacy label in the shared installer, `runner._install_kql`); the source is QuestDB `ct_depth`.
- Post-check: `ct_depth_history --since 2026-11-05 --until 2026-11-24 --verify-only` → 19 days, 0 with a gap (incl. 11-23 up to the collector stop: 48664595-10026 44,683 = 44,683, -41 44,174 = 44,174). Bus consumers pending 0.
- Merged `chore/check-p5-skip-no-reference` (harmless; the P5 gate is moot). Kusto `agg_dom`, `dom_book_snapshot`, `metrics_5m` keep their history and get nothing new; deleting the Eventhouse/Eventstream stays an owner decision.

### cTrader source = account 48449283 only; Eventhouse retired (branch `feat/ct-source-48449283`)
- **Owner decision:** "We will be retiring Eventstream anyway. Just use that 48449283 for data source. All cTrader accounts can be both a data source or trade. This time, just use that to ingest data to QuestDB. I don't care about the transition as long as those data are in KQL; you may also stop the Event Hub ingestion once all are migrated." Follow-up: all bots may be stopped for the switch (data and strategy artifacts kept); merge all once done.
- **Migration check (read-only):** every `agg_dom` stream-day 2026-11-05 → 2026-11-22 has as many rows in Fabric `market.ct_depth` as distinct (eventSeq, timestamp) keys in `agg_dom`: acgmarkets 49208255/136 (13 days), 48449283/114 (2026-11-07 → 11-15, 9 days), 48664595/41 and /10026 (11-20 → 11-22); key-by-key on 48664595 2026-11-22: 0 missing either way. Kusto holds no 48449283/41 rows. 1 379 acgmarkets rows with epoch-zero stamps stay unmigrated (by design). New read-only mode `python -m tools.fabric_sink.ct_depth_history --verify-only`.
- **Price difference 48449283 vs 48664595** (QuestDB, 10 s buckets, last row per bucket): XAUUSD 1 842 buckets (2026-11-22 23:03 → 11-23 04:10) mid diff mean +0.002 bp, sd 0.28, p5/p95 −0.28/+0.31, |p99| 1.34, max 2.8 bp, 52 % identical; BTCUSD 8 116 buckets (11-22 05:30 → 11-23 04:10) mean +0.006 bp, sd 0.57, p5/p95 −1.10/+1.11, |p99| 2.07, max 8.8 bp. Median spreads identical (0.252 / 0.824 bp). 48449283 has 1.89x (XAUUSD) / 1.92x (BTCUSD) the depth events: the demo feed is a throttled copy of the same quotes (no duplicates).
- **Bots:** ax1m, ax5m, ax15m, ax30m, ax1h: `[signal] XAUUSD = 48449283/41, BTCUSD = 48449283/114`, `[data] source = "questdb"` (no KQL fallback: Kusto has nothing for 48449283 now, and `auto` would build bars from a partial window without flagging it when KQL returns no rows). `autotrade check` and read-only `data-check --verify` pass on all five (180/180 buckets, lag < 0.5 s). Orders, spots, stops stay on DEMO 48664595; the spread guard compares the DEMO quote with the median spread of the 48449283 bars (identical medians, so no behaviour change). Binance-sourced bots unchanged.
- **export_flat:** `deploy/axioma-flat.cron` adds `EXPORT_FLAT_SOURCE=questdb` and now also carries the `EXPORT_FLAT_FABRIC` / `FABRIC_*` lines the installed copy already had. QuestDB-built bars vs the Kusto-built SQLite rows: 0 of 3 880 cells differ (12 x 5m, 20 x 1m slots, both 48664595 streams). `webapp/symbols_manual.csv` adds 48449283/41 XAUUSD (was unnamed).
- **Webapp:** `WEBAPP_RAW_SOURCE=platform` (`depth_source.PlatformDepth`): every cTrader read (instrument list, series and analytics, book, ticks, tick gaps, activity, activity calendar, volume-at-price) from QuestDB ≤ 47 h and Fabric `market.ct_depth`, never Kusto; drop-in `deploy/axioma.service.d/raw-source.conf`.
- **Status page:** stream freshness from QuestDB `ct_depth` (with `ts_recv` lag) when the webapp runs `platform`; streams marked `retired` in `deploy/ctrader_streams.toml` show n/a; the `es_forwarder` consumer is no longer reported (it was DOWN with 764 k pending, never installed).
- **Bus:** `MD_CTRADER` no longer provisions the `es_forwarder` durable (delete the existing one by hand, OPERATIONS.md section 5).
- **Admin deploy page:** renders `source = "questdb"` for cTrader signals; streams marked `retired` (48664595/41, /10026) are never offered.
- **Not switched (follow-ups before deleting the Eventhouse):** research `leadlag/kusto.py`, `binance1m/cfd.py`, `strategy_factory/sources.py` (pinned to 48664595), `trade_warehouse` scorecard `--quotes kusto`, `webapp/build_vap.py`, `kql-check`, `check_p5`. The tick backfill keeps using `icmarketssc-48664595-XAUUSD.env` (env file kept).
- **Branch `chore/check-p5-skip-no-reference`:** recommended to drop (the P5 gate is moot).
- **Tests:** ctrader_autotrade, webapp, dataplane, admin_app, fabric_sink green except the known failures on main (2 `test_qdb_binance`, 2 `test_p9`, 4 webapp: 3 trades-report cron tests and the pyodbc one).

### P5 gate: streams without an agg_dom reference are listed, not compared
- `dataplane.check_p5` (default run, no flags) now asks Kusto which streams have `agg_dom` rows in the window. A `ct_depth` stream with none (bus-only collectors: the 48449283 account since 2026-11-22, `SINK=bus`) is printed as `no reference` with its row count and left out of the counts and keys comparison. It neither passes nor fails. A stream that has `agg_dom` rows but no `ct_depth` rows still fails. If no stream in the window has a reference, the result is FAIL (`reference`), so an empty comparison cannot pass.
- Live check (2026-11-23 03:02–04:02 UTC, default command): PASS; 48449283-114 (19,282 rows) and 48449283-41 (14,624 rows) listed as no reference; 48664595-10026 9,276 = 9,276 and 48664595-41 8,548 = 8,548, keys equal.
- Decision (owner, 2026-11-23): the gate uses this rule rather than a scoped `--streams` list. Caveat recorded in SYSTEM_MAP: after the cutover no stream has `agg_dom` rows, so this gate only works during the parallel run; the post-cutover check needs another reference.
- Tests: `dataplane/tests/test_check_p5.py` 11 pass (3 new: bus-only listed and not compared, explicitly requested bus-only fails, Kusto-only stream still fails).

## 2026-11-22

### Merged into main (2026-11-23 UTC)
- Merged `research/strategy-factory-1m`, `feat/strategy-artifacts` and `chore/docs-system-map` into `main`. The entries below that say "not merged" describe the branches before this merge. Post-merge owner steps: re-install `/usr/local/sbin/autotrade-ctl` from `ctrader_autotrade/ops/autotrade_ctl.py` and restart `axioma-admin` (`deploy/admin-app/INSTALL.md`); no bot restart needed. `feat/poc-family-deploy` is superseded and kept only as tag `archive/poc-family-deploy`.

### Data platform: P9 rollback copies dropped, P5 history complete, XAUUSD reopen
- **P9:** dropped the 17 `*_old` rollback tables at 21:3x UTC with `python -m dataplane.qdb_retention --drop-table` after a dry run of each: 9 `at_*_old` and 5 `bn_*_old` were covered by Fabric (Fabric row count ≥ QuestDB per hour; largest `bn_book_ticker_old` 58.6 M rows), 3 `dp_*_old` need no Fabric copy. `check_p9` (without `--allow-retired`): PASS.
- **P5:** loaded the 2026-11-21 pre-bus `agg_dom` rows into Fabric `market.ct_depth` (`ct_depth_history --since 2026-11-21 --days 1`): 172,116 rows, BTCUSD (48664595/10026) only because XAUUSD was closed, 0 mismatch. Fabric now holds `agg_dom` history 2026-11-05 to 11-21.
- **XAUUSD reopen:** first XAUUSD rows in QuestDB `ct_depth` at 23:02:00 UTC (48664595/41 and 48449283/41), not ~22:00 as expected.
- **Finding:** `check_p5 --hours 1` with the default "all streams" FAILS because the second account's streams (48449283, `SINK=bus`) have no `agg_dom` rows by design (55 bad minutes, 10,974 ct_depth-only keys on 48449283-114). Scoped to `--streams 48664595-10026,48664595-41` for 22:01–23:01: PASS (6,543 = 6,543 rows, keys equal; recv→Kusto lag p50 586 ms, p99 2.2 s).
- **XAUUSD after the reopen** (23:02–23:08, scoped check): PASS. XAUUSD 853 = 853 rows and BTCUSD 948 = 948, keys equal; XAUUSD recv→Kusto lag p50 774 ms, p99 2.7 s. The 48 h P5 gate clock starts at the 23:02 reopen.

### Strategy artifacts, phase B: artifact file, one catalog, parameter overrides on the deploy page (branch `feat/strategy-artifacts`, not merged)
- Owner direction: the strategy artifact is an output of the research pipeline, a monolith with its parameters baked in; the autotrade deployment stays as it is and can deploy an artifact with other parameters; the running bots stay deployable; the research outcome is shown in the catalog and the owner deploys at his own discretion (no "family" concept).
- New `strategy.toml` per strategy (format: `docs/STRATEGY_ARTIFACTS.md` "Artifact format"): `[artifact]` (name, origin `research` | `legacy`, run id, prereg hash, research grade and reason, signal feed hint, suggested traded symbol, bot gaps) plus the baked-in `[instance] timeframe`, `[strategy]` (the bot's role keys), `[risk]`, `[kill]`, `[data]` timing. Emitted by `research/strategy_factory` on every run (`deploy.artifact`, called by `catalog.write_card`); replaces `family_stub.toml` (deleted); the deploy-family wording is gone from the factory README, catalog docs and pages. `python -m research.strategy_factory artifacts` regenerates the derived files of every card from its card.json. The three existing artifacts were regenerated that way: card.json differs only in `deployability` (gap text), no result changed; each artifact's `[strategy]`, `[risk]`, `[kill]` equal the test fixtures `ctrader_autotrade/tests/fixtures/strategy_*.toml`.
- Bot-gap logic (`research/strategy_factory/deploy.py`) follows the new bot contract: roles, hold, z-window and the Parkinson stop are bot keys, not gaps. What remains: a role on a signal the bot cannot compute (the deploy preview then shows the bot's "cannot drive a role"), journal-only entries (informational; C11 for XAUUSDT, C05 for BTCUSDT and ETHUSDT: one gap each, was three), size C12 (events_z proxy). Gaps and grade never block a deploy; a test compares the signal tables with `roles.SIGNALS`.
- One catalog location, `research/strategy_catalog/<name>/strategy.toml`, for research and legacy artifacts (the loader reads `<name>/strategy.toml`; the factory's index still lists card folders only). The five `deploy/catalog/*.toml` templates moved there as origin `legacy` (grade "FORWARD TEST", provenance: 5-minute screen `research/output/screen`, 1-minute screen `docs/findings-1m-screen.md`, `ctrader_autotrade/DESIGN.md`), every parameter value unchanged. Rendering one with the same deploy choices gives a byte-identical config to the previous renderer (golden files `admin_app/tests/golden/`, two cases each, tested for all five).
- Deploy page (`/admin/catalog`, `/admin/deploy`, `ctrader_autotrade/ops/deploy_catalog.py`, `admin_app/deploy*.py`): lists all artifacts with origin, coloured research grade (linking to the research card) and bot gaps; flow, CSRF, single-use preview token, live-account refusal, free-name checks unchanged. The form adds a parameter section: every `[strategy]` / `[risk]` / `[kill]` key prefilled with the artifact's value (blank = keep); values are parsed by type, then the rendered config is loaded with the bot's own `config.load` (dummy credentials, no `[execution]`) and its errors are shown, as the helper's `autotrade check` would. Preview adds the table parameter / artifact value / deployed value (changed rows highlighted); the config header comment names the artifact (and the research grade, and each override); no new bot keys, `[instance]` metadata not used. Confirm rebuilds from the stored preview.
- Root helper `autotrade_ctl.check_staged`: `[strategy]` may hold only the known keys (the role keys included); mirrored from `SECTION_KEYS` and compared in a test. The installed copy `/usr/local/sbin/autotrade-ctl` must be re-installed after the merge (`deploy/admin-app/INSTALL.md`), then `axioma-admin` restarted.
- Tests: `admin_app/tests` 137 (new: artifact list with grade and gaps, override prefill, parse and loader errors, preview diff, staged overrides reach the bot loader, legacy byte identity, research artifacts vs fixtures), `research.strategy_factory.tests` 25, `research/tests` 59, `ctrader_autotrade/tests` as on main (2 `test_qdb_binance` failures pre-exist there).

### Strategy artifacts, phase A: the bot runs the 1-minute factory strategies (branch `feat/strategy-artifacts`, not merged)
- Owner direction: a strategy artifact is a research output with baked-in parameters, deployed at the owner's discretion with its own or different parameters; the running bots stay as they are. Phase A = the bot side; phase B (next worker) = the artifact file format, legacy artifacts for the five templates, overrides on the deploy page, using the contract in `docs/STRATEGY_ARTIFACTS.md` "Bot keys".
- New optional `[strategy]` keys (`ctrader_autotrade/autotrade/roles.py`): `direction`, `confirm`, `confirm_mode`, `zwindow_bars`, `hold_bars`, `journal`, `size`, `filter`, `filter_z`, `stop_sigma`. Unset = the pre-roles bot: same decisions, orders and journal rows; role columns / tables (journal schema 4: `signals.z_dir`, `z_confirm`, `roles_json`, table `position_exits`) are created only by an instance that sets a key, and `runs.config_json` leaves default role fields out. None of the eight running configs sets a key.
- Live signals: the timeframe's own poc / range keys as before; on 1m `reversal_1m`, `momentum_15m`, `momentum_60m`, `range_reversal_60m`, `vol_regime_shift` computed with `research/strategy_factory/features.build` on the bot's own bars (lazy import, sys.path restored); 17 factory keys the bot cannot compute (e.g. `poc_reversion_60m`: needs traded volume; `depth_imbalance_1pct`: needs the +-1 % bookDepth) are journal-only, recorded as null with the reason. Parity: equal to 1e-9 on synthetic bars with gaps and on real bot bars.
- Hold: `hold_bars` > 1 follows `strategy_factory/backtest.simulate` (rollover on a same-side signal = exit at now + hold, flip on an opposite one, time exit when due; a gated bar never rolls over); the scheduled exit is journalled at the fill and every rollover, and a restart adopts the position with it. `stop_sigma = "parkinson"` uses the factory's sigma_bar.
- Finding (input differences, 2026-11-21 14:00-24:00 UTC, 600 bars per symbol, `ops/role_parity.py`): the bot's mid close is within 0.35 bp of the kline trade close; reversal_1m z correlates 0.9999+ with the klines'; range_reversal_60m z only 0.84 (XAUUSDT) / 0.98 (BTCUSDT) / 0.99 (ETHUSDT) because six 10 s mids span about 70 % of the trade high-low. Per-bar entries of the catalog strategies: BTCUSDT 11/11 and ETHUSDT 10/10 identical, XAUUSDT (direction range_reversal_60m, entry_z 1.0) 105 of 157 (0.67), never the opposite side.
- Finding (existing code, not changed): after a one-bar rollover the order manager re-arms its exit backstop with a delay in ms where seconds are expected (`execution.py` HOLD branch), so on the running bots that backstop fires about 1000 times too late after any rollover; the strategy's own per-bar exit is unaffected. The multi-bar path uses seconds.
- The three catalog strategies rendered as test configs (`ctrader_autotrade/tests/fixtures/strategy_*.toml`, 1m, questdb_binance XAUUSD <- XAUUSDT, BTCUSD <- BTCUSDT, ETHUSD <- ETHUSDT); `autotrade check` passes on each. Tests: 70 new cases in `test_roles.py`, `test_roles_parity.py`, `test_roles_e2e.py`; suite 600 passed, the 2 known `test_qdb_binance` failures unchanged (sim-broker e2e: hold 15, rollover, flip, confirm gating).

### Research catalog visible in the admin app, read-only (branch `research/strategy-factory-1m`)
- New `admin_app/research_pages.py` and two login-protected GET routes in `admin_app/app.py`: `/admin/research` (table of index.json: grade colour, primary cost path, test trades and net bp, top 3 with roles, bot gaps) and `/admin/research/<name>` (run, data window, pre-registration hash, verdict, bot gaps, top 3, parameters, backtest incl. 90% CI for both cost paths, 20 hypotheses, unknown keys as JSON, family_stub.toml). Dashboard links to it. No write route, no deploy button; deployment still goes through the family registry / deploy page.
- `<name>` must match the folder pattern and resolve inside the catalog dir (config key `research_dir`, default `research/strategy_catalog`), else 404. Additive: `deploy*.py` untouched so `feat/poc-family-deploy` merges cleanly. Tests: `admin_app/tests/test_research.py`.

### 1-minute strategy factory, phase 2: three real runs, all NOT DEPLOYABLE (branch `research/strategy-factory-1m`)
- Runs under lock sf1m-v1.1 (sha256 83e3f7e2e91b, verified by each run), one run per symbol, no reruns, no code changes. 233 s to 262 s each; the catalog index is rebuilt from the card folders, so the two concurrent runs could not lose a card.
- XAUUSDT-rng60-rev1: direction C04 range_reversal_60m (h 15), confirm C01 reversal_1m, journal C11. entry_z 1.0. Test, CFD path: 3161 trades, gross +0.55 / net -1.16 bp per trade (90% lower bound -1.43); validation net -1.03. NOT DEPLOYABLE.
- BTCUSDT-rev1-rng60: direction C01 reversal_1m (h 15), confirm C04, journal C05. entry_z 2.5. Test, CFD path: 1304 trades, gross +1.10 / net -0.33 bp (lower bound -1.00); validation net -1.16. NOT DEPLOYABLE.
- ETHUSDT-rev1-rng60: direction C01, confirm C04, journal C05. entry_z 2.5. Test, Binance path (primary): 1295 trades, gross +1.37 / net -8.11 bp (lower bound -8.86); CFD path -17.68 bp. NOT DEPLOYABLE.
- Finding: the block IC (0.09 to 0.33 for the reversal / range / POC family, same sign in discovery, validation and test) is large, but the gross edge of the 15-bar trade is only +0.3 to +1.4 bp, below any cost path. IC significance does not translate into a tradable edge at 1 minute. Collector (L01-L03) and BTCUSDT X01/X02 hypotheses stayed insufficient_sample.
- Catalog entries: `research/strategy_catalog/{XAUUSDT-rng60-rev1,BTCUSDT-rev1-rng60,ETHUSDT-rev1-rng60}`.

### 1-minute strategy factory, phase 1: pre-registration, framework, data inventory (branch `research/strategy-factory-1m`)
- Owner request: per symbol (XAUUSDT, ETHUSDT, BTCUSDT) 20 hypotheses on 1-minute bars, top 3, a strategy named `SYMBOL-strat-name`, a catalog visible to the deployment side.
- Pre-registration committed before any outcome: `research/strategy_factory/registry.py` + `PREREGISTRATION.md`, lock `prereg.lock` (sf1m-v1, then amendment sf1m-v1.1 at 18:30 UTC before any run: the forward window from 2026-11-20 is sealed for the archive and CFD-tick tiers and the backtest only, because the collector tiers exist only there). 15 shared core hypotheses, 3 collector L1/L2, 2 symbol-specific (cTrader cross-venue for XAUUSDT / BTCUSDT, BTC cross-asset for ETHUSDT).
- Protocol: fixed split discovery 2025-12-11..2026-07-31 / validation 08-02..09-30 / test 10-02..11-19; minimum 40/15/15 valid days (70 on their own split for late tiers); partial block IC with day clusters + HAC; Simes + BH q 0.10; validation veto; best direction survivor first; NO EDGE rule; roles direction / confirm / filter / size; costs Binance taker 4.5 bp per side and icmarketssc CFD (XAUUSD from ct_tick, BTCUSD 0.84 bp, ETHUSD 17.6 bp from the journals).
- Framework `research/strategy_factory/` (reuses binance_wide.archive / stats, common.fabric, binance5m.bars), CLI `python -m research.strategy_factory run --symbol S [--dry-run]`, 22 tests on synthetic data; empty catalog `research/strategy_catalog/INDEX.md`. Dry runs on one day for each symbol: machinery only, no IC computed.
- Data finding: collector L1/L2 history is 1-2 days (Fabric `market.bn_*` from 2026-11-20/21) and the BTCUSD CFD depth about 2.5 days, so L01-L03 and BTCUSDT X01/X02 are refused until about 2027-01-30. Archive history (klines, index, premium, bookDepth, metrics) and XAUUSD ct_tick cover 2025-12-11..2026-11-19. ETHUSDT has no cTrader stream; ETHUSD costs about 17.6 bp per round trip in the journals. Details: `docs/STRATEGY_FACTORY_DATA.md`.
- SYSTEM_MAP: added ax15m-bn (deployed 11:44 via the admin page, Binance XAUUSDT -> XAUUSD, 15m) and the 48449283 collectors, which were running but not listed.

### Strategy catalog and deploy page; per-account tokens live
- Per-account token store migrated (07:35 UTC): `/etc/axioma/tokens/accounts/48664595.json` (demo, login 10112539) and `48449283.json` (live, login 6176637). The account-listing call worked against the real cTrader server. One daily `token-refresh-accounts.timer` replaces the two per-consumer timers (disabled).
- All seven bots now run the stop-mode code. The last one, ax1m-bn, was restarted flat at 07:59:22 UTC.
- Merged `feat/catalog-deploy`. Autotrade `[execution] account = "<id>"` takes the account and its token pair from the account store (the app credentials still come from `.env`). Before calling the refresh endpoint, the bot re-reads the file under its lock, so it never fights the daily timer. Existing configs have no `[execution]` table and are unchanged.
- **Live trading is not supported by the bot** (demo-only handshake; DemoBroker sends only on a verified demo account). A live account is refused as an execution account, but can still be a signal source.
- Admin `/admin/catalog` lists strategy templates (`deploy/catalog/*.toml`). `/admin/deploy` builds an instance: name, execution account, symbols, and a signal source per symbol (Binance, or a collected cTrader stream). It shows a TOML preview, then on confirmation the helper action `deploy` validates the config (`autotrade check`), writes the config and unit, runs `probe --require-symbols`, and rolls back if that fails. Then it enables and starts the bot.
- Installed: helper re-installed, `ctrader_autotrade/staging` (axioma, 0750), `axioma-admin` restarted. Tests: admin 113 pass; autotrade 530 passed, with the 2 known failures.

### Instance controls installed (admin page)
- Installed with owner approval: `/usr/local/sbin/autotrade-ctl` (root copy of `ctrader_autotrade/ops/autotrade_ctl.py`), `/etc/sudoers.d/axioma-autotrade-ctl` (one line, user axioma may run only that helper), `/root/axioma-archive` (0700), `axioma-admin.service` (NoNewPrivileges removed for sudo; ReadWritePaths for the helper; gunicorn timeout 90 s), nginx `proxy_read_timeout 90s`. Smoke test `delete-check ax1h` refused as expected (running).
- Restarted flat bots onto the stop-mode code: ax1m 07:27:45, ax30m 07:28:14, ax1h 07:28:41 UTC (journals showed IDLE for every symbol). ax5m, ax15m, ax5m-bn and ax1m-bn had open positions: a watcher (`restart_when_flat.sh`) restarts each one once flat, up to 48 h.
- Decision left open: a stopped bot stays enabled and starts again at reboot (current behaviour kept).
- The XAUUSD warm-up error at weekend open is the known market-closed behaviour, not a fault.

### cTrader collector moved into this repo
- The collector no longer runs from `/root/data-mining-project`. Its code is in `ctrader_collector/` (`collector/`, the vendored `ctrader_open_api` package, 2 tests that need no broker). `deploy/ctrader-collector@.service` now points at it. Live units switched at 05:49 to 05:51 UTC, one at a time: demo XAUUSD, demo BTCUSD, live BTCUSD, live XAUUSD. Each re-subscribed; data flowing for both accounts.
- The autotrade venv now imports `ctrader_open_api` from `ctrader_collector/collector` (previously a `.pth` file pointing at the data-mining repo; the copy is byte-identical). Running bots keep the library they loaded and pick up the copy on their next restart.
- Still referencing the data-mining repo: `tools/ctrader_backfill/_vendor.py` (VENDOR_SRC default) and several docs. The data-mining repo is no longer needed to run the collectors.

### Status page shows traded symbols and signal sources
- Each autotrader card on `/status` now lists the traded symbols and each symbol's signal source (for example `BTCUSD <- Binance BTCUSDT; ETHUSD <- Binance ETHUSDT`), read from the instance config. `ax5m-bn` and `ax1m-bn` show both symbols. Merged; `axioma` restarted.
- Not added: a token-expiry check. The web app runs as user `axioma` and cannot read the root-only env files that hold the token timing; it needs a readable, non-secret timing file first.

### ETHUSD on the Binance-signal bots; signal and execution decoupled
- Merged `feat/bn-multi-symbol` (multi-symbol Binance signals and the `[signal]` table, so signal data is independent of the trading account). Full suite: 505 passed, 1 skipped.
- `ax5m-bn` and `ax1m-bn` now trade BTCUSD and ETHUSD on the `.env` demo account. Signals: BTCUSDT and ETHUSDT from QuestDB. Probe: ETHUSD resolves (id 10029). Data check: 180 of 180 buckets per symbol, no gaps. ETHUSD spread is about 17.9 bp against 0.85 bp for BTCUSD, so the spread guard will matter.
- Restarted both flat at 05:30 UTC, with warm-up complete and both symbols subscribed.
- Still open: cron report lines for `ax1m-bn` (owner install); the cTrader ETH symbol is not collected, which is fine because signals are Binance.

### Access token timing recorded
- Owner added `obtained_at_epoch=1793620496` (2026-11-02 11:54:56 UTC) beside `access_token_expires_in=2628000` in `ctrader_autotrade/.env` and both live collector env files. The access token is therefore expected to expire around 2026-12-02 21:54 UTC. The values are not recorded here.

### Access token expiry recorded
- Owner added `access_token_expires_in=2628000` (seconds, about 30.4 days) to `ctrader_autotrade/.env` and to both live collector env files. Stored only; no code reads it yet. Use it to schedule a refresh before the token expires.

### Refresh token for the live collectors
- Owner added `refresh_token` to `ctrader_autotrade/.env` (name matches the autotrade config). Copied the same line into `/etc/ctrader-collector/icmarketssc-48449283-{BTCUSD,XAUUSD}.env` (mode 0600). The collector does not read it yet; the units were not restarted. Values are not recorded here.
- Owner decision: the live collectors stay alongside the demo ones; the webapp filter to account 48449283 is deferred.

### Live cTrader collectors for account 48449283 (alongside the demo ones)
- Owner: add the live account 48449283 (icmarketssc) with the same access token and host live. Two units added: `ctrader-collector@icmarketssc-48449283-BTCUSD` (started 05:20:42 UTC) and `ctrader-collector@icmarketssc-48449283-XAUUSD` (05:21:23 UTC), SINK=bus, env in `/etc/ctrader-collector/icmarketssc-48449283-*.env` (mode 0600, copied from the demo env with account, host, sink and symbol changed). Application and account auth succeeded; BTCUSD resolves to symbol id 114 and writes to `ct_depth` (about 136 rows a minute). XAUUSD is id 41 and waits for the market to reopen. The demo collectors and the bots are unchanged. Open: the collector has no refresh-token support (the access token expires), and heartbeat timeouts are logged every 10 s while data still flows.

### ax1m-bn deployed (1-minute, Binance BTCUSDT signal)
- Owner asked for the 1-minute Binance-signal instance. `config.1m-bn.toml` (strategy and risk as ax1m, BTCUSD only, `source = questdb_binance`, `binance_symbol = BTCUSDT`), unit `ctrader-autotrade-1m-bn` (installed to `/etc/systemd/system`, enabled, started 2026-11-22 04:52:26 UTC; handshake, exposure check and warm-up OK). `data-check`: 180/180 buckets, 0 gaps, 20 h history. `probe` OK. Label and clientOrderId `ax1m-bn`; state `state/ax1m-bn`. Merged; `deploy/` updated with the report-cron lines for `ax1m-bn`.
- NOT done: the two `/etc/cron.d` installs (`axioma-trades-report`, `axioma-trades-live`) were blocked by the session permission guard, so the instance's daily report and live analytics are missing until the owner runs the install commands (SYSTEM_MAP section 8). Its warm-up log says "KQL buckets" (a generic label; the data is QuestDB).
- Expected P&L is negative per the ax1m research holdout (taker net -0.84 bp/trade). It is a forward test.

### Terminal lists only icmarketssc for cTrader
- Owner: filter the webapp symbols to the icmarketssc broker. `/api/symbols` and `/api/asset-classes` now list only the `icmarketssc` cTrader rows (the other brokers stay in the collector and the catalogue). The Binance venue is unchanged. Merged; `axioma` restarted. Four pre-existing test failures are unchanged.

### Usage-window health check (04:30 UTC)
- All units active: 6 bots, 4 Binance collectors (BTCUSDT, ETHUSDT, XAUUSDT, XAUTUSDT; XAGUSDT and PAXGUSDT stopped by owner), 2 cTrader collectors, nats, questdb, writer, shipper, retention timer, axioma. No refusals or errors in the last 24 h for retention or the shipper; the shipper's last_seq is advancing about 70k messages a minute.
- Visibility: writer p99 255 ms over 30 min (gate 500). check_p5 (cTrader ct_depth vs agg_dom, 1 h): PASS, counts and keys OK, 0 bad minutes.
- ax5m-bn: running since 2026-11-21 09:13 UTC, 17 trades, all closed; the only entry_blocked events are warmup_after_open at the Sunday open (22:50 to 23:00 UTC).
- P6 parity: the `data_parity` rows live in each bot's journal, not in QuestDB. Totals: 0 differ across all instances (equal and empty only); the last rows are from before each bot moved to QuestDB, which is expected because shadow mode ended at the switch.
- Finding: the retention unit's description in `deploy/` reads 47-48 h, but the description on the host is stale and mentions 23-24 h. Harmless; re-install the unit file to align it.
- ax1h transition time recorded in `docs/DATA_SOURCE_TRANSITIONS.md` (04:20:28 UTC). All five cTrader bots now read QuestDB.

### Binance 5-minute hypothesis screen built (not yet runnable)
- Owner asked for a 5-minute research screen on the collected Binance data. Built `research/binance5m/` (bars from QuestDB and Fabric, real-trade features, 21 pre-registered hypotheses committed first in cbd391f) and `research/run_screen_binance5m.py`, reusing `pipeline/screen.py`. Power rule: 10 full UTC days per symbol; today BTCUSDT and ETHUSDT have 0, so a real run refuses and writes only `UNDERPOWERED.md`; earliest valid run 2026-12-02 00:00 UTC. `--smoke` proves the pipeline on current data (not evidence). Costs: Binance taker 4.5 bp each way; ax5m-bn CFD 0.91 bp round trip (indicative, basis about +14 bp). Tests: 17 new, existing research suites unchanged. Known limits: thin holdout at 10 days, BTC/ETH and XAU/XAUT are two streams not four, no L5 before 2026-11-21 13:15. Stub `docs/findings-bn5m-screen.md`.

### Bots restarted onto QuestDB
- ax1m, ax5m, ax15m and ax30m restarted at 02:12:53 to 02:12:56 UTC on `source = "auto"` (each was flat first); ax1h was not flat within the helper's 90 min and is restarted separately when flat. Timestamps in `docs/DATA_SOURCE_TRANSITIONS.md`. XAUUSD warm-up retries until the market reopens (about 22:00 UTC).

### Migration plan written
- Owner: this workstation is a prototype; plan a smooth transition. `docs/MIGRATION_PLAN.md`: phases (prepare, make the prototype reproducible from git, shadow run on the new host, per-bot cutover in the weekend window, DNS and cron, soak and decommission), six owner decisions (target, region, demo vs live, secrets, access, order), backups, monitoring, risks. Findings behind it: host-only config not in git (env files, systemd drop-ins, docker run lines, QuestDB config, nginx, certificate), an unpushed `data-mining-project` merge, Fabric trial ends about 2027-01-16. Nothing executed.

### Binance large-trade impact uses real trades
- Owner asked to convert it. For Binance, a burst is now a 10 s bucket in the top 5% by traded quantity (`bn_agg_trade`), signed by net aggressor side; the impact curve (mid before the bucket vs 10 s..N later) is unchanged. cTrader keeps the event-count proxy. Live check on BTCUSDT 4 h: 73 bursts, mean impact +4.0 bp at 10 s, +2.8 bp at 60 s, +0.7 bp at 180 s. The threshold ranks only buckets that had trades (idle buckets excluded). Branch `feat/binance-trade-impact`.

### Binance order-flow imbalance uses real data everywhere
- Owner: Binance's more complete data should not use the proxy. Review: the order-flow card already used aggTrade aggressor-signed quantity for Binance; the headline `flow` tile still used the client tick rule and the book imbalance was top-of-book only. Now the tile shows the trades-basis imbalance on Binance (cTrader keeps the tick rule, labelled as proxy), and `book_imbalance` is the 5-level depth imbalance from `bn_book_l5` (one bounded QuestDB query, 90 buckets, fallback to top-of-book with `book_levels` 1; QuestDB part of the window only). Open: the large-trade-impact card still defines bursts from book-ticker event counts; aggTrade quantity could replace that. Branch `feat/binance-ofi-real`.

### Near-real-time trades analytics
- Owner asked for real-time or near-real-time analytics that is simple and cheap. `autotrade trades-report --today` already writes the current UTC day as a partial report from the journal (read-only, about 1 s of CPU, no credentials), so the change is a cron every 2 minutes per instance (`deploy/axioma-trades-live.cron`, flock-guarded, one log with weekly rotation) and the analytics page re-reading `/api/analytics` every minute while visible. The nightly job still writes the final day. The install into `/etc/cron.d` was declined by the session guard, so it is an owner step (open item in SYSTEM_MAP section 8). Merged branch `feat/trades-live`.

### Trades analytics shows the broker
- Owner asked for the broker/exchange of the traded instrument per instance. Reports now carry `venue` ("cTrader demo") and `broker` (from the newest real run's journalled broker, currently `icmarketssc`); the cards and day header show "Trades: XAUUSD · BTCUSD @ icmarketssc (cTrader demo)". ax5m-bn has no connected run yet, so it shows the venue only until its first trade run; its signal data venue (Binance) is the existing `data_symbols` note. Reports regenerated for all six instances; branch `feat/analytics-broker`.

### Trades analytics shows each instance's symbols
- Owner asked which symbols each auto-trade instance trades. Instance cards and the day-view header now list them (ax5m-bn also notes its BTCUSD signal data comes from Binance BTCUSDT). `autotrade trades-report` writes `symbols` (and `data_symbols`) into the index and day reports; `/api/analytics` falls back to reading `ctrader_autotrade/config*.toml` for reports written earlier (`symbols_source` = `report` or `config`). Merged 4f8b261; `axioma` restarted. Not yet viewed in a browser (no working Chromium libs in the worker); API output checked.

### Operations runbook
- Owner asked for instructions to add symbols to the Binance and cTrader collectors, switch a bot off and change a bot's symbol. Written as `docs/OPERATIONS.md` from the live unit and config files.

### Terminal selectors are real dropdowns
- Owner: "fix the selector". The instrument and asset-class controls were click-to-cycle boxes with a chevron; with 10 instruments and same-named BTCUSD/XAUUSD rows on different brokers they were unusable. Now listbox dropdowns (`terminal/src/sections/Dropdown.tsx`): grouped cTrader / Binance USD-M, broker · account shown, stale (> 7 d) and historical entries dimmed, keyboard support (arrows, Home/End, Enter, Escape, type-ahead). `MarketActions` has `selectSymbol`/`selectAssetClass` instead of `cycle*`. Verified with a headless browser against mocked data (open, pick, keyboard, Escape, class filter); `tsc` and `pnpm build` clean. Limits: no search box; the popover closes on scroll or resize.

### QuestDB keeps 48 h; Binance venue in the webapp
- **Owner: "Increase the holding duration of QuestDB to 48 hours… if everything is all set, you can retire eventhouse."** At 23:55 UTC the 20 hot tables were set to `TTL 47 HOURS` and the backstop timer paused; `feat/qdb-48h` (one source of truth `dataplane/p9.py` `QDB_RETENTION_HOURS = 48`; backstop keep 47 h; `check_p9` < 48 h; trade_warehouse QuestDB horizon 48 h; webapp horizon 47 h; research `AUTO_FABRIC_AGE` 44 h; bot `questdb` source accepts warm-ups ≤ 46 h, so ax1h's 34 h fits) merged at 00:07, writer and webapp restarted, timer re-enabled; bots restart when flat. QuestDB had already evicted hours older than 23 h; they are in Fabric, and QuestDB refills to 48 h by ≈ 2026-11-23.
- Eventhouse retirement added to the 2026-11-24 gate review as a checklist; the irreversible deletion of the Fabric items waits for an owner OK.
- **Binance in the webapp** (`feat/webapp-binance`, merged): Binance USD-M is a second venue in `/api/symbols` and the terminal (BTCUSDT, ETHUSDT, XAUUSDT, XAUTUSDT; XAG/PAXG historical). All panels work on Binance data (`webapp/binance_source.py`: series/kpis/spread/vol/acf/impact/tick-gaps/activity from `bn_book_ticker`, book from `bn_book_l5`, ticks, order flow and volume-at-price from `bn_agg_trade` with real aggressor side), QuestDB for recent data and Fabric for older ranges. New `/api/compare` cross-venue basis panel (both mids, basis bp, funding). Live: BTCUSDT 240 min series 0.2 s; BTC basis mean +16.5 bp (std 1.0); XAU basis +21 bp vs Friday's cTrader session; verified as the `axioma` user with Fabric (`X-Binance-Source: questdb+fabric`). Backend 144/148 (4 known failures), frontend tsc + vite build clean.

## 2026-11-21

### XAGUSDT and PAXGUSDT collection stopped
- Owner: not needed. `binance-collector@XAGUSDT` and `@PAXGUSDT` stopped and disabled at 23:40 UTC (`/etc/binance-collector/*.env` kept). Their rows already in Fabric `market.bn_*` stay; QuestDB copies age out within 23 h.
- Measured collector cost (5.3 h since the 18:13 restarts): BTCUSDT ≈ 13 % of one core, ETHUSDT ≈ 14 %, XAUUSDT ≈ 7 %, XAUTUSDT ≈ 1.4 %, 45–62 MB RSS each, ≈ 0.35 core in total. The collectors are not the host's bottleneck (QuestDB, the writer and the shipper are).

### P9 done: QuestDB is a 24 h hot store; P10 decided (keep Eventhouse)
- Owner chose "drop strays, run P9". The 3 stray `_p9new` tables were dropped. The legacy replay finished first: 1,130,858 messages, 32.8 M rows, so BTCUSDT raw depth 09:35–13:14 is in Fabric.
- Step 1 (read-only) all PASS: `check_p4 --hours 30` (6 bn tables, every hour equal, e.g. bn_book_ticker 56,972,325 rows); `check_p9 --checks coverage,readers,writers` (every table incl. at_* covered); `fabric_sink verify` ct_tick 202,266,058 = 202,266,058; every drop-table dry run "covered".
- Step 2: 6 writer tables copied live, then swapped in one writer stop of 10 s (20:50:24–20:50:34, while ax5m-bn was flat); dp_visibility and dp_writer_event recreated; 9 at_* tables recreated under the cron lock. All are HOUR TTL 23 WAL.
- Step 3: `dataplane-qdb-retention.timer` enabled (every 10 min); first run had nothing to drop.
- Step 4: dropped the `_v2` shadows and legacy `bn_book_l2`, `bn_depth_update` (≈ 80 M rows), each after a Fabric coverage check. The `*_old` rollback copies stay until 2026-11-22.
- Step 5: dropped QuestDB `ct_tick` (202,266,058 rows) and `ct_backfill_log` after a fresh verify; the backfill now writes Fabric only.
- Step 6: `check_p9` PASS at 23:22. Status page `RETENTION_ENFORCED = True`.
- A usage-limit pause ≈ 20:50–23:20 UTC came between steps 2a and 2b; services ran normally through it.
- **P10:** per D4 the Eventhouse stays (KQL bots, warm-up, `auto` fallback); revisit after 30 days of `market.ct_depth` vs `agg_dom`.

### Data platform: P5 parallel run, P6 shadow, P8 live, P9 built and rehearsed
- **P5** merged in both repos (data-mining-project `feat/bus-sink` 74b023c). qdb-writer consumes MD_CTRADER (`ct_depth`, `ct_spot`, HOUR TTL 23). Collectors `SINK=both` at 18:19 (BTCUSD first, then XAUUSD; env backups in `/root/axioma-premerge-backup-20261120/`). Event Hub bodies unchanged except the additive `ts_recv` (Kusto drops unknown fields, as it already does for `valid`). Shipper got `SHIP_STREAMS=MD_BINANCE,OPS,MD_CTRADER`. agg_dom history 2026-11-05…11-20 loaded into Fabric `market.ct_depth`: 16 days, ≈ 6 M rows, 0 mismatch. Finding: pre-2026-11-20 history reuses `eventSeq` (acgmarkets 136: 465,756; icmarkets 114: 741,176), so the `ct_depth` PK is `(account, symbol_id, ts, event_seq)`.
- **P6** merged: bots can read QuestDB `ct_depth` (`source = questdb|auto`, KQL fallback, `auto` warms up from KQL beyond 23 h). Shadow parity enabled on the five cTrader instances; live BTCUSD parity 149/149 buckets equal. ax1h cannot use `source = questdb` (34 h warm-up), only `auto`.
- **P8** merged: status page sections for the bus, writer, collectors, shipper, retention, Fabric; `axioma.service.d/fabric.conf` drop-in.
- **P9** merged (no production change yet): backstop, recreate and gate tools; new tables are created in the P9 shape; trade_warehouse sends QuestDB only 24 h and the scorecard reads Fabric; `fabric_sink load` no longer shrinks Fabric. Rehearsed in a scratch `questdb:10.1.0` container: copy with a live writer, a guarded swap that refuses while counts move, rollback, backstop and drop-table all behaved. Bugs fixed: `qdb_recreate` ignored `QUESTDB_HTTP` (the rehearsal's copy step therefore ran against production and left 3 `_p9new` staging tables there, which the permission guard stopped the worker from dropping; they await the owner), and the at_* lock was hard-wired. A trade_warehouse test that wrote to production QuestDB is now opt-in (`AT_LIVE_QDB_TEST=1`).
- Legacy depth/L2 replay into Fabric reached ≈ 1.06 M of 1.13 M messages (≈ 29.9 M rows) by 18:58.

### Data platform: P3 cut over; P4, P7a–d live; legacy replay; usage-limit pause
- **Owner: "complete all phases in this session".** Gates that need days of data (P4 3 days, P5 48 h, P6 3 trading days, P9 one week, P10 30 days) are checked on the data available now; time-based re-checks are scheduled.
- **P4 Fabric shipper** deployed at 13:56 (`dataplane-fabric-shipper`). It shipped the 16.9 M-message backlog at ≈ 200 k msgs/min. It first skipped the legacy `binance.depth_update`/`book_l2` messages, which are the only copy of BTCUSDT raw depth 09:35–13:14 and of all depth 13:00–13:15. Fixed (`fix/ship-legacy-types`, merged) with a one-off `dataplane.tools.replay_legacy`. The first replay died when its ephemeral consumer expired during a long Fabric copy (60 s inactive threshold, now 30 min); the rerun started 18:12. `dataplane status` crash on `first_ts` fixed.
- **P7d** merged: export_flat dual sink live in cron (fixed a Fabric bind-type error and a config fallback, since the job runs as `axioma` and cannot read `.env`). **P7a/P7b** merged: trade_warehouse dual-writes Fabric, scorecard cron switched to `--source fabric` (W47 identical from both sources), backfill writes Fabric (7-day re-run: 0 new rows). **P7c** merged: 49/49 loader windows identical; D10 frozen extract written.
- **CPU contention 14:00–14:15:** shipper catch-up plus two worker dry runs drove load to 27 and the qdb-writer fell 35 k messages behind (visibility 12 s). The writer got a `Nice=0` drop-in and the shipper `Nice=19`; visibility returned to ≈ 150 ms.
- **Usage-limit pause ≈ 14:40–17:50 UTC** stopped the P5 worker; resumed at 18:12.
- **P3 gate passed** on 17:52–18:11 (counts and keys equal on 6 tables, p99 320 ms, 0 gaps; restart tests at 13:48 lost nothing). Earlier windows failed only on visibility under contention (p99 522 ms, 5.6 s, 867 ms). **Cut over at 18:13:** writer `TABLE_SUFFIX=` → `bn_*`, `bn_collector_event` given DEDUP keys, collectors `SINK=bus` one at a time (env backups in `/root/axioma-premerge-backup-20261120/`). ax5m-bn kept reading QuestDB through the switch and entered a trade.
- **ax5m-bn vs ax5m (BTCUSD, 49 slots, last 4 h):** corr z_poc −0.39, poc_dist_240 +0.77, realised_vol_pct +0.99, events_z +0.45; entry signals agree on 63 % of slots (cTrader 26 entries, Binance 34, never opposite sides); median basis +13.8 bp; vol ratio Binance/cTrader 0.92. The KQL BTCUSD feed had gaps (outage 09:20–11:20, 13:25 8 min, 14:36–14:40), which distort the cTrader z-window; ax5m still shows `kql_gap` until about 18:40.
- ax5m-bn traded: 4 round trips 14:00–18:05 (all BUY), journal orders all labelled `ax5m-bn-…`; ax5m's journal holds none of them. Broker recovered from the 08:41 outage; no exit code 2/3 since the 09:13 restarts.

### Commit batching deployed; BTC CPU cap lifted; ETHUSDT added
- **Deployed** `feat/qdb-commit-batching` (merge 6753133) at 13:36 UTC: writer restarted, then the collectors one at a time.
- `binance-collector@BTCUSDT` got a `CPUQuota=150%` drop-in (was 50 %). The diagnosis showed its bus publisher fell 230 k messages behind in BTC bursts, which caused the 2-minute visibility stalls at 11:32, 12:35 and 13:07.
- **Result:** QuestDB commits fell from ≈ 12 k to ≈ 2.7 k a minute; QuestDB CPU from ≈ 6 to ≈ 4 cores; load from ≈ 20 to ≈ 14; CPU pressure from 78 % to ≈ 38 %. Writer visibility is 20–225 ms in steady state, and the BTC publisher buffer stays at 0.
- **ETHUSDT added** at 13:43 UTC (owner: "if the compute is not an issue, please add ETH"). Same shape (top 5 levels + trades, plus book ticker and mark price), `SINK=both`, and a 150 % CPU drop-in like BTC. Rows arrive in both direct and `_v2` tables. With ETH, load is ≈ 12.5, QuestDB ≈ 4.2 cores and CPU pressure ≈ 45 %.

### QuestDB commit batching and a pipelined bus publisher 
- **Diagnosis:** QuestDB CPU goes to rewriting O3/dedup partitions for ~200 tiny WAL commits/s. The qdb-writer POSTed one ILP request per table per fetch (~90 POSTs/s, `bn_book_ticker_v2` alone ~81/s); the collectors' direct sink flushed every 0.25 s; the collector publisher did stop-and-wait batches of 1000, so during a BTC burst (120 k msgs/min) acks lagged ~13 s and the buffer reached 230 k (the 2-minute visibility stalls).
- **qdb-writer:** the consumer now collects fetches for `QDB_LINGER_MS` (default 150) or until `QDB_BATCH_ROWS` messages (default 20 000, capped at 15 000 so it stays under `max_ack_pending` 20 000); the sink sorts each table by `ts` and sends one request per table; messages are acked only after all POSTs succeeded, a failure naks them all (at-least-once, dedup keys make replays idempotent). New `commits.<table>` counters; `visible_ms` now includes the linger. Expected: ~90 -> ~25-35 commits/s (about 7/s per active table).
- **Collector direct sink:** `FLUSH_INTERVAL_S` (default now 1.0, was 0.25) and `FLUSH_ROWS` (5000) are env-configurable; rows are sorted by (table, ts) before sending.
- **Publisher:** `BUS_INFLIGHT_BATCHES` (default 4) batches await acks at once. Publishing stays strictly ordered (one drain task); after a failure no new batch starts, the in-flight ones settle and all failed messages return to the buffer front in pseq order. A retry can still arrive after later messages (shows as `gap` then `late`, within the writer's 30 s grace); buffer limits unchanged.

### Fabric research dump done (P1); Binance L5 deployed
- **P1 done:** `tools/fabric_sink` loaded all research data into Fabric SQL `axioma-research`: 34 tables, ≈ 405 M rows (ct_tick 202 M, archive aggtrades 109 M, bn_* 64 M, klines 14.6 M, bookdepth 11.2 M, rest small), ≈ 16 GB, cutoff 2026-11-21 13:00 UTC. `verify` (count, min/max time and a column sum per day) is OK on every table. The 12 columnstore tables were rebuilt as PK rowstore (≈ 78 min, inside Fabric), and all tables show is_replicated = 1. Load: `bulkcopy_arrow` at ≈ 75k rows/s per connection into PK rowstore, 2 workers.
- **Review fix before merge:** the loader reloaded any slice whose source count had changed, so once QuestDB TTL evicted part of a day, the next load would have deleted those rows from Fabric. A slice is now reloaded only when the source has grown. `bn_book_l5` was added to the catalog.
- Known: `archive.kusto_agg_dom_icmarketssc_41` is empty (the only source file was empty); varchar columns were widened to 256 after a 70-char client order id; Fabric 40197 and link errors were retried automatically.
- **Binance L5 deployed** at 13:14:52 UTC (merge 640df87): all 5 collectors and the qdb-writer restarted; `bn_book_l5` and `bn_book_l5_v2` get rows for every symbol, and `bn_depth_update` and `bn_book_l2` get none. The `QDB_SKIP` lines were removed from `/etc/binance-collector/BTCUSDT.env` and `/etc/dataplane/qdb-writer.env`.

### Binance market data shrunk to top 5 levels + trades (branch `feat/binance-l5`)
- Owner request to save memory, disk and CPU (QuestDB ≈ 6 of 8 cores, mostly WAL + DEDUP apply). Applies to every collected symbol, XAUUSDT included (also BTCUSDT, PAXGUSDT, XAGUSDT, XAUTUSDT); no per-symbol exceptions.
- `bn_depth_update` is no longer emitted (not to QuestDB, not to the bus). The collector still consumes `@depth@100ms` to keep its full local book in sync (BookSync, drift check vs REST top 20 unchanged).
- `bn_book_l2` (10 levels, a row per diff) is replaced by `bn_book_l5`: 5 levels, a row only when a top-5 price or quantity changed versus the last emitted row of that symbol, the first row after every (re)sync always. `BOOK_LEVELS` default 5, range 1..5, so no env file needs an override. Created `PARTITION BY HOUR TTL 23 HOURS WAL DEDUP UPSERT KEYS(ts, symbol, final_update_id)`; the old tables are not dropped and age out.
- `bn_depth_snapshot` stores only the top 5 levels per side (the 1000-level snapshot is still used in memory). `bn_book_ticker`, `bn_agg_trade`, `bn_mark_price`, `bn_collector_event` unchanged (ax5m-bn reads `bn_book_ticker`).
- Dataplane: new bus type `binance.book_l5` v1 (`bid_qty_sum_5`/`ask_qty_sum_5`); `binance.depth_update` and `binance.book_l2` are legacy (still decodable, no longer produced, skipped by the qdb-writer); Arrow/Fabric specs and `check_p3` follow (it compares only tables present on both sides). The BTCUSDT-only skip (`QDB_SKIP_TABLES`, `QDB_SKIP`) is obsolete; `QDB_SKIP` still accepts the retired table names so an old env file cannot stop the writer.
- Research readers of live `bn_depth_update` / `bn_book_l2` need follow-up for data after the switch (listed in the task report).

### Capacity: BTC raw depth out of QuestDB; bus retention raised
- Owner chose "Drop BTC raw updates". BTCUSDT `bn_depth_update` stopped going to QuestDB at 09:35:47 (both the collector's direct write and the `_v2` writer). The NATS bus and the Fabric path keep it.
- MD_BINANCE logical size grows ~38 GB/day, so the stream cap went from 50 GB to 150 GB (holds the full 72 h) and NATS `max_file_store` from 80 GB to 200 GB. NATS was recreated; all 3.16 M messages were kept.
- Fixed a stream-reservation test that a `| tail` pipe had hidden (total now 163 GB; 158 tests pass).
- Result at 13:00: load ≈ 17–19 (was ≈ 20), QuestDB still ≈ 6 cores. Writer visibility is usually < 0.5 s, but two ~2-min stalls (11:34, 12:37) push the p99 to 109 s. The P3 gate fails until the stalls are explained.

### ax5m-bn deployed; second broker outage; auth retry fixed again
- **Second demo-server outage from 08:41** (`CANT_ROUTE_REQUEST`). Two flaws in the first fix showed up:
  - the server drops the link after each failure, and reconnects re-ran auth every few seconds, outside the backoff;
  - a retry got `ALREADY_LOGGED_IN`, which was classified as permanent, so ax1m, ax5m and ax1h exited with code 2 at 08:43.
- **Fixed** (`fix/auth-retry-loop`, 413 tests):
  - `ALREADY_LOGGED_IN` now means already authorised: continue;
  - reconnects during a streak of 2 or more failures wait for the backoff;
  - each failure is counted once per link;
  - 3 handshake timeouts are now a transient failure, not SAFE.
- **ax5m-bn merged** (`feat/ax5m-binance-btc`; 439 tests on `main`): a QuestDB Binance data source, a venue-spread history so the spread guard uses cTrader quotes, the `data-check` CLI, and its config, unit and report cron.
- **Ownership fix, also merged:** ax5m used to claim ax5m-bn's fills, because `ax5m-` is a prefix of `ax5m-bn-`. Ownership is now an exact label match, or an exact clientOrderId shape.
- **09:13 UTC:** all five bots restarted on the fixed code (all waiting out the outage), then ax5m-bn deployed. Its data check passed (0 bucket differences against raw rows, 0.4 s lag). It is tradable from ~13:35 UTC.
- **Host capacity:** load ≈ 20 on 8 cores, mostly QuestDB WAL apply with DEDUP. The bus writer's p99 visibility is up to 4.4 s.

### ax5m-bn started (owner request)
- New demo instance `ax5m-bn`: the 5-minute strategy computed on Binance BTCUSDT data, trading BTCUSD on the same cTrader demo account under its own label.
- Started `binance-collector@BTCUSDT` at 08:39 UTC in `SINK=both`: about 4 k QuestDB rows/s and about 950 bus messages/s, so QuestDB grows ~15 GB/day until the 24 h limit.
- The bot's QuestDB/Binance data source is being built on branch `feat/ax5m-binance-btc`.

### acgmarkets collector retired (owner decision)
- Stopped and disabled `ctrader-collector@acgmarkets-49208255-XAUUSD` at 08:20 UTC. The data is redundant and there are no plans to trade with that broker.
- Its env file, which holds broker credentials, moved to `/etc/ctrader-collector/disabled/`. It is kept, not deleted, and the status page no longer lists the collector.
- The daily `ct_tick` top-up now fetches icmarketssc only (`run_all.sh` takes a `BROKERS` override).
- acgmarkets history stays available for research: `agg_dom` 2026-11-05 → 2026-11-21 08:20, and `ct_tick` 2025-12-11 → 2026-11-20, also going into Fabric.
- None of the bots used it; they trade the icmarketssc demo account.

### Bot outage fixed; P3 parallel run started
- **Incident at 07:18–08:05 UTC.** The cTrader demo server closed every connection, then answered `CANT_ROUTE_REQUEST` at login. The bots treated that as a permanent refusal (exit 2, never restarted), so all five stayed down 47 minutes. They were restarted by hand at 08:05.
- **Fix merged** (`fix/transient-broker-errors`, 411 tests):
  - temporary broker errors now retry with backoff from 5 s up to 300 s, and nothing trades meanwhile;
  - after 30 minutes of continuous failure the bot exits with code 4, which systemd restarts;
  - real refusals still exit with code 2.
  - Being deployed by restarting each bot when flat.
- **P3 merged** (153 tests): `dataplane-qdb-writer` installed and started, and the OPS consumer filter updated. All four Binance collectors now run with `SINK=both`, writing to QuestDB directly and through the bus into the shadow tables `bn_*_v2`. Visibility at start: p50 14 ms, p99 142 ms. The 48 h gate check is scheduled for 2026-11-23 08:30 UTC.

### OpenClaw removed (owner request)
- Stopped and uninstalled OpenClaw:
  - gateway user service `openclaw-gateway` (port 18789);
  - npm package `openclaw@2026.11.5` (518 packages) and its CLI.
- Deleted its data and workspace: `/root/.openclaw` (1.7 GB, including the old hftbacktest, spot L2 archive and market-making projects), `/root/.openclaw.update-captures`, `/root/.cache/openclaw`, `/usr/lib/openclaw-update-runtime-*`, the package backups, and the `hftbacktest` uv cache.
- Removed the dead units it left behind: user units `spot-collector` and `spot-questdb`, and system unit `mm-results-server`. Also removed the OpenClaw completion hook from `/root/.bashrc`.
- `research/embeddings/embed_documents.py` now reads `EMBEDDINGS_BASE_URL` and `EMBEDDINGS_API_KEY` from `.env`. They were copied from OpenClaw's old config first. That Azure endpoint no longer resolves, so a new endpoint and key are needed before the script can run.
- Nothing else on the host referenced OpenClaw. Older changelog entries mention it as history.

### P0: data platform unknowns verified
- Clustered columnstore tables in Fabric SQL are not mirrored to OneLake; PK rowstore tables and heaps are. Per D3, all Fabric tables become PK rowstore (`IGNORE_DUP_KEY`, PAGE compression), about 3.3 GB/day. The dump is rebuilding its 12 columnstore tables.
- The Fabric capacity is a **trial** (`FTL64`). A paid F SKU is needed before the trial ends (likely ~2027-01-16).
- Eventstream `dom_stream`: 1-day retention, throughput Low, destinations Eventhouse `agg_dom` and an Activator. The repo copy of its definition is stale.
- QuestDB 10.1 TTL verified: `PARTITION BY HOUR TTL 23 HOURS` works, but eviction happens only on commit, so a wall-clock backstop job is needed.
- Nothing was lost before 2026-11-20 14:32: the Binance collector started then.
- Disabled two more crash-looping units of the retired Binance spot pipeline: user-level `spot-questdb.service` (~35.7 k restarts) and `spot-collector.service`. Their files are kept; `openclaw-gateway` is untouched.

### P2 local bus deployed (gate passed)
- NATS JetStream 2.15.2 runs as container `nats`, localhost only (1 GB RAM, 2 CPUs, data in `/var/lib/nats`, config in `/etc/nats/`). Streams MD_CTRADER, MD_BINANCE, OPS and TR plus 9 durable consumers are provisioned; nothing publishes yet.
- The `dataplane/` library is merged (103 tests): envelope v1, schemas, publisher, pull consumer and row builders. Its QuestDB rows are byte-identical to the Binance collector's.
- Soak test: 1.2 M messages at 10 k/s with 0 lost, p50 latency 27.5 ms, p99 177 ms. Killing the server and a consumer mid-run lost nothing; the 13 resulting duplicates are removed by dedup.

### Data platform decisions approved
- The owner approved D1–D10 as recommended: local NATS JetStream bus; Fabric shipping every 60 s; columnstore if it mirrors to OneLake, else rowstore; keep Eventhouse for now; cTrader receive time and live spot stream; Eventstream tier unchanged; QuestDB 23 h TTL plus an hourly sweep; keep the journal sync; freeze the sealed study's window.
- Started P0 (verify unknowns, `docs/platform-verify`) and P2 (bus and `dataplane/` library, `feat/dataplane-bus`). P1 (history dump) continues.

### Data platform design delivered
- `docs/DATA_PLATFORM.md`: a local NATS JetStream bus is the single write, with three consumers: QuestDB (hot, 24 h), Fabric SQL `axioma-research` (permanent, 60 s batches), and the existing Eventstream (so `agg_dom` keeps working unchanged).
- Measured: Kusto ingest lag p50 0.76–0.93 s, p99 2.3 s; Binance → QuestDB p50 ~120 ms; Fabric bulk copy 50–62 k rows/s; columnstore ~21 B per row.
- Phases P0–P10 with gates; QuestDB TTL comes last. Owner decisions D1–D10 are pending.

### Data platform redesign started (owner decision)
- QuestDB becomes the hot operational store, holding at most 24 hours.
- Microsoft Fabric becomes the permanent research and analytics platform. Research data moves to the Fabric SQL database `axioma-research`.
- Market streams will be written once and fanned out to both QuestDB and Fabric, event-driven.
- Verified access to Fabric SQL as the service principal (db_owner, FabricSQLDB edition, 3 TB). The `.env` connection string uses interactive sign-in, so services connect as the service principal with `mssql-python`.
- Installed the system package `libltdl7`, needed by `mssql-python`'s bundled ODBC driver.
- Started: history dump (`feat/fabric-research-dump`) and architecture design (`docs/data-platform-design` → `docs/DATA_PLATFORM.md`).
- Ordering rule: no QuestDB retention is applied until the Fabric copy is verified and the fan-out is live.

### Daily tick top-up installed
- The owner installed `/etc/cron.d/axioma-ctrader-backfill` and its logrotate file (identical to `deploy/`). It tops up `ct_tick` daily at 03:23 UTC for the last 7 days.

### Wide Binance study merged; cleanup
- Merged `research/binance-wide-hypotheses` as `research/binance_wide/`: 59 pre-registered hypotheses tested on Tier A (`ct_tick`, 2025-12-11..2026-10-31).
- Finding: Binance activity predicts the next minute's CFD quote rate (H48) and realised vol (H46, and H30 for open-interest change).
- Finding: no direction effect survives costs.
- Finding: the CFD reopens at the perp price after closures, with no tradeable drift afterwards.
- Six tests are sealed in two hashed seals for data from 2026-11-21, runnable from 2027-01-08.
- Fixed the Binance `metrics` look-ahead: a row stamped X describes [X, X+5 min), so it is now usable from X + 6 min. The fix also applies to `research/binance1m` B7, whose earlier (null) result is void. The 1-minute study was rerun with the fix and its conclusions are unchanged: B7 null, B8 confirmed (holdout partial IC 0.048, p 0.001).
- Late-fill fix deployed on all five bots: ax1m, ax5m and ax15m at 03:10 UTC; ax30m and ax1h at 03:31 UTC, each restarted when flat. No untracked-position or late-fill events since.
- Daily `ct_tick` top-up cron: approved by the owner and merged, but the session's permission guard blocked installing it into `/etc/cron.d`. The owner installs it.
- Lost and regenerated: removing worktrees also deleted their gitignored `research/output/*`.
  - The execution report was regenerated.
  - The binance1m report was regenerated.
  - `CLAUDE.md` now requires moving gitignored outputs and caches to the main checkout before removing a worktree.

### Late-fill fix (merged and deployed)
- **Root cause** of the 2026-11-20 ax1m BTCUSD defect, from the journal and the log. It was not a broker cancel
  of the market order:
  - at 17:19:02 and 17:28:02 a flip closed the old position, then sent the new entry;
  - cTrader then cancelled the closed position's protective stop order (order 1043235608, created with the
    17:18 entry 1043235607; and 1043239352);
  - that cancel carried the own label and was matched to the new entry by label alone, so the symbol went IDLE;
  - the real ORDER_FILLED about 0.8 s later was "ignored".
- **Second-order damage, also found:**
  - at 17:35:27 the orphan's stop fill (position 699530419) was matched by label to the tracked position
    699530769 and closed it in the books (trade 58 is wrong);
  - 699530769 stayed open without tracking. It was most likely closed by its own stop moments later, and that
    event was dropped while the symbol was IDLE.
- **Fix:**
  - routing by clientOrderId, orderId or positionId only;
  - protective-order lifecycle events never drive the state machine;
  - a late fill resumes the dead entry when the symbol is idle, otherwise the position is closed at once (trade
    reason `late_fill`);
  - a closing deal of an untracked position is written as a trade (reason `untracked`);
  - reconcile and startup close extra own positions per symbol;
  - a periodic sweep (`sweep_interval_s`, default 300 s) closes or cancels untracked own positions and orders;
  - startup no longer cancels protective stop orders.
- Tests: 21 new in `tests/test_late_fill.py`, including the exact incident sequence. Full suite 389 passed,
  1 skipped (main: 368 passed, 1 skipped).

### Historical cTrader ticks
- Merged `feat/ctrader-tick-backfill` as `tools/ctrader_backfill/` (18 tests).
- `ct_tick` now holds XAUUSD bid/ask ticks from 2025-12-11 to 2026-11-20 for both brokers: icmarketssc 36.6 M + 36.6 M, acgmarkets (`XAUUSD.pro`) 64.5 M + 64.5 M.
- Empty days are Saturdays and holidays only.
- Checked against `agg_dom`:
  - icmarketssc matches exactly.
  - acgmarkets prices match, but its `agg_dom` stamps lag the ticks by 0.1–0.3 s.
- No disruption to the collectors or bots during the run (21:54–02:33 UTC). QuestDB grew from 4 GB to 16 GB.
- A daily top-up cron was proposed. It is not installed yet and awaits the owner's decision.
- Earlier, at 23:10 UTC on 11-20, all five bots were restarted on purpose to apply the daily-limit change.

## 2026-11-20

### Daily loss limits off (owner decision)
- All five instances now run with no daily loss limit (`risk.daily_loss_pct`, `risk.daily_loss_bps` and `kill.daily_max_loss` are 0) while the bots are an information-discovery experiment.
- In the risk gate, 0 now disables a daily limit, as it already did for the kill switch.
- Still active: the cumulative kill (500 ccy per instance), the 15-loss pause, the reject breaker, the trade cap and the spread guard.
- Branch `chore/unlimited-daily-loss`. Tests: 368 passed.

### Trade warehouse and execution analysis deployed
- Merged `research/execution-analysis` as `tools/trade_warehouse/` (23 tests).
- Installed a 5-minute sync of every journal into QuestDB `at_*` tables, a Monday 06:00 scorecard, and logrotate.
- Added `docs/EXECUTION_PLAYBOOK.md`: execution levers, the timeframe keep/drop rule, and the experiment log.
- Finding: on day one, controllable costs are about −1.4 bp per trade against a per-trade sd of 25–50 bp. Each lever is worth at most about 1 bp and needs a paired test.
- Finding: replay ranks stop_k 3 (versus 4) and holding one more slot as the top candidates. Maker entry and maker exit lose.
- Finding: the ax5m daily-loss latch sums bp per trade regardless of position size. It fired at −195 bp while the actual loss was −16.7 ccy.
- Finding: the `agg_dom` icmarketssc feed comes from the same demo account the bots trade.
- **Defect found:** ax1m BTCUSD entries at about 17:19 and 17:28 UTC were reported CANCELLED, then FILLED. The fills were ignored, leaving untracked positions.
  - One was adopted and closed at the 22:52 restart; the other was closed by its server-side stop.
  - At 23:00 UTC the account held only one tracked ax1m position.
  - Fix started on branch `fix/late-fill-after-cancel`. It also covers reconcile adopting only one own position per symbol, and adds a periodic untracked-position safety net.

### Deploy: bots for every timeframe, and execution journal
- Merged `feat/autotrade-timeframes` and `feat/autotrade-exec-journal`. The autotrade suite passes on `main`: 367 passed, 1 skipped.
- Restarted ax5m and ax1m at 22:52 UTC, both flat at the time. Their journals migrated to schema v2 and runs are labelled by instance. Pre-v2 backups are in `/root/axioma-premerge-backup-20261120/journals`.
- Installed and started ax15m, ax30m and ax1h at 22:54 UTC, after broker probes and KQL checks passed.
- Their limits: daily loss 500 bp each; max trades per day 200 (ax15m), 100 (ax30m) and 50 (ax1h).
- The trades-report cron now covers all five instances.
- Warm-up was limited by icmarketssc history, which starts 2026-11-20 05:29. For example, ax1h started with 17 bars.

### Merges
- Owner approved merging and deploying each pending branch after review and tests.
- Merged into `main`: `chore/docs-system-map` (includes `chore/worktree-rule`), `feat/binance-collector`, `feat/research-timeframes`, `research/leadlag-orderflow`, `research/binance-1m-factors`.
- `main` no longer carries uncommitted duplicates. A pre-merge backup is in `/root/axioma-premerge-backup-20261120`.
- Tests on `main`: collector 16, lead-lag 19, binance1m 12, research 44, all passing.

### Execution and timeframe programme (started)
- Started: bots for every screen timeframe (ax15m, ax30m, ax1h, demo), on branch `feat/autotrade-timeframes`.
- Started: journal enrichment (broker timestamps, quotes at send and fill, latency legs, reject codes), on branch `feat/autotrade-exec-journal`.
- Started: trade warehouse (all instance journals in QuestDB `at_*`), cost decomposition, execution playbook and the timeframe keep/drop rule, on branch `research/execution-analysis`.
- Added `docs/SYSTEM_MAP.md` (current state) and this changelog. `CLAUDE.md` now requires both to be updated with every task.
- Observed: ax5m hit its 150 bp daily loss latch at 15:57 UTC and was blocked for the rest of the day. ax1m stopped at the Friday close.

### Binance research
- Wide hypothesis study started (≥40 hypotheses in 10 families), on branch `research/binance-wide-hypotheses`. Confirmation will use data from 2026-11-21 on; 2026-11-05..20 is exploratory only.
- Historical cTrader XAUUSD tick backfill started (both brokers, from 2025-12-11), writing to QuestDB `ct_tick`, on branch `feat/ctrader-tick-backfill`.
- Live Binance collection extended to XAGUSDT, PAXGUSDT and XAUTUSDT (`binance-collector@` instances).
- Finding: 1-minute Binance factors (B1–B11, pre-registered). No factor makes the 1m bot's entry profitable. Only B8 (Binance activity → CFD volatility) is confirmed. The base 1m signal loses about −1 bp per trade. Branch `research/binance-1m-factors`.
- Finding: lead-lag. Binance XAUUSDT does not lead the CFD in a tradeable way. Offsets are at the broker-clock noise floor, and order-flow edges are below the spread. Branch `research/leadlag-orderflow`.

### Research timeframes
- Added 15m, 30m and 1h research and export timeframes: 4 h feature windows, z-window floored at 12 bars, IC block of at least 12 bars (4 h / 6 h / 12 h). Added cron exports for each. Branch `feat/research-timeframes`.
- Finding: 15m and 30m agree in sign with 5m and 1m, but no edge survives costs. 1h is too thin to judge.

### Infrastructure
- QuestDB 10.1.0 runs in Docker (`questdb`, localhost only, data in `/var/lib/questdb`).
- Binance XAUUSDT collector deployed as `binance-collector@XAUUSDT` (branch `feat/binance-collector`).
- Removed the broken `spot-collector.service` (old Binance BTC/ETH/SOL spot collector). Its venv and script were gone and it had been crash-looping since 2026-11-17. Its archive in `/root/.openclaw/.../spot_l2_trades/data/archive` was kept.
- Rule: one git worktree per feature or task (branch `chore/worktree-rule`).
