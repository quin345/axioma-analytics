"""Pre-registered predictive hypotheses for the lead-lag / order-flow study.

Mirrors pipeline/hypotheses.py: each hypothesis fixes, before any result was seen, its
signal (a point-in-time column family on the 1-second decision grid; positive = predicts a
HIGHER forward CFD mid), its controls and the data it needs. A strong result in the opposite
direction counts against it. Written 2026-11-20 before the first run; do not edit after.

Grid (identical for every hypothesis): trailing windows w in {1, 5, 30, 60} s, forward
horizons h in {1, 5, 30, 60, 300} s of the CFD log mid. Decision times every second inside the
joint session (both venues quoting, no gap > 30 s, outside 21:50-23:10 UTC), after a 60 s
warm-up. Features use events stamped <= the decision time on the venues' own clocks.

Families and multiple testing. BH (q <= 0.10, house setting) and Holm (0.05) are applied over
every non-baseline (hypothesis x w x h) test of the CFD target in one pool; the per-family
pools are reported too. The tested statistic is the one-sided p of the OLS slope with
cluster-by-hour standard errors (incremental power). Block rank IC and partial IC are shown
alongside, as the house screen does.

Expectations stated in advance: gold's price discovery happens in spot OTC/COMEX, which both
venues follow; the CFD is fed by LP quotes that tend to update in bursts. A Binance lead, if
any, should be sub-second to a few seconds and shrink with horizon; trade flow may carry
information beyond Binance's own returns only at the shortest horizons. The economic bar is
the CFD spread (~0.5 bp) plus latency.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class FlowHypothesis:
    key: str
    family: str          # LL (price lead), OF1..OF4, OF4a (archive depth proxy)
    statement: str
    mechanism: str
    column: str          # feature column template, formatted with w (seconds)
    controls: str        # "both" (lagged Binance + CFD returns) or "cfd"
    source: str          # "archive" (testable now) or "live" (needs QuestDB L1/L2)
    windows: tuple = (1, 5, 30, 60)
    baseline: bool = False

    def columns(self):
        return [self.column.format(w=w) for w in self.windows]


HYPOTHESES = [
    FlowHypothesis(
        "LL1_binance_return", "LL",
        "Binance's last-w-seconds return predicts the CFD's next-h return beyond the CFD's own past.",
        "If Binance incorporates gold news first, the CFD's LP quotes catch up (Granger lead).",
        "bn_ret_{w}s", "cfd", "archive"),
    FlowHypothesis(
        "OF1_tfi_volume", "OF1",
        "Net taker-buy volume share on Binance (last w s) predicts a higher CFD mid.",
        "Aggressive flow carries information (Kyle); the perp's takers may trade ahead of the CFD.",
        "tfi_vol_{w}s", "both", "archive"),
    FlowHypothesis(
        "OF1_tfi_count", "OF1",
        "Net taker-buy trade-count share on Binance (last w s) predicts a higher CFD mid.",
        "As OF1_tfi_volume; counts are less dominated by a few large prints.",
        "tfi_cnt_{w}s", "both", "archive"),
    FlowHypothesis(
        "OF2_large_trades", "OF2",
        "Net count of top-1% taker orders on Binance (last w s) predicts a higher CFD mid.",
        "Large aggressive orders are the most likely to be informed.",
        "large_net_{w}s", "both", "archive"),
    FlowHypothesis(
        "OF2_sweeps", "OF2",
        "Net count of taker orders that walked >= 2 price levels (last w s) predicts a higher CFD mid.",
        "Urgent orders that pay through the book signal information the CFD has not priced.",
        "sweep_net_{w}s", "both", "archive"),
    FlowHypothesis(
        "OF3_l1_ofi", "OF3",
        "Binance L1 order-flow imbalance (Cont-Kukanov-Stoikov, last w s, scaled by mean L1 depth) "
        "predicts a higher CFD mid.",
        "OFI drives the perp's own short-term price; if the perp leads, it leads the CFD too.",
        "ofi_l1_{w}s", "both", "live"),
    FlowHypothesis(
        "OF4_ml_ofi", "OF4",
        "Multi-level OFI (levels 1-10, summed, depth-scaled, last w s) predicts a higher CFD mid.",
        "Deeper book flow adds information beyond the touch (Xu, Gould & Howison).",
        "mlofi_{w}s", "both", "live"),
    FlowHypothesis(
        "OF4_depth_imbalance", "OF4",
        "L2 depth imbalance (levels 1-10) averaged over the last w s predicts a higher CFD mid.",
        "Resting liquidity asymmetry predicts the direction of the next touch move.",
        "depth_imb_{w}s", "both", "live"),
    FlowHypothesis(
        "OF4_microprice", "OF4",
        "Binance microprice minus mid (bp, averaged over the last w s) predicts a higher CFD mid.",
        "The microprice is a better short-term fair value than the mid (Stoikov 2018).",
        "micro_dev_{w}s", "both", "live"),
    FlowHypothesis(
        "OF4a_bookdepth_0p2", "OF4a",
        "Archived bookDepth imbalance within +-0.2% of mid (30 s snapshots, last available) "
        "predicts a higher CFD mid. Exploratory: coarse band, coarse clock.",
        "As OF4_depth_imbalance, on the only depth data archived for XAUUSDT.",
        "bd_imb_0p2", "both", "archive", windows=(0,)),
    FlowHypothesis(
        "OF4a_bookdepth_1p0", "OF4a",
        "Archived bookDepth imbalance within +-1% of mid predicts a higher CFD mid. Exploratory.",
        "As above on a wider band.",
        "bd_imb_1p0", "both", "archive", windows=(0,)),
]
BY_KEY = {h.key: h for h in HYPOTHESES}
