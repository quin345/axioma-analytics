# Findings: the Binance 5-minute hypothesis screen (DRAFT)

**Status: not run.** It needs >= 10 full UTC days of collector data per symbol (pre-registered
rule, `research/binance5m/hypotheses.py`). Collection started 2026-11-21 (BTCUSDT 08:39 UTC, ETHUSDT
13:43 UTC; XAUUSDT and XAUTUSDT have Fabric rows from 2026-11-20), so the first full day for BTCUSDT
and ETHUSDT is 2026-11-22 and the tenth is 2026-12-01. **Earliest valid run: 2026-12-02 00:00 UTC**,
if collection stays complete (a day counts only with >= 283 of its 288 five-minute bars).

On 2026-11-22 03:15 UTC the runner reported: BTCUSDT 0, ETHUSDT 0, XAUUSDT 1, XAUTUSDT 1 full days;
it wrote `UNDERPOWERED.md` and nothing else. A `--smoke` run proved the pipeline end to end
(about 32 s, 1,182 bars); its numbers are not evidence and are not reported here.

## What will be tested

21 pre-registered hypotheses (20 eligible + the `vol_clustering` baseline): the 14 ideas of the
cTrader screens with `tick_flow` replaced by real aggressor-signed flow and `tick_speed_predicts_vol`
by trade activity, plus flow persistence, large-trade flow and share, 5-level book imbalance, mark
basis reversion, funding, and the live ax5m-bn quote-weighted POC. Protocol `pipeline/screen.py`
unchanged; windows as the cTrader `5m` preset. Registration commit: see the report of this branch
(`research/binance-5m-screen`).

## Results

(To be written after the first valid run: picks, holdout verdicts, BTCUSDT net of 4.5 bp Binance
taker fee each way and of the 0.91 bp ax5m-bn CFD round trip.)

## Cautions, stated in advance

- 10 days is the minimum, not plenty: about 24 four-hour blocks in holdout per symbol.
- One market period; BTC/ETH and XAU/XAUT are two pairs of near-duplicates, so four symbols are
  closer to two independent streams.
- The CFD cost view uses Binance prices for a CFD trade (basis ~ +14 bp, different path).
