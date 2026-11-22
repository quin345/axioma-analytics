"""PRE-REGISTRATION (machine-readable): the 1-minute strategy factory.

Fixed 2026-11-22, committed before any feature/target relation of this registry was computed on real
data. Before registration only descriptive coverage counts (rows, first/last timestamps per table and
symbol) and the cost inputs of the trade warehouse (median spread / commission per traded CFD) were
looked at. This module is the authority; PREREGISTRATION.md explains it in prose. Any change after the
lock (prereg.lock: SHA-256 of this file + PREREGISTRATION.md) is a new registration: bump
PREREG_VERSION, record the reason in CHANGES, regenerate the lock, and never re-use an earlier run's
outcome to motivate the change.

Scope: one symbol per run (XAUUSDT, ETHUSDT or BTCUSDT on Binance USD-M), 1-minute UTC bars only.
Twenty hypotheses per symbol: 15 shared core (C01-C15), 3 collector-only L1/L2 (L01-L03), 2 symbol-
specific (X01/X02 cross-venue cTrader for XAUUSDT and BTCUSDT, E01/E02 cross-asset for ETHUSDT).

Clock: bar t covers [T - 60 s, T); every feature at T uses only data stamped < T (archive klines:
buckets ending <= T; bookDepth snapshots stamped < T; metrics rows stamped X usable from X + 6 min,
the binance_wide look-ahead fix; collector rows ts < T; cTrader quotes ts < T). Targets start at T.
"""
from dataclasses import dataclass
from typing import Tuple

PREREG_VERSION = "sf1m-v1.1"
PREREG_DATE = "2026-11-22"
CHANGES = [          # (utc time, version, what, why) appended after the lock, never edited
    ("2026-11-22 19:20", "sf1m-v1.1",
     "forward window: sealed for the archive / cfd_tick tiers and the strategy backtest only; the collector and "
     "cfd_depth tiers, which exist only from 2026-11-20, are read there on their own split; the path-a Binance "
     "spread (a cost input, not an outcome) is the median over all collected days",
     "internal inconsistency found while implementing sources.py (v1 sealed the only window those tiers have); "
     "no run of v1 existed and no feature/target relation had been computed"),
]

SYMBOLS = ("XAUUSDT", "ETHUSDT", "BTCUSDT")
TIMEFRAME = "1m"      # fixed by the owner: no other bar size is screened or backtested
HORIZONS = (1, 5, 15)  # forward horizons in 1-minute bars

# --- data tiers and minimum samples ---------------------------------------------------------------
# A "valid day" for a hypothesis is a UTC day with >= MIN_BARS_PER_DAY bars on which its feature, its
# target at every horizon and its controls are all finite. Below the minimum a hypothesis is NOT
# scored: status "insufficient_sample", never eligible for the top 3, reported with its day counts.
MIN_BARS_PER_DAY = 600
MIN_DAYS = dict(discovery=40, validation=15, test=15)
MIN_LATE_DAYS = 70    # tiers that start after the discovery window: own 40 / 15 / rest split

# Fixed calendar split (UTC days, inclusive), the same for every symbol and every archive-tier hypothesis.
SPLIT = dict(
    discovery=("2025-12-11", "2026-07-31"),
    embargo_1=("2026-08-01", "2026-08-01"),
    validation=("2026-08-02", "2026-09-30"),
    embargo_2=("2026-10-01", "2026-10-01"),
    test=("2026-10-02", "2026-11-19"),
    forward=("2026-11-20", None),         # sealed: never read by a run of this registration
)
WARMUP_DAYS = 3       # loaded before discovery start for rolling windows (never scored)

# tier -> (description, usable on the fixed calendar split?)
TIERS = dict(
    archive=("Binance USD-M public 1m klines (trade OHLC, volume, taker-buy volume, trade count) and "
             "index / mark / premium-index 1m klines (data.binance.vision)", True),
    archive_depth=("Binance bookDepth archive: notional within +-1..5 % of mid, ~30 s snapshots", True),
    archive_metrics=("Binance metrics archive: open interest, long/short ratios, 5-minute rows", True),
    cfd_tick=("cTrader icmarketssc XAUUSD (symbol 41) bid/ask tick history, Fabric market.ct_tick "
              "(backfill, 2025-12-11 on)", True),
    cfd_depth=("cTrader BTCUSD depth-of-market (agg_dom / market.ct_depth / QuestDB ct_depth), collected "
               "since 2026-11-20 only", False),
    collector=("our binance-collector tables bn_book_ticker / bn_book_l5 (QuestDB 47 h + Fabric market.bn_*), "
               "since 2026-11-20/21 only", False),
)

# --- statistic, selection, strategy --------------------------------------------------------------------
BLOCK_HOURS = 1            # Spearman IC per 1-hour block of residuals on the controls (house statistic)
MIN_BLOCK_OBS = 12
FDR_Q = 0.10               # BH over the scored hypotheses of the symbol (hypothesis p = Simes over horizons)
VALIDATION_ALPHA = 0.05    # one-sided, frozen best discovery cell, same sign required
CONFIRM_ALPHA = 0.05 / 3   # reported "confirmed" level (Bonferroni over the 3 picks); not a gate
MAX_SIGNAL_CORR = 0.70     # abs Spearman rho on discovery: same effect measured twice
TOP = 3
CORR_SAMPLE = 200_000      # discovery rows sampled (fixed seed) for the redundancy correlations
SEED = 20261122

ZWINDOW = 60               # rolling z of every role signal: 60 bars, min_periods 15, ddof 1 (= ax1m)
ZMIN_PERIODS = 15
ENTRY_Z_GRID = (1.0, 1.5, 2.0, 2.5)   # chosen on DISCOVERY only (primary path net bp/trade, >= MIN_TRADES)
MIN_TRADES = 300
CONFIRM_RULE = "sign"      # confirm role: enter only when sign(z_confirm) == side
FILTER_Z = 2.0             # filter role (spread family): no entry when z_filter > FILTER_Z
SIZE_Z = 2.0               # size role: half size when z_size > SIZE_Z (= bot vol_shrink_z)
STOP_K = 4.0               # stop = max(STOP_K x sigma_bar x price, 3 x spread)  (= bot stop_k)
VOL_BARS = 12              # sigma_bar from the median per-bar vol of the last 12 bars (= bot)
MIN_VOL_BARS = 6
MAX_STOP_BP = 200.0
FALLBACK_STOP_BP = 60.0
BOOTSTRAP_DRAWS = 2000     # day-block bootstrap
CI_LEVEL = 0.90            # one-sided lower bound used by the verdict

# --- costs (bp of notional) -------------------------------------------------------------------------------
# Path a, Binance USD-M taker: fee per side + half the Binance quoted spread per side. Spread: the median
# relative quoted spread of bn_book_ticker over every collected day at run time (the archive has no quotes);
# fallback one tick. Fee 4.5 bp (regular tier with BNB discount, as research/binance5m); 5.0 reported.
BINANCE_TAKER_FEE_BP = 4.5
BINANCE_TAKER_FEE_BP_ALT = 5.0
BINANCE_TICK = dict(XAUUSDT=0.01, ETHUSDT=0.01, BTCUSDT=0.1)
# Path b, cTrader icmarketssc CFD (the account the bots trade). Spread: XAUUSD per bar from the ct_tick quotes
# (half at entry + half at exit); BTCUSD / ETHUSD: the trade warehouse median quoted spread at entry (no CFD
# price history long enough: the Binance price path is the proxy, flagged). Commission: trade warehouse median
# per round trip. Slippage: trade warehouse mean entry + exit slippage (XAUUSD has none journalled: BTCUSD).
CFD = dict(
    XAUUSDT=dict(symbol="XAUUSD", symbol_id=41, price_path="cfd_tick", spread_rt_bp=None,
                 commission_rt_bp=0.89, slip_rt_bp=0.17),
    BTCUSDT=dict(symbol="BTCUSD", symbol_id=10026, price_path="binance_proxy", spread_rt_bp=0.84,
                 commission_rt_bp=0.0, slip_rt_bp=0.17),
    ETHUSDT=dict(symbol="ETHUSD", symbol_id=10029, price_path="binance_proxy", spread_rt_bp=17.6,
                 commission_rt_bp=0.0, slip_rt_bp=1.03),
)
EXEC_DELAY_RT_BP = 0.42    # ax1m measured entry-delay cost (SYSTEM_MAP section 9), charged on both paths
PRIMARY_PATH = dict(XAUUSDT="cfd", BTCUSDT="cfd", ETHUSDT="binance")

# --- hypotheses ---------------------------------------------------------------------------------------------

DIR_CTL = ("ctl_ret_1", "ctl_ret_5")
VOL_CTL = ("ctl_rv_15", "ctl_seas")


@dataclass(frozen=True)
class Hyp:
    key: str
    name: str
    slug: str                 # naming slug (lowercase a-z0-9, <= 6 chars), used in SYMBOL-strat-name
    family: str               # direction | volatility | activity | spread
    statement: str
    formula: str
    feature: str              # column built by features.py
    target: str               # "ret" (forward log return, bp) | "vol" (sum of forward abs 1m returns, bp)
    sign: int                 # registered sign of IC(feature, target)
    controls: Tuple[str, ...]
    tier: str
    symbols: Tuple[str, ...] = SYMBOLS
    live: str = ""            # what the live bot can compute today (deployability gap)


def _core():
    return [
        Hyp("C01", "reversal_1m", "rev1", "direction", "The last 1-minute move partly reverses.",
            "-ret_1, ret_1 = 1e4 * (log close_t - log close_t-1)", "f_rev_1", "ret", 1, (), "archive",
            live="yes (mid returns from 10 s buckets)"),
        Hyp("C02", "momentum_15m", "mom15", "direction", "The last 15 minutes' direction continues.",
            "ret_15", "f_mom_15", "ret", 1, DIR_CTL, "archive", live="yes"),
        Hyp("C03", "momentum_60m", "mom60", "direction", "The last hour's direction continues.",
            "ret_60", "f_mom_60", "ret", 1, DIR_CTL, "archive", live="yes"),
        Hyp("C04", "range_reversal_60m", "rng60", "direction",
            "Price near the top of its 60-minute high-low range falls back (bottom: rises).",
            "-(2 (close - low_60) / (high_60 - low_60) - 1)", "f_range_rev_60", "ret", 1, DIR_CTL, "archive",
            live="yes (range_reversal_12m exists; a 60-bar window needs a parameter)"),
        Hyp("C05", "poc_reversion_60m", "poc60", "direction",
            "Price reverts toward the 60-minute traded-volume point of control.",
            "-(close - POC_60) / (VA_high_60 - VA_low_60); VAP of typical price weighted by volume, 60 bins, 70 %",
            "f_poc_rev_60", "ret", 1, DIR_CTL, "archive",
            live="partly: the bot builds the POC from quote-update-weighted 10 s mids, not traded volume"),
        Hyp("C06", "taker_flow_1m", "flow1", "direction", "Net taker buying in the last minute continues.",
            "(2 taker_buy_volume - volume) / volume over the last bar", "f_flow_1", "ret", 1, DIR_CTL, "archive",
            live="no: needs bn_agg_trade in the bot"),
        Hyp("C07", "taker_flow_15m", "flow15", "direction", "Net taker buying over 15 minutes continues.",
            "(2 sum taker_buy_volume - sum volume) / sum volume over 15 bars", "f_flow_15", "ret", 1, DIR_CTL,
            "archive", live="no: needs bn_agg_trade in the bot"),
        Hyp("C08", "unabsorbed_flow_15m", "absorb", "direction",
            "Flow that has not moved price yet (flow z minus return z, 15 min) moves it later.",
            "z_1440(flow_15) - z_1440(ret_15)", "f_absorb_15", "ret", 1, DIR_CTL, "archive",
            live="no: needs bn_agg_trade"),
        Hyp("C09", "premium_reversion", "prem", "direction",
            "A perp rich to its index (premium z) falls back.",
            "-z_240(premium index close)", "f_prem_rev", "ret", 1, DIR_CTL, "archive",
            live="no: needs bn_mark_price (index / premium) in the bot"),
        Hyp("C10", "index_lead_1m", "idxld", "direction",
            "When the spot index moved more than the perp in the last minute, the perp catches up.",
            "ret_1(index) - ret_1(perp)", "f_index_lead", "ret", 1, DIR_CTL, "archive",
            live="no: needs bn_mark_price index_px in the bot"),
        Hyp("C11", "depth_imbalance_1pct", "dimb", "direction",
            "More resting notional on the bid within 1 % of mid than on the ask predicts a rise.",
            "(N_bid_1% - N_ask_1%) / (N_bid_1% + N_ask_1%), last bookDepth snapshot before T", "f_depth_imb_1",
            "ret", 1, DIR_CTL, "archive_depth",
            live="no: bot has no depth beyond L1 on Binance (bn_book_l5 is 5 levels, not +-1 %)"),
        Hyp("C12", "activity_predicts_vol", "actv", "volatility",
            "A surge in trade count predicts higher next-minute volatility beyond current volatility.",
            "z_60(log(1 + trade count))", "f_act_z", "vol", 1, VOL_CTL, "archive",
            live="partly: the bot's events_z counts quote updates, not trades (proxy available now)"),
        Hyp("C13", "vol_regime_shift", "vreg", "volatility",
            "Short-term volatility above its 4-hour level predicts higher volatility.",
            "log(rv_15 / rv_240), rv_n = mean abs 1m return over n bars", "f_vol_ratio", "vol", 1, VOL_CTL,
            "archive", live="yes (realised_vol_pct per bar)"),
        Hyp("C14", "oi_shock_vol", "oiv", "volatility",
            "A large absolute open-interest change predicts higher volatility.",
            "z_1440(abs(OI_X - OI_X-5min)), metrics row X usable from X + 6 min", "f_oi_shock", "vol", 1, VOL_CTL,
            "archive_metrics", live="no: open interest is not collected live (REST poll needed)"),
        Hyp("C15", "thin_book_vol", "thin", "volatility",
            "A thin book (low notional within 1 %) predicts higher volatility.",
            "-z_1440(log(N_bid_1% + N_ask_1%))", "f_thin_book", "vol", 1, VOL_CTL, "archive_depth",
            live="no: no +-1 % depth live"),
    ]


def _collector():
    return [
        Hyp("L01", "l5_imbalance", "l5imb", "direction",
            "A bid-heavy 5-level book predicts a rise.",
            "(bid_qty_sum_5 - ask_qty_sum_5) / (bid_qty_sum_5 + ask_qty_sum_5), last bn_book_l5 row before T",
            "f_l5_imb", "ret", 1, DIR_CTL, "collector", live="no: needs bn_book_l5 in the bot"),
        Hyp("L02", "microprice_deviation", "micro", "direction",
            "Microprice above mid predicts a rise.",
            "(microprice - mid) / (ask - bid), last bn_book_l5 row before T", "f_micro_dev", "ret", 1, DIR_CTL,
            "collector", live="no: needs bid/ask quantities (bn_book_ticker has them; the bot drops them)"),
        Hyp("L03", "spread_predicts_vol", "sprv", "spread",
            "A wide Binance quoted spread (z) predicts higher next-minute volatility.",
            "z_60(mean relative quoted spread of the bar, 10 s last quotes)", "f_spread_z", "vol", 1, VOL_CTL,
            "collector", live="yes (bar spread_mean from bn_book_ticker)"),
    ]


def _specific():
    return [
        Hyp("X01", "cfd_basis_reversion", "cfdbs", "direction",
            "A perp rich to the cTrader XAUUSD CFD mid (basis z) falls back.",
            "-z_240(1e4 (log perp close - log CFD mid at T))", "f_cfd_basis", "ret", 1, DIR_CTL, "cfd_tick",
            symbols=("XAUUSDT",), live="no: the bot reads one feature source (needs a cTrader + Binance join)"),
        Hyp("X02", "cfd_lead_1m", "cfdld", "direction",
            "When the CFD moved more than the perp in the last minute, the perp catches up.",
            "ret_1(CFD mid) - ret_1(perp)", "f_cfd_lead", "ret", 1, DIR_CTL, "cfd_tick", symbols=("XAUUSDT",),
            live="no: needs a cTrader + Binance join"),
        Hyp("X01", "cfd_basis_reversion", "cfdbs", "direction",
            "A perp rich to the cTrader BTCUSD CFD mid (basis z) falls back.",
            "-z_240(1e4 (log perp close - log CFD mid at T))", "f_cfd_basis", "ret", 1, DIR_CTL, "cfd_depth",
            symbols=("BTCUSDT",), live="no: needs a cTrader + Binance join"),
        Hyp("X02", "cfd_lead_1m", "cfdld", "direction",
            "When the BTCUSD CFD moved more than the perp in the last minute, the perp catches up.",
            "ret_1(CFD mid) - ret_1(perp)", "f_cfd_lead", "ret", 1, DIR_CTL, "cfd_depth", symbols=("BTCUSDT",),
            live="no: needs a cTrader + Binance join"),
        Hyp("E01", "btc_lead_1m", "btcld", "direction",
            "When BTCUSDT moved more than ETHUSDT in the last minute, ETHUSDT catches up.",
            "ret_1(BTCUSDT) - ret_1(ETHUSDT)", "f_btc_lead", "ret", 1, DIR_CTL, "archive", symbols=("ETHUSDT",),
            live="no: the bot reads one Binance symbol per traded symbol"),
        Hyp("E02", "eth_btc_ratio_reversion", "ebrev", "direction",
            "ETH rich to BTC (log ratio z over 4 h) falls back.",
            "-z_240(log ETH close - log BTC close)", "f_ethbtc_rev", "ret", 1, DIR_CTL, "archive",
            symbols=("ETHUSDT",), live="no: needs a second Binance symbol"),
    ]


def hypotheses(symbol):
    """The 20 registered hypotheses of the symbol, in registry order."""
    if symbol not in SYMBOLS:
        raise ValueError("symbol " + repr(symbol) + " is not registered: " + ", ".join(SYMBOLS))
    hs = _core() + _collector() + [h for h in _specific() if symbol in h.symbols]
    if len(hs) != 20 or len(set(h.key for h in hs)) != 20:
        raise AssertionError(symbol + ": expected 20 unique hypotheses, got " + str(len(hs)))
    return hs


BASELINE = Hyp("B00", "vol_clustering", "vclu", "volatility", "High volatility now means high volatility next "
               "(baseline: scored, never picked, not one of the 20).", "rv_15", "f_rv_15", "vol", 1, (), "archive")

# family -> roles it may fill (strategy construction rule, PREREGISTRATION.md section 6)
FAMILY_ROLES = dict(direction=("direction", "confirm"), volatility=("size",), activity=("size",),
                    spread=("filter",))
ROLE_ORDER = ("direction", "confirm", "filter", "size")


def by_key(symbol):
    return dict((h.key, h) for h in hypotheses(symbol))
