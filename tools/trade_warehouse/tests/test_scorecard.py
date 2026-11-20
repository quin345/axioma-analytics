"""Verdict rules and sample planning."""
import math

import numpy as np
import pandas as pd

from tools.trade_warehouse.scorecard import RULES, instance_table, min_edge, n_target, summarize, verdict


def fake(n, mean, sd, days, tf="1m", seed=1):
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 1, n)
    x = (x - x.mean()) / x.std(ddof=1) * sd + mean
    day = [f"2026-12-{1 + i % days:02d}" for i in range(n)]
    cols = {c: 0.0 for c in ("signal_edge", "entry_delay", "entry_spread", "entry_slip", "exit_delay", "exit_spread",
                             "exit_slip", "early_exit", "feed_basis", "fx_rounding", "commission", "swap", "price_bp",
                             "hold_s", "lat_decision_ms", "lat_entry_fill_ms", "lat_exit_fill_ms")}
    return pd.DataFrame({"net_bp": x, "day": day, "pnl_net": x, "reason": "time", "instance": "axT", "timeframe": tf,
                         "run_id": 1, **cols})


def v(df, **kw):
    return verdict(summarize(df), tf=df["timeframe"].iloc[0], **kw)[0]


def test_n_target_formula():
    assert n_target(24.4) == math.ceil(((1.2816 + 0.8416) * 24.4 / 2.0) ** 2)
    assert n_target(1.0) == n_target(RULES.sd_floor_bp)
    assert min_edge("1m") == 2.0 and math.isclose(min_edge("1h"), 2.0 * math.sqrt(60))


def test_below_minimum_sample_is_need_more_data():
    assert v(fake(29, -50, 5, 10)) == "NEED MORE DATA"
    assert v(fake(500, -50, 5, 4)) == "NEED MORE DATA"


def test_clear_loss_is_drop_and_clear_gain_is_continue():
    assert v(fake(100, -8, 20, 6)) == "DROP"
    assert v(fake(100, 8, 20, 6)) == "CONTINUE"


def test_powered_null_is_drop():
    sd = 20
    n = n_target(sd)
    assert v(fake(n + 10, 0.2, sd, 8)) == "DROP"
    assert v(fake(n // 3, 0.2, sd, 8)) == "NEED MORE DATA"


def test_calendar_cap():
    assert v(fake(60, -0.5, 40, 30)) == "DROP"
    assert v(fake(60, 0.5, 40, 29)) == "NEED MORE DATA"


def test_instance_table_has_one_row_per_instance():
    a, b = fake(40, 1, 20, 5), fake(40, -1, 20, 5, seed=2)
    b["instance"] = "axU"
    t = instance_table(pd.concat([a, b]))
    assert list(t["instance"]) == ["axT", "axU"] and {"verdict", "n_target", "eta_trading_days"} <= set(t.columns)
