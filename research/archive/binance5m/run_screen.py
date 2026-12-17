"""Binance 5-minute hypothesis screen on our own collector's data (pre-registered in
binance5m/hypotheses.py; protocol: pipeline/screen.py, unchanged).

    venv/bin/python -m research.archive.binance5m.run_screen [--start 2026-11-20] [--end NOW] [--symbols ...]
                                                     [--source auto|questdb|fabric] [--out DIR] [--smoke]

Bars come from QuestDB (last ~47 h) and Fabric market.bn_* (older), aggregated in SQL
(binance5m/bars.py). Writes research/output/screen_bn5m/ (gitignored):

* always: coverage_daily.csv, coverage.json, bars.parquet;
* underpowered (any symbol below MIN_FULL_DAYS full UTC days) and no --smoke: UNDERPOWERED.md
  only, nothing ranked or confirmed, exit status 3;
* powered: report.md, top_hypotheses.json, ranking.csv, discovery_scores.csv,
  holdout_scores_reference.csv, net_costs.csv (as run_screen.py, plus the BTCUSDT cost view);
* --smoke: the full machinery on whatever exists, written to screen_bn5m/smoke/ with SMOKE_ file
  names and a SMOKE banner in every file: it proves the pipeline, it is not evidence.

Read-only: QuestDB and Fabric get SELECTs only; axioma.db is not used.
"""
import argparse
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import config  # noqa: E402
from binance5m import bars as B  # noqa: E402
from research.archive.binance5m import coverage as C  # noqa: E402
from research.archive.binance5m import features as BF  # noqa: E402
from research.archive.binance5m import hypotheses as H  # noqa: E402
from pipeline import INSTRUMENT, screen  # noqa: E402
from pipeline import strategies as S  # noqa: E402
from pipeline.features import _rolling_z  # noqa: E402

DEFAULT_START = "2026-11-20"           # before the first collector row in Fabric (XAUUSDT, 2026-11-20 14:32)
SMOKE_BANNER = ("SMOKE RUN - pipeline check on too little data; NOT evidence, do not quote any number "
                "from it as a result.")
EXIT_UNDERPOWERED = 3
LIVE_REFERENCE = ("poc_reversion_4h_quote", 1)   # the live ax5m-bn rule: z of this signal, |z| > 1, hold 1 bar


def default_out():
    return config.OUTPUT_DIR / "screen_bn5m"


def _json(v):
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    return str(v)


def _f(v, fmt="{:+.3f}"):
    return "n/a" if v is None or (isinstance(v, float) and not np.isfinite(v)) else fmt.format(v)


# --- economics: the BTCUSDT net-of-cost view ----------------------------------------------------

def net_costs(hold, picks, tf=H.TF_BN5M, symbol=H.NET_COST_SYMBOL):
    """Taker test (screen.trade_test rules: z over tf.zwindow bars on holdout, |z| > 1, hold = horizon)
    on `symbol` for every return pick plus the live reference: gross, Binance taker (half the spread
    each way + the fee each way) and the ax5m-bn CFD cost (CFD_ROUND_TRIP_BP per round trip)."""
    d = hold[hold["symbol_id"] == symbol].sort_values(INSTRUMENT + ["slot_end"]).copy()
    todo = []
    for _, r in picks.iterrows():
        if H.BY_KEY[r["hypothesis"]].target == "ret":
            todo.append((r["hypothesis"], int(r["horizon_bars"]), "pick"))
    todo.append(LIVE_REFERENCE + ("live ax5m-bn rule (reference, not a pick)",))
    rows = []
    for key, k, role in todo:
        row = {"hypothesis": key, "horizon_bars": k, "role": role, "symbol": symbol, "trades": 0}
        if len(d):
            d["_z"] = _rolling_z(d[f"hyp_{key}"], tf.zwindow)
            gross = S.summarize(S.simulate_signal(d, "_z", 1.0, k, cost=False))
            half = S.summarize(S.simulate_signal(d, "_z", 1.0, k, cost=True))
            g, h = gross["avg_bps"], half["avg_bps"]
            row.update(trades=gross["trades"], gross_bp=g, binance_spread_bp=g - h,
                       binance_taker_net_bp=h - 2 * H.BINANCE_TAKER_FEE_BP,
                       cfd_net_bp=g - H.CFD_ROUND_TRIP_BP)
        rows.append(row)
    return pd.DataFrame(rows)


# --- report -----------------------------------------------------------------------------------

def report(result, ranked, final, costs, smoke):
    s, lines = result["split"], []
    lines += ["# Binance 5-minute hypothesis screen" + (" - SMOKE" if smoke else ""), ""]
    if smoke:
        lines += [f"**{SMOKE_BANNER}**", "", f"Power rule: {result['power']['notice']}", ""]
    w = result["window"]
    lines += [f"Pre-registered in `research/binance5m/hypotheses.py`. Data {w['start']} to {w['end']} UTC, "
              f"source {result['source']}.", "",
              f"Split at **{s['cut']}** ({int(s['fraction'] * 100)}% of bars with data in discovery; "
              f"{s['embargo_bars']}-bar embargo). Rank IC per {s['block_hours']} h block, t across blocks; "
              f"BH FDR {s['fdr']} on discovery; top {s['top']} tested once on holdout (Bonferroni).", "",
              "## Data", "", "| Symbol | Full UTC days | Bars with data | First day | Last day |",
              "|---|---|---|---|---|"]
    for c in result["coverage"]:
        lines.append(f"| {c['symbol']} | {c['full_days']} | {c['bars_with_data']} | {c['first_day']} | "
                     f"{c['last_day']} |")
    lines += ["", f"## Top {s['top']}", ""]
    if final.empty:
        lines += ["No hypothesis was picked.", ""]
    for i, p in enumerate(result["picks"], 1):
        lines += [f"### {i}. `{p['hypothesis']}` ({p['horizon_minutes']} min, {p['target']}) - {p['verdict']}", "",
                  f"**Claim:** {p['statement']}  ", f"**Mechanism:** {p['mechanism']}", "",
                  "| | IC | t | p (one-sided) | blocks |", "|---|---|---|---|---|",
                  f"| Discovery | {_f(p['ic'])} | {_f(p['t'], '{:.2f}')} | {_f(p['p'], '{:.4f}')} | {p['blocks']} |",
                  f"| Holdout | {_f(p['holdout_ic'])} | {_f(p['holdout_t'], '{:.2f}')} | "
                  f"{_f(p['holdout_p'], '{:.4f}')} | {p['holdout_blocks']} |", ""]
    lines += ["## Net of costs (BTCUSDT, holdout; never used to pick)", "",
              f"Binance taker: half the Binance spread each way + {H.BINANCE_TAKER_FEE_BP} bp fee each way. "
              f"ax5m-bn CFD: {H.CFD_ROUND_TRIP_BP} bp per round trip (cTrader BTCUSD spread); Binance prices "
              "stand in for the CFD's, so this is indicative only.", "",
              "| Hypothesis | Role | Hold | Trades | Gross bp | Binance taker net bp | CFD net bp |",
              "|---|---|---|---|---|---|---|"]
    for _, r in costs.iterrows():
        lines.append(f"| `{r['hypothesis']}` | {r['role']} | {int(r['horizon_bars']) * 5} min | {int(r['trades'])} | "
                     f"{_f(r.get('gross_bp'), '{:+.2f}')} | {_f(r.get('binance_taker_net_bp'), '{:+.2f}')} | "
                     f"{_f(r.get('cfd_net_bp'), '{:+.2f}')} |")
    lines += ["", "## Full discovery ranking", "",
              "| Rank | Hypothesis | Target | Horizon | IC | t | q | Same sign everywhere | Passed | Duplicate of | Picked |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in ranked.iterrows():
        dup = r.get("redundant_with")
        lines.append(f"| {r['rank']} | `{r['hypothesis']}` | {r['target']} | {int(r['horizon_bars']) * 5} min | "
                     f"{_f(r['ic'])} | {_f(r['t'], '{:.2f}')} | {_f(r['q'], '{:.4f}')} | {r['sign_consistent']} | "
                     f"{r['passed_discovery']} | {dup if isinstance(dup, str) else ''} | {r['picked']} |")
    lines += ["", "Baseline (scored, never picked): `vol_clustering`. See `discovery_scores.csv`."]
    if smoke:
        lines += ["", f"**{SMOKE_BANNER}**"]
    return "\n".join(lines) + "\n"


def underpowered_md(pw, window, source):
    lines = ["# Binance 5-minute hypothesis screen - NOT RUN (underpowered)", "",
             f"**{pw.notice()}**", "",
             f"Rule (pre-registered, `research/binance5m/hypotheses.py`): every symbol needs >= {pw.min_days} "
             f"full UTC days (>= {H.FULL_DAY_MIN_BARS} of 288 five-minute bars with data). Data read: "
             f"{window['start']} to {window['end']} UTC, source {source}.", "",
             "| Symbol | Full days | Still needed | First day with data | Last day | Ready at (UTC) |",
             "|---|---|---|---|---|---|"]
    for s in pw.symbols:
        lines.append(f"| {s['symbol']} | {s['full_days']} | {s['needed']} | {s['first_day']} | {s['last_day']} | "
                     f"{s['ready_at'] or 'now'} |")
    lines += ["", "Nothing was ranked or confirmed. `coverage_daily.csv` has the per-day bar counts. "
              "Use `--smoke` to exercise the pipeline (output labelled SMOKE, not evidence)."]
    return "\n".join(lines) + "\n"


# --- run --------------------------------------------------------------------------------------

def screen_frame(feats, hyps, frac, top, fdr, block_hours, tf):
    """pipeline.screen end to end, as run_screen.run does, tolerating an empty pick list."""
    feats = screen.add_hypothesis_signals(feats, hyps, tf=tf)
    block = pd.Timedelta(hours=block_hours)
    disc, hold, cut = screen.split(feats, frac, tf=tf)
    disc_table = screen.score(disc, hyps, block=block, tf=tf)
    ranked, picks = screen.select(disc_table, hyps, top=top, fdr=fdr, discovery=disc, tf=tf)
    hold_table = screen.score(hold, hyps, block=block, tf=tf)   # every hypothesis, reference only
    final = pd.DataFrame()
    if len(picks):
        confirmed = screen.confirm(hold, picks, hyps, block=block, tf=tf)
        econ = screen.economics(hold, picks, hyps, tf=tf)
        robust = screen.robustness(hold, picks, disc, hyps, block=block, tf=tf)
        final = (picks.merge(confirmed, on=["hypothesis", "horizon_bars"]).merge(econ, on="hypothesis")
                 .merge(robust, on="hypothesis"))
    return disc, hold, cut, disc_table, hold_table, ranked, picks, final


def _load(start, end, symbols, source, out, log):
    """bars + coverage files; returns (bars, power, coverage dict, seconds)."""
    t0 = time.monotonic()
    log(f"loading Binance bars {start} .. {end} UTC ({', '.join(symbols)})")
    bars = B.load_bars(start, end, symbols, source=source, log=log)
    return bars, time.monotonic() - t0


def _coverage(bars, symbols, end, out, window, src_label, seconds):
    day_table = C.daily(bars, end)
    pw = C.power(day_table, symbols, end)
    day_table.to_csv(out / "coverage_daily.csv", index=False)
    per_sym = []
    for s in pw.symbols:
        n = int(bars.loc[bars["symbol_id"] == s["symbol"], "has_data"].sum()) if len(bars) else 0
        per_sym.append({**s, "bars_with_data": n})
    cov = {"window": window, "source": src_label, "min_full_days": pw.min_days,
           "full_day_min_bars": H.FULL_DAY_MIN_BARS, "powered": pw.ok, "notice": pw.notice(),
           "ready_at": pw.ready_at, "symbols": per_sym, "load_seconds": round(seconds, 1)}
    (out / "coverage.json").write_text(json.dumps(cov, indent=2, default=_json))
    return pw, cov, per_sym


def run(start=DEFAULT_START, end=None, symbols=H.SYMBOLS, source=None, out=None, smoke=False,
        frac=H.SPLIT, top=H.TOP, fdr=H.FDR, block_hours=None, log=print, bars=None):
    """Returns a dict whose `status` is "underpowered", "smoke" or "screened". `bars` skips loading (tests)."""
    tf = H.TF_BN5M
    t_start = time.monotonic()
    if end is None:
        end = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("5min")
    end = pd.Timestamp(end)
    if end.tzinfo is not None:
        end = end.tz_convert("UTC").tz_localize(None)
    start = pd.Timestamp(start)
    out = pathlib.Path(out or default_out())
    out.mkdir(parents=True, exist_ok=True)
    block_hours = tf.block_hours if block_hours is None else block_hours
    window = {"start": str(start), "end": str(end)}
    src_label = source or "auto (env AXIOMA_RESEARCH_SOURCE)"

    seconds = 0.0
    if bars is None:
        bars, seconds = _load(start, end, symbols, source, out, log)
    if len(bars):
        bars.drop(columns=["source"], errors="ignore").to_parquet(out / "bars.parquet", index=False)
    pw, cov, per_sym = _coverage(bars, symbols, end, out, window, src_label, seconds)
    log(f"loaded {len(bars)} bar rows in {seconds:.1f} s")
    log(pd.DataFrame(per_sym).to_string(index=False))
    log(pw.notice())

    stale = out / "UNDERPOWERED.md"
    if not pw.ok and not smoke:
        stale.write_text(underpowered_md(pw, window, src_label))
        log(f"wrote {stale} (nothing ranked, nothing confirmed)")
        return {"status": "underpowered", "power": pw, "coverage": cov, "out": out}
    if pw.ok and stale.exists():
        stale.unlink()

    dest = out / "smoke" if smoke else out
    dest.mkdir(parents=True, exist_ok=True)
    hyps = H.HYPOTHESES
    feats = BF.build_features(bars, tf)
    disc, hold, cut, disc_table, hold_table, ranked, picks, final = screen_frame(
        feats, hyps, frac, top, fdr, block_hours, tf)
    costs = net_costs(hold, picks, tf)
    recs = []
    if len(final):
        for r in final.replace({np.nan: None}).to_dict(orient="records"):
            h = H.BY_KEY[r["hypothesis"]]
            r.update(statement=h.statement, mechanism=h.mechanism, control=h.control,
                     horizon_minutes=tf.minutes(r["horizon_bars"]))
            recs.append(r)
    mode = "SMOKE" if smoke else "screen"
    result = {"mode": mode, "banner": SMOKE_BANNER if smoke else None, "window": window, "source": src_label,
              "power": {"ok": pw.ok, "notice": pw.notice()},
              "split": {"cut": str(cut), "fraction": frac, "embargo_bars": tf.embargo_bars,
                        "block_hours": block_hours, "fdr": fdr, "top": top},
              "timeframe": {**tf.to_dict(), "hypotheses": len(hyps), "baselines": sum(h.baseline for h in hyps)},
              "coverage": per_sym, "picks": recs,
              "net_costs": costs.replace({np.nan: None}).to_dict(orient="records")}
    tag = "SMOKE_" if smoke else ""
    disc_table.assign(mode=mode).to_csv(dest / f"{tag}discovery_scores.csv", index=False)
    hold_table.assign(mode=mode).to_csv(dest / f"{tag}holdout_scores_reference.csv", index=False)
    ranked.assign(mode=mode).to_csv(dest / f"{tag}ranking.csv", index=False)
    costs.assign(mode=mode).to_csv(dest / f"{tag}net_costs.csv", index=False)
    (dest / f"{tag}top_hypotheses.json").write_text(json.dumps(result, indent=2, default=_json))
    (dest / f"{tag}report.md").write_text(report(result, ranked, final, costs, smoke))

    if smoke:
        log("")
        log(SMOKE_BANNER)
    log(f"split at {cut}: discovery {int(disc['has_data'].sum())} bars with data, "
        f"holdout {int(hold['has_data'].sum())}")
    if len(ranked):
        log(ranked[["rank", "hypothesis", "target", "horizon_bars", "ic", "t", "q", "sign_consistent",
                    "passed_discovery", "picked"]].to_string(index=False, float_format="%.4f"))
    if len(final):
        log(final[["hypothesis", "horizon_bars", "ic", "holdout_ic", "holdout_t", "holdout_p", "verdict"]]
            .to_string(index=False, float_format="%.4f"))
    else:
        log("no picks")
    log(costs.to_string(index=False, float_format="%.2f"))
    log(f"wrote {dest} ({time.monotonic() - t_start:.1f} s total)")
    return {"status": "smoke" if smoke else "screened", "power": pw, "coverage": cov, "out": dest,
            "result": result, "ranked": ranked, "final": final, "costs": costs}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", default=DEFAULT_START, help="UTC start (default 2026-11-20)")
    p.add_argument("--end", default=None, help="UTC end, exclusive (default: now, floored to 5 min)")
    p.add_argument("--symbols", nargs="+", default=list(H.SYMBOLS), choices=list(H.SYMBOLS))
    p.add_argument("--source", choices=["auto", "questdb", "fabric"], default=None,
                   help="default: env AXIOMA_RESEARCH_SOURCE, else auto")
    p.add_argument("--out", default=None, help="default: research/output/screen_bn5m")
    p.add_argument("--smoke", action="store_true", help="run on whatever exists; output labelled SMOKE, not evidence")
    p.add_argument("--block-hours", type=float, default=None, help="default 4 (the registered block)")
    a = p.parse_args(argv)
    r = run(a.start, a.end, tuple(a.symbols), a.source, a.out, a.smoke, block_hours=a.block_hours)
    return EXIT_UNDERPOWERED if r["status"] == "underpowered" else 0


if __name__ == "__main__":
    sys.exit(main())
