## Interpretation (written 2026-11-20 for the archive run 2026-11-05..19 plus ~1.9 h of live QuestDB data (2026-11-20 14:33-16:25 UTC); re-read after re-running)

**Short answer: no. Binance XAUUSDT does not lead the cTrader XAUUSD CFD in a way the autotrader can use.**
The three price series are one gold price with sub-second offsets. The offsets are about the size of
the disagreement between two brokers' clocks, and every predictive edge found is far below the
CFD spread.

1. **Direction on stamped clocks.** Against acgmarkets, the CFD stamp leads Binance by 150-200 ms
   (HY peak -200 ms, CI -200..-150 ms). This holds on 9 of 10 days (11-16: 0 ms) and in every session.
   It is the same under all three stamp policies and the stale-stamp filter, and with the true L1 mid
   live (-150 ms; the trade proxy adds only ~25-50 ms of delay). The event study agrees: when Binance
   finishes a > 2 bp 1 s move, the acgmarkets CFD has already done ~89% of it, while after a CFD
   move Binance has done only ~41%.
2. **That lead is at the measurement floor.** The control, two brokers quoting the same instrument,
   puts acgmarkets 200 ms ahead of icmarketssc (CI 150..200 ms). On Kusto's ingestion clock, which
   both streams share (same host, same Event Hub), the minimum (ingestion - stamp) is ~420 ms for
   acgmarkets and ~270-290 ms for icmarketssc. So acgmarkets' stamps are ~140-155 ms "earlier" for
   the same pipeline. That is either a clock offset between the two cTrader servers or extra network
   distance from acgmarkets; neither is an informational lead we can trade. Against
   **icmarketssc, the broker the autotrader trades (account 48664595)**, the live Binance L1 mid is
   synchronous (HY peak 0 ms) and the 100/250 ms grids and the event study put Binance slightly
   *ahead*. icmarketssc publishes on a ~360 ms cadence, so its quote is up to a cadence stale. This is
   ~1.9 hours of data: preliminary.
3. **Price discovery.** The VECM is cointegrated in 11/11 segments (beta ~ -1.00). The Gonzalo-Granger
   share is ~0.26 for Binance (0.74 for the acgmarkets CFD), but the Hasbrouck bounds are [0.02, 0.51]
   at 1 s and [0.01, 0.78] at 5 s. Most innovation is contemporaneous at 1 s, so the attribution is
   not identified, and acgmarkets' early stamps tilt it toward the CFD.
4. **Predictive tests.** H-LL1 is significant after controlling for CFD lags (best t = 20, OOS
   ΔR² 0.2%, better on 9/9 test days). But its *raw* rank IC is negative: the CFD's own quote noise
   mean-reverts (LP flicker), and Binance is a less noisy read of the common price that the CFD
   reverts to. That is de-noising, not a time lead. Trade-flow imbalance (H-OF1) and sweeps (H-OF2)
   add a little beyond both venues' lagged returns at 1-5 s (13 tests pass Holm, best partial IC
   0.02-0.04, OOS ΔR² ≤ 0.09%), and almost nothing at ≥ 30 s. Top-1% taker orders: nothing. The same
   flow predicts *Binance's own* next second strongly (IC 0.23-0.25), so the features work; the CFD
   simply already has, or never gets, that information. Archived ±0.2%/±1% depth imbalance (H-OF4a)
   has a rank IC of ~0.07 at 5 min but the OLS t is < 1 and OOS is mixed. It predicts Binance's own
   return equally, so it is a common-factor signal, not a lead. It is worth re-testing with live L2,
   because 1-5 min is the autotrader's horizon.
5. **Economics.** Gross edges are 0.02-0.2 bp per trade (one 5-minute variant: 0.85 bp on 301 trades,
   net t 0.6). The acgmarkets round trip costs ~0.56 bp, and icmarketssc's spread (0.08 USD ≈ 0.22 bp)
   is still above every gross edge. Adding 250 ms-1 s of entry latency removes a third to all of the
   edge. For a 1-minute bar strategy nothing here survives: the significant effects decay within
   5-30 s.
6. **Side study (n small).** Over 6 daily breaks the CFD's reopening gap had the opposite sign to
   Binance's move during the break 5 times. While spot gold is shut, Binance drifts without its
   reference and the CFD reopens where the spot reopens. Two weekends: no relation. This is anecdotal.

Live-data reports for the same window: `live_icm/report.md` (icmarketssc) and `live_acg/report.md` (acgmarkets), next to this file.

**What would change the conclusion:** a local receive timestamp on CFD quotes (the collector writes
none), so lead-lag can be measured on one clock, the one that matters for execution. Also, live
L1/L2 over two weeks against icmarketssc, the traded broker.
