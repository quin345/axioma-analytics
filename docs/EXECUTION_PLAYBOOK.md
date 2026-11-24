# Execution playbook

How we improve execution and decide which bot timeframes to keep. Numbers come from
`python -m tools.trade_warehouse scorecard` (weekly; default `--source fabric`, because QuestDB `at_*` keeps only
47 h) and `... report` (full analysis, default `--source journals`, research/output/execution/).

**State.** The timeframe-experiment instances (ax1m, ax5m, ax15m, ax30m, ax1h and the `-bn` ones) were deleted on
2026-11-23; their journals are archived in `/root/axioma-archive/<name>-<UTC>/state/`
(`--state-root` points the tools at a state directory). The bots now running are seven 1m catalog bots deployed from the admin
page (list: `docs/OPERATIONS.md`); no 5m, 15m, 30m or 1h instance exists, so no timeframe verdict is pending. The
weekly `scorecard` cron (Monday 06:00 UTC, `deploy/axioma-trade-warehouse.cron`) runs on whatever journals the
trade-warehouse `sync` (every 5 min) has loaded. Unverified: the scorecard's default `--quotes kusto` reads `agg_dom`
of the execution account 48664595, which has no rows after 2026-11-23 (open decision in `SYSTEM_MAP.md`); until it is
repointed use `--quotes none`. Check: `venv/bin/python -m tools.trade_warehouse scorecard --quotes none`.

Baseline measured on 2026-11-20 on the since-archived journals: ax1m 108 trades, -0.81 bp/trade (95% CI -5.5..+3.9);
ax5m 20 trades, -10.1 bp/trade
(95% CI -33.8..+13.5). Controllable execution costs are ~1.4 bp/trade; the per-trade SD is 25-50 bp. So execution
levers are worth fractions of a bp to ~1 bp each, and only paired tests can see them.

## A. Execution levers: how we test them

Rules (all experiments):
1. **One lever per experiment**, declared below before it starts (hypothesis, metric, N, decision rule). Change nothing else.
2. **Shadow first.** If the lever can be replayed from the journal + agg_dom quotes, run the replay on new trades
   (free, no risk). Only a lever that passes the shadow gets a live test.
3. **Live test = a twin demo instance** (e.g. `xauusd-bot-s3`, deployed from `/admin/deploy` with one parameter
   override, `docs/STRATEGY_ARTIFACTS.md` "Parameter overrides"; `stop_k` is one of the listed keys): same config and
   timeframe, one parameter different, its own label, same demo account. Twins take the same signals, so trades **pair by signal slot**; the paired
   difference has an SD of 3-10 bp instead of 25-50 bp, which cuts the required N by 10-50x. Never A/B on two
   unpaired instances: a 1 bp lever would need ~5,000 trades per arm.
4. **Primary metric** = paired difference in net bp/trade (or the one component the lever targets, when that is
   less noisy). Guardrails: stop share, worst trade, rejects.
5. **Decision rule** (one-sided 90%): ADOPT if the lower bound of the paired difference > 0 at N; REJECT if its
   upper bound < +0.5 bp (or < 0 early); otherwise extend once to 2N, then REJECT. Stop early only on a guardrail
   breach.
6. **Log every experiment** in the table at the end (start, N, result, decision). A new config = a new instance
   name, so the timeframe scorecard never mixes samples (the scorecard warns when strategy settings changed).

Ranked levers (expected effect = shadow estimate on 2026-11-20 data, paired, mean [90% CI]; N = trades for 80%
power to see the "worth it" effect, from the observed paired SD):

| # | Lever | Hypothesis | Component it targets | How to test | Primary metric | N (min) | Decision rule | Expected effect now |
|---|---|---|---|---|---|---|---|---|
| 1 | **stop_k 4 -> 3** | Stopped trades have already lost most of their edge; a tighter stop cuts the tail more than it clips winners | early_exit + edge of stopped trades | Shadow: `levers.stop_k` replay on agg_dom (k=4 replay matches actual within 0.1 bp). Then twin `ax1m-s3` | paired net bp (k3 - k4) | 175 (1m, SD 6.2, effect 1 bp); 120 (5m, SD 10.3, effect 2 bp) | rule 5 | 1m +0.9 [-0.1, +1.9]; 5m +5.9 [+1.9, +9.9] (20 trades, 1 day) |
| 2 | **Hold one more slot** (min hold 2 slots) | Reversion is not complete after one bar; the extra bar earns more than its noise | signal edge, exit timing | Shadow: `levers.exit_timing` at +1 slot. Then twin with a min-hold setting (needs a small code change) | paired net bp | 290 (1m, SD 8.0, effect 1 bp) | rule 5 | 1m +1.5 [+0.1, +3.0]; 5m +6.4 (13 trades) |
| 3 | **Daily loss gate in money, not summed bp** | `daily_loss_bps` adds per-trade bp regardless of size (a 0.02 BTC trade counts like a 2 oz XAU trade); it latched ax5m at 16:00 at -195 bp while the money loss was -16.7 | missed trades (risk-gate blocks) | No A/B: config. Applied: the daily loss limits are off in the bot configs (`daily_loss_pct`, `daily_loss_bps`, `[kill] daily_max_loss` = 0, owner decision, CHANGELOG) | blocked-signal shadow; trades per day | n/a | done; review weekly blocked counts if a limit is turned on again | 32 blocked ax5m signals, shadow +2.7 bp/signal; restores ~6 h/day of ax5m sample |
| 4 | **spread_guard_x_median** (2.0 -> 1.5 or 3.0) | Wide-spread slots carry worse fills and adverse moves | entry/exit spread, entry slip | Shadow on all signal rows: one-slot taker shadow by spread/median bucket (`signals` table). Twin only if a bucket is clearly bad | shadow taker bp of the rows the change adds/removes | 100 affected signals | rule 5 on the affected rows | blocked rows: 1m -8.7 bp (8 rows, guard helps), 5m +16.8 (3 rows): unknown |
| 5 | **Entry latency** (data_grace_s, send path) | Every second between slot end and fill costs drift | entry_delay, entry_slip | Shadow: `levers.entry_timing` (taker at slot end + k s). Engineering: find why ax5m send->fill is 1.3 s vs 0.6 s for ax1m | paired entry_delay + entry_slip (SD ~3 bp) | 300 | adopt if > +0.25 bp | 1m: +0.2 [-0.2, +0.6] at 1 s; 5m earlier is worse on 20 trades: small |
| 6 | Session / hour filter | Some hours lose (e.g. late 21-24 UTC) | edge | Scorecard by session; needs >= 4 weeks | net bp per session | 100 per session | rule 5 | unknowable (1 day) |
| 7 | Size (half size on events_z > 2) | Busy bars carry more risk per bp | stop share, tail | Scorecard full vs half | net bp, stop share | 100 half-size trades | rule 5 | unknowable (few half-size trades) |
| - | Maker entry | - | entry spread | Shadow (journal maker shadow): **rejected**. Filled limits are adversely selected: per signal maker earns less than taker (1m BTC -1.9 vs -1.5, XAU -0.7 vs 0.0 bp); unfilled signals moved +9..+14 bp in favour | - | - | - | rejected |
| - | Maker exit | - | exit spread | Shadow (`levers.maker_exit`, limit at the far touch): **rejected**: -0.03..-0.31 bp vs taker | - | - | - | rejected |

**Blocker found 2026-11-20, fixed:** two ax1m BTCUSD MARKET entries got ORDER_CANCELLED and then ORDER_FILLED; the order
manager had already gone IDLE and ignored the fill, leaving an untracked position. Fixed by `fix/late-fill-after-cancel`
(merged; `ctrader_autotrade/DESIGN.md` section 3, "Late fills": a late fill resumes the dead entry when the symbol is
idle, otherwise the position is closed at once). The scorecard prints an ALERT per journal-integrity problem it finds (`scorecard.py` `integ`); the one affected trade (ax1m trade 58) is a known data issue in `SYSTEM_MAP.md`.

**First experiment: stop_k 3 vs 4 on a 1m bot.** Not started (E1 in the log is shadow only). Phase 1 (no trading):
run the stop replay on every new trade of a live 1m bot whose `stop_k` is 4 (`report` section 8 / `levers.stop_k`;
the live configs use `stop_k = 4.0`); after 175 new trades apply rule 5 to the paired difference. Phase 2 only if
Phase 1 adopts: deploy a twin with `stop_k = 3` (175 paired trades, rule 5); guardrail: stop share <= 45%, no single
loss > 3x the k=4 twin's worst. Which live bot carries the experiment is not decided; the earlier plan named ax1m,
which no longer exists. Lever 3 (the daily-loss gate) is done.

## B. Timeframe decision (1m, 5m, 15m, 30m, 1h)

The rule applies to any instance, whichever catalog strategy and timeframe it runs. Today only 1m bots exist, so
only the 1m row is live.

- **Metric:** mean net bp per trade (after spread, slippage, commission, swap; DEMO trades only) with its one-sided
  90% bounds; net bp per trading day alongside (the fair comparison across timeframes).
- **Minimum edge worth running:** 2 bp/trade at 1m, scaled by sqrt(slot minutes): 5m 4.5, 15m 7.7, 30m 11.0,
  1h 15.5 bp (per-trade edge and noise both grow ~ sqrt(horizon)).
- **Minimum sample:** no verdict before 30 trades **and** 5 trading days. Planned sample
  n_target = ((1.28 + 0.84) x SD / minimum edge)^2 from the instance's observed SD (pooled before 30 trades,
  floor 10 bp): ax1m SD 24 -> ~700 trades (~7 trading days at ~100/day); ax5m SD ~30 -> ~200 trades (~10 days at
  20/day). Slow timeframes need ~700 trades too but trade far less, so in practice their verdict comes from the
  clear-loss / clear-win rules or the day caps.
- **Verdicts** (in order, printed by the scorecard):
  1. NEED MORE DATA - below the minimum sample.
  2. DROP - upper 90% bound < 0 (losing, clearly).
  3. CONTINUE - lower 90% bound > 0 (positive net edge shown); then size up only through a new instance.
  4. DROP - after n_target trades the upper bound is still below the minimum edge.
  5. DROP - after n_target trades its net bp/day is below the best other instance (upper 90% bound of the
     difference < 0): not better than ax1m / ax5m.
  6. DROP - 30 trading days with mean <= 0, or 60 trading days with mean below the minimum edge.
  7. otherwise NEED MORE DATA, with the trading days still needed at the current rate.
- **Cadence:** `sync` every 5 minutes (cron `/etc/cron.d/axioma-trade-warehouse`); the scorecard every Monday 06:00 UTC
  (the cron runs `scorecard` with its defaults, so all trades of the instance's journal; `--days N` limits it); act on a verdict only at the weekly review; a DROP stops the instance after the
  review, a CONTINUE keeps it and frees capacity for the next lever experiment.
- **First verdicts possible:** 5 trading days and 30 trades after an instance starts, and then only via rules 2/3 until
  about 700 trades; a 1m bot at ~100 trades/day reaches n_target in about 7 trading days. The earlier ax1m/ax5m clocks
  (2026-11-20) ended with the deleted instances.

## Experiment log

| id | start | lever | instances | N planned | result (paired mean [90% CI]) | decision | date |
|---|---|---|---|---|---|---|---|
| E1 | 2026-11-20 | stop_k 3 vs 4 (shadow) | ax1m | 175 | baseline 108 trades: +0.92 [-0.08, +1.92] (not counted) | open: ax1m deleted 2026-11-23, no live bot assigned | |
