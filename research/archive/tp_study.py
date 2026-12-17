"""Take-profit study: the registered exits (baseline) against a take-profit at tp_r x the stop distance.

Rebuilds the features of a recorded factory run from the cached inputs (no downloads, the late tiers skipped),
takes the strategy spec and entry_z from that run's card.json, reproduces the recorded backtest (baseline, trade by
trade against the run's trades parquet) and then runs the take-profit variants with everything else unchanged.

    venv/bin/python -m research.archive.tp_study --symbol BTCUSDT \
        --run-dir /root/axioma-analytics/research/output/strategy_factory/BTCUSDT-20261122T184007Z --out OUT.json

Variants (backtest.simulate keywords): hilo (bar high / low, fill at the TP, stop first on a bar touching both),
hilo_tpfirst (TP first on such a bar: optimistic bound), through (the bar passes the TP by half a spread), close
(bar close only, exit at the close). Paired statistic: day-block bootstrap of variant minus baseline net bp/trade.
"""
import argparse
import json
import pathlib
import time

import numpy as np
import pandas as pd

from research.strategy_factory import backtest as BT
from research.strategy_factory import features as FE
from research.strategy_factory import registry as R
from research.strategy_factory import sources as SRC
from research.strategy_factory import strategy as ST

SEGMENTS = ("discovery", "validation", "test")
REASONS = ("take_profit", "stop", "time", "flip", "gap", "end")


def variants(tp_r):
    return dict(baseline=dict(),
                hilo=dict(tp_r=tp_r, tp_mode="hilo"),
                hilo_tpfirst=dict(tp_r=tp_r, tp_mode="hilo", tp_first=True),
                through=dict(tp_r=tp_r, tp_mode="through"),
                close=dict(tp_r=tp_r, tp_mode="close"))


def _daily(tr):
    w = tr["size"].to_numpy(float)
    d = pd.to_datetime(tr["day"]).to_numpy()
    return pd.DataFrame(dict(wn=w * tr["net_bp"].to_numpy(float), w=w, d=d)).groupby("d")[["wn", "w"]].sum()


def paired_diff(base, var, draws=R.BOOTSTRAP_DRAWS, seed=R.SEED):
    """Variant minus baseline net bp/trade; day-block bootstrap over the union of trading days."""
    a, b = _daily(base), _daily(var)
    days = a.index.union(b.index)
    a, b = a.reindex(days, fill_value=0.0), b.reindex(days, fill_value=0.0)
    idx = np.random.default_rng(seed).integers(0, len(days), size=(draws, len(days)))
    ma = a["wn"].to_numpy()[idx].sum(1) / a["w"].to_numpy()[idx].sum(1)
    mb = b["wn"].to_numpy()[idx].sum(1) / b["w"].to_numpy()[idx].sum(1)
    diff = mb - ma
    point = b["wn"].sum() / b["w"].sum() - a["wn"].sum() / a["w"].sum()
    return dict(diff_bp=float(point), lo90=float(np.quantile(diff, 1 - R.CI_LEVEL)),
                p05=float(np.quantile(diff, 0.05)), p95=float(np.quantile(diff, 0.95)),
                share_pos=float((diff > 0).mean()))


def summary(m, tr):
    keep = ("trades", "days", "hit_rate", "net_bp", "gross_bp", "cost_bp", "total_net_bp", "max_drawdown_bp",
            "avg_hold_bars", "sharpe_daily_ann")
    out = dict((k, m.get(k)) for k in keep)
    out["net_bp_lo90"] = (m.get("boot") or dict()).get("net_bp_lo")
    n = max(len(tr), 1)
    out["exit_share"] = dict((r, float((tr["reason"] == r).sum() / n)) for r in REASONS)
    out["tp_stop_same_bar"] = int(tr.attrs.get("tp_stop_same_bar", 0))
    return out


def reproduce(tr, rec_path):
    """Trade-by-trade comparison with a recorded trades parquet."""
    if not rec_path.exists():
        return dict(recorded=False)
    rec = pd.read_parquet(rec_path)
    same_n = len(rec) == len(tr)
    eq = same_n and all((rec[c].to_numpy() == tr[c].to_numpy()).all()
                        for c in ("entry_i", "exit_i", "side", "reason"))
    maxdiff = float(np.abs(rec["net_bp"].to_numpy() - tr["net_bp"].to_numpy()).max()) if same_n and len(tr) else None
    return dict(recorded=True, n_recorded=int(len(rec)), n_now=int(len(tr)), identical_trades=bool(eq),
                max_abs_net_diff_bp=maxdiff)


def run(symbol, run_dir, tp_r=2.0, log=print):
    t0 = time.time()
    run_dir = pathlib.Path(run_dir)
    card = json.loads((run_dir / "card.json").read_text())
    sp = card["strategy"]
    start, end = card["data"]["requested"]
    bn_spread = card["data"]["costs"]["binance"]["spread_bp_median_collected"]
    # late tiers skipped (late_end before late_start): the recorded picks are main-frame archive features
    src = SRC.load_all(symbol, start, end, download=False, log=log, late_end="2026-11-19")
    F = FE.build(src, symbol)
    seg = FE.segments(F)
    Fz = ST.signals(F, sp)
    log(f"features built in {time.time() - t0:.0f}s")
    out = dict(symbol=symbol, run_id=card["run_id"], tp_r=tp_r, entry_z=sp["entry_z"], hold_bars=sp["hold_bars"],
               stop_k=sp["stop_k"], primary_path=sp["primary_path"], segments=card["data"]["segments"],
               costs=card["data"]["costs"], results=dict(), reproduce=dict(), recorded=dict())
    for path in ("binance", "cfd"):
        for s in SEGMENTS:
            Fs = Fz[(seg == s).to_numpy()]
            trades = dict()
            for name, kw in variants(tp_r).items():
                m, tr = BT.run_segment(Fs, sp, symbol, path, sp["entry_z"], bn_spread, **kw)
                trades[name] = tr
                r = summary(m, tr)
                if name != "baseline":
                    r["vs_baseline"] = paired_diff(trades["baseline"], tr)
                out["results"].setdefault(path, dict()).setdefault(s, dict())[name] = r
            out["reproduce"].setdefault(path, dict())[s] = reproduce(
                trades["baseline"], run_dir / f"trades_{path}_{s}.parquet")
            rec = card["backtest"][path][s]
            out["recorded"].setdefault(path, dict())[s] = dict(
                trades=rec.get("trades"), net_bp=rec.get("net_bp"), net_bp_lo90=rec["boot"]["net_bp_lo"],
                hit_rate=rec.get("hit_rate"), total_net_bp=rec.get("total_net_bp"))
            b = out["results"][path][s]["baseline"]
            log(f"  {path} {s}: baseline {b['trades']} trades {b['net_bp']:+.3f} bp (recorded {rec.get('trades')} "
                f"{rec.get('net_bp'):+.3f}); 2R hilo {out['results'][path][s]['hilo']['net_bp']:+.3f} bp; "
                f"repro {out['reproduce'][path][s]}")
    out["runtime_s"] = round(time.time() - t0, 1)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="tp_study")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--tp-r", type=float, default=2.0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    res = run(a.symbol.upper(), a.run_dir, a.tp_r)
    pathlib.Path(a.out).write_text(json.dumps(res, indent=1, default=str) + "\n")
    print("wrote", a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
