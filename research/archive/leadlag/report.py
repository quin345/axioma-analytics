"""report.md + PNGs + machine-readable results for a run (called by run.py)."""
import json
import pathlib

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

INTERPRETATION = pathlib.Path(__file__).resolve().parent / "INTERPRETATION.md"


def _f(x, nd=3):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/a"
    if isinstance(x, np.ndarray):
        x = x.tolist()
    if isinstance(x, (tuple, list)):
        return "[" + ", ".join(_f(v, nd) for v in x) + "]"
    if isinstance(x, (int, np.integer)):
        return str(int(x))
    return f"{x:.{nd}f}"


def _md(df, floatfmt=3):
    if df is None or len(df) == 0:
        return "_(none)_\n"
    d = df.copy()
    cols = list(d.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in d.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, (float, np.floating)):
                cells.append("n/a" if not np.isfinite(v) else (f"{v:.2e}" if 0 < abs(v) < 1e-3 else f"{v:.{floatfmt}f}"))
            elif isinstance(v, tuple):
                cells.append(_f(v))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, pd.DataFrame):
        return o.to_dict(orient="records")
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return o.item()
    return o


# --- plots ------------------------------------------------------------------------------

def plot_coverage(R, out):
    cov, clk = R["coverage"], R["clock"]
    fig, ax = plt.subplots(1, 2, figsize=(12, 3.6))
    ax[0].bar(cov["day"].astype(str), cov["joint_hours"])
    ax[0].set_title("Joint session hours per day (both venues quoting)")
    ax[0].tick_params(axis="x", rotation=60)
    d = clk["day"].astype(str)
    for c, lab in (("ingest_lag_min_s", "min"), ("ingest_lag_p50_s", "p50"), ("ingest_lag_p99_s", "p99")):
        ax[1].plot(d, clk[c], marker="o", label=lab)
    ax[1].set_yscale("log")
    ax[1].set_title("CFD: ingestion_time() - broker stamp (s)")
    ax[1].legend()
    ax[1].tick_params(axis="x", rotation=60)
    fig.tight_layout()
    fig.savefig(out / "coverage_clock.png", dpi=110)
    plt.close(fig)


def plot_xcorr(R, out):
    X = R["xcorr"]
    fig, axes = plt.subplots(1, len(X), figsize=(4 * len(X), 3.4))
    for ax, (step, s) in zip(np.atleast_1d(axes), X.items()):
        lim = 3 if step <= 0.25 else (15 if step <= 1 else 60)
        m = np.abs(s["lags_s"]) <= lim
        ax.fill_between(s["lags_s"][m], s["rho_lo"][m], s["rho_hi"][m], alpha=0.3)
        ax.plot(s["lags_s"][m], s["rho"][m], marker="." if step >= 1 else None)
        ax.axvline(0, color="k", lw=0.5)
        ax.set_title(f"{step:g} s grid: peak {s['peak_lag_s']:+.2f} s")
        ax.set_xlabel("lag (s), > 0 = Binance leads")
    np.atleast_1d(axes)[0].set_ylabel("corr(r_Binance(t), r_CFD(t+lag))")
    fig.tight_layout()
    fig.savefig(out / "xcorr.png", dpi=110)
    plt.close(fig)


def plot_hy(R, out):
    s = R["hy"]["main"]
    fig, ax = plt.subplots(1, 2, figsize=(12, 3.8))
    for a, lim in zip(ax, (2.0, 60.0)):
        m = np.abs(s["lags_s"]) <= lim
        a.fill_between(s["lags_s"][m], s["rho_lo"][m], s["rho_hi"][m], alpha=0.3)
        a.plot(s["lags_s"][m], s["rho"][m], label=f"Binance vs CFD ({R['args']['broker']})")
        ctl = R.get("control")
        if ctl:
            c = ctl["hy"]
            mc = np.abs(c["lags_s"]) <= lim
            a.plot(c["lags_s"][mc], c["rho"][mc], label=f"control: acgmarkets vs icmarketssc ({ctl['day']})", alpha=0.8)
        live = (R.get("live") or {}).get("proxy_vs_l1")
        a.axvline(0, color="k", lw=0.5)
        a.set_xlabel("lag l (s), > 0 = first series leads")
        a.set_title(f"Normalised HY covariance, |l| <= {lim:g} s")
    ax[0].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "hy.png", dpi=110)
    plt.close(fig)
    st = R["hy"]["stability"]
    if len(st):
        fig, ax = plt.subplots(1, 2, figsize=(12, 3.6), gridspec_kw={"width_ratios": [3, 1]})
        for a, kind in zip(ax, ("day", "session")):
            d = st[st["kind"] == kind]
            y = d["peak_lag_s"].to_numpy()
            a.errorbar(d["group"], y, yerr=[y - d["peak_ci_lo"], d["peak_ci_hi"] - y], fmt="o", capsize=3)
            a.axhline(0, color="k", lw=0.5)
            a.set_title(f"HY peak lag by {kind} (95% block-bootstrap CI)")
            a.tick_params(axis="x", rotation=60)
        ax[0].set_ylabel("peak lag (s), > 0 = Binance leads")
        fig.tight_layout()
        fig.savefig(out / "hy_stability.png", dpi=110)
        plt.close(fig)


def plot_events(R, out):
    E = R.get("events") or {}
    if not E:
        return
    fig, ax = plt.subplots(1, 2, figsize=(12, 3.8))
    for a, trig in zip(ax, ("binance", "cfd")):
        for (tg, thr), s in E.items():
            if tg != trig or "resp_mean" not in s:
                continue
            off = s["offsets_s"]
            m = off <= 20
            a.plot(off[m], s["trigger_path"][m], ls="--", label=f"{trig} (trigger) >{thr:g} bp, n={s['n']}")
            a.fill_between(off[m], s["resp_lo"][m], s["resp_hi"][m], alpha=0.25)
            a.plot(off[m], s["resp_mean"][m], label=f"{'cfd' if trig == 'binance' else 'binance'} (response)")
        a.axvline(0, color="k", lw=0.5)
        a.axvline(-1, color="grey", lw=0.5, ls=":")
        a.set_title(f"Large 1 s moves on {trig}: signed path from t-1 s (bp)")
        a.set_xlabel("seconds from the end of the trigger's 1 s move")
        a.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(out / "events.png", dpi=110)
    plt.close(fig)
    T = R.get("trade_events") or {}
    if T:
        fig, ax = plt.subplots(1, len(T), figsize=(6 * len(T), 3.6))
        for a, (name, s) in zip(np.atleast_1d(ax), T.items()):
            off = s["offsets_s"]
            m = off <= 30
            a.fill_between(off[m], s["cfd_lo"][m], s["cfd_hi"][m], alpha=0.25)
            a.plot(off[m], s["cfd"][m], label="CFD mid")
            a.plot(off[m], s["bn"][m], label="Binance mid")
            a.axvline(0, color="k", lw=0.5)
            a.set_title(f"Binance taker events '{name}' (n={s['n']}): signed path (bp)")
            a.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(out / "trade_events.png", dpi=110)
        plt.close(fig)


def plot_flow(R, out):
    F = R.get("flow")
    if F is None or not len(F):
        return
    d = F[F["target_venue"] == "cfd"]
    piv = d.pivot_table(index="w", columns="h_s", values="beta_t")
    if piv.empty or not np.isfinite(piv.to_numpy()).any():
        return                                   # too few hour clusters for a t (short live runs)
    fig, ax = plt.subplots(figsize=(7, 0.32 * len(piv) + 1.5))
    lim = max(3, np.nanmax(np.abs(piv.to_numpy())))
    im = ax.imshow(piv.to_numpy(), cmap="RdBu_r", vmin=-lim, vmax=lim, aspect="auto")
    ax.set_yticks(range(len(piv)), piv.index)
    ax.set_xticks(range(len(piv.columns)), [f"{c}s" for c in piv.columns])
    for i in range(piv.shape[0]):
        for j in range(piv.shape[1]):
            ax.text(j, i, f"{piv.iat[i, j]:.1f}", ha="center", va="center", fontsize=7)
    ax.set_xlabel("forward horizon of the CFD return")
    ax.set_title("Incremental t (OLS, cluster-by-hour SE), CFD target")
    fig.colorbar(im)
    fig.tight_layout()
    fig.savefig(out / "flow_t.png", dpi=110)
    plt.close(fig)


def plot_vecm(R, out):
    V = R.get("vecm") or {}
    d = V.get(1.0)
    if d is None or not len(d):
        return
    fig, ax = plt.subplots(figsize=(10, 3.4))
    x = np.arange(len(d))
    ax.vlines(x, d["is_bn_lo"], d["is_bn_hi"], lw=6, alpha=0.6, label="Hasbrouck IS bounds (Binance)")
    ax.plot(x, d["cs_bn"], "ko", label="Gonzalo-Granger CS (Binance)")
    ax.set_xticks(x, [s[:13] for s in d["start"]], rotation=60, fontsize=7)
    ax.set_ylim(-0.05, 1.05)
    ax.axhline(0.5, color="grey", lw=0.5)
    ax.set_title("Price discovery share of Binance per segment (1 s VECM)")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "vecm.png", dpi=110)
    plt.close(fig)


def plot_gaps(R, out):
    g = R.get("gaps")
    if g is None or not len(g):
        return
    fig, ax = plt.subplots(figsize=(4.8, 4.2))
    for k, d in g.groupby("kind"):
        ax.scatter(d["binance_move_bp"], d["cfd_gap_bp"], label=k)
    lim = np.nanmax(np.abs(g[["binance_move_bp", "cfd_gap_bp"]].to_numpy())) * 1.1
    ax.plot([-lim, lim], [-lim, lim], "k:", lw=0.7)
    ax.set_xlabel("Binance move over the CFD closure (bp)")
    ax.set_ylabel("CFD reopening gap (bp)")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "gaps.png", dpi=110)
    plt.close(fig)


# --- markdown ---------------------------------------------------------------------------

def verdict(R):
    lines = []
    hm = R.get("hy", {}).get("main")
    if hm:
        lo, hi = hm["peak_ci_s"]
        who = "Binance leads" if lo > 0 else ("the CFD leads" if hi < 0 else "no lead distinguishable from 0")
        lines.append(f"* **Price lead-lag (HY, tick level):** peak at {hm['peak_lag_s'] * 1000:+.0f} ms "
                     f"(95% CI {lo * 1000:+.0f}..{hi * 1000:+.0f} ms), LLR(+-2 s) = {_f(hm['llr_2s'], 4)} -> **{who}** "
                     f"on the stamped clocks.")
    ctl = R.get("control")
    if ctl:
        c = ctl["hy"]
        lines.append(f"* **Noise floor (acgmarkets vs icmarketssc, {ctl['day']}):** HY peak {c['peak_lag_s'] * 1000:+.0f} ms "
                     f"(CI {c['peak_ci_s'][0] * 1000:+.0f}..{c['peak_ci_s'][1] * 1000:+.0f} ms), LLR(+-2 s) {_f(c['llr_2s'], 3)}.")
    V = (R.get("vecm") or {}).get(1.0)
    if V is not None and len(V):
        lines.append(f"* **Price discovery (1 s VECM, median over {len(V)} segments):** Binance IS in "
                     f"[{V.is_bn_lo.median():.2f}, {V.is_bn_hi.median():.2f}], CS {V.cs_bn.median():.2f}; "
                     f"cointegrated in {int(V.coint.sum())}/{len(V)} segments.")
    F = R.get("flow")
    if F is not None and len(F):
        d = F[(F.target_venue == "cfd") & ~F.baseline]
        for label, m in (("Price lead H-LL1 (Binance return -> CFD, beyond CFD lags)", d.family == "LL"),
                         ("Order flow H-OF* (beyond Binance and CFD lags)", d.family.str.startswith("OF"))):
            x = d[m]
            if not len(x):
                continue
            if not np.isfinite(x["beta_t"]).any():
                lines.append(f"* **{label}:** not scored: fewer than {10} hour clusters (need more live data).")
                continue
            n_bh = int((x["q_bh_all"] <= 0.10).sum())
            n_holm = int((x["p_holm_all"] <= 0.05).sum())
            best = x.sort_values("beta_t", ascending=False).iloc[0]
            oos = ""
            if "d_r2" in x and np.isfinite(best.get("d_r2", np.nan)):
                oos = (f", OOS dR2 {best['d_r2']:.2e} (better on {best['frac_days_better']:.0%} of test days), "
                       f"OOS IC {best['oos_ic']:.3f}")
            lines.append(f"* **{label}:** {n_bh}/{len(x)} tests pass BH q <= 0.10, {n_holm} pass Holm 0.05. Best: "
                         f"{best['w']} -> {int(best['h_s'])} s, {best['beta_bp_per_sd']:.3f} bp per s.d., "
                         f"t = {best['beta_t']:.1f}, partial IC {best['pic']:.3f}{oos}.")
    E = pd.concat([x for x in (R.get("econ"), R.get("econ_ll")) if x is not None and len(x)], ignore_index=True) \
        if any(x is not None and len(x) for x in (R.get("econ"), R.get("econ_ll"))) else None
    if E is not None and len(E):
        e0 = E[E.latency_s == 0]
        best = e0.sort_values("net_bp", ascending=False).iloc[0]
        sig = e0[(e0.net_bp > 0) & (e0.net_t > 2)]
        lines.append(f"* **Economics (walk-forward test days, CFD taker, half the observed spread each side):** "
                     f"{len(sig)} of {len(e0)} zero-latency strategies have net > 0 with t > 2. Highest mean net: "
                     f"{best['signal']} -> {int(best['h_s'])} s, {best['net_bp']:+.2f} bp/trade (t = {best['net_t']:.2f}, "
                     f"{int(best['trades'])} trades); gross edges are {e0.gross_bp.min():.2f}..{e0.gross_bp.max():.2f} bp "
                     f"against a median round-trip cost of {e0.cost_bp.median():.2f} bp.")
    return "\n".join(lines)


def write(R, out):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    plot_coverage(R, out)
    if "xcorr" in R:
        plot_xcorr(R, out)
    if "hy" in R:
        plot_hy(R, out)
    plot_events(R, out)
    plot_flow(R, out)
    plot_vecm(R, out)
    plot_gaps(R, out)
    for name in ("coverage", "clock", "gaps", "flow", "econ", "econ_ll"):
        if isinstance(R.get(name), pd.DataFrame):
            R[name].to_csv(out / f"{name}.csv", index=False)
    if "hy" in R:
        R["hy"]["variants"].to_csv(out / "hy_variants.csv", index=False)
        R["hy"]["stability"].to_csv(out / "hy_stability.csv", index=False)
    (out / "results.json").write_text(json.dumps(_jsonable({k: v for k, v in R.items() if k not in ("flow",)}),
                                                 indent=1, default=str))

    a = R["args"]
    L = [f"# Binance XAUUSDT vs cTrader XAUUSD CFD: lead-lag and order flow\n",
         f"Run: `{a['start']}` .. `{a['end']}`, source `{a['source']}`, broker `{a['broker']}`, "
         f"CFD stamp policy `{a['dup_policy']}`, {a['n_boot']} bootstrap draws. "
         f"Binance price: {R['bn_label']}. Lag sign: **positive = Binance leads**.\n",
         "## Verdict (rule-generated from this run's numbers)\n", verdict(R), "\n"]
    if INTERPRETATION.exists():
        L += [INTERPRETATION.read_text(), "\n"]
    L += ["## 1. Data coverage and clocks\n",
          f"Joint session: both venues quoting with no gap > 30 s, outside 21:50-23:10 UTC; "
          f"{R['n_intervals']} intervals, {R['coverage']['joint_hours'].sum():.1f} hours. "
          f"Median CFD spread {R['cfd_spread_usd_median']:.3f} USD = {R['cfd_spread_bp_median']:.3f} bp. "
          f"Missing Binance archive days: {R['missing_archive_days'] or 'none'}.\n",
          _md(R["coverage"], 1), "\n![coverage](coverage_clock.png)\n",
          "CFD clock diagnostics per day (`ingest_lag` = Kusto ingestion_time() - broker stamp; "
          "`dup_stamp` = rows whose stamp repeats the previous row's, `price_moved` = ...and the mid changed):\n",
          _md(R["clock"], 3)]
    if "xcorr" in R:
        rows = [{"grid_s": k, "peak_lag_s": s["peak_lag_s"], "peak_ci_s": s["peak_ci_s"], "peak_rho": s["peak_rho"],
                 "rho_0": s["rho0"], "P(peak>0)": s["p_peak_pos"], "P(peak<0)": s["p_peak_neg"],
                 "llr_1s": s.get("llr_1s", np.nan), "llr_5s": s.get("llr_5s", np.nan),
                 "llr_60s": s.get("llr_60s", np.nan), "hours": s["n_blocks"]} for k, s in R["xcorr"].items()]
        L += ["\n## 2. Cross-correlation on grids\n",
              "Previous-tick sampling, lags +-60 s, 95% hour-block bootstrap CIs (peak lag CI = percentiles of the "
              "bootstrap argmax). LLR = sum rho^2 at positive lags / at negative lags within the window.\n",
              _md(pd.DataFrame(rows), 4), "\n![xcorr](xcorr.png)\n"]
    if "hy" in R:
        m = R["hy"]["main"]
        L += ["\n## 3. Hayashi-Yoshida on asynchronous ticks\n",
              "HY covariance divided by sqrt(RV_Binance x RV_CFD). This normalisation is NOT bounded by 1 (each "
              "X interval is paired with every overlapping Y interval, so the overlap spans exceed the interval), "
              "so read the shape and the peak location, not the level. "
              f"Lag grid 50 ms to +-10 s, then 1 s to +-60 s. Peak {m['peak_lag_s'] * 1000:+.0f} ms, "
              f"95% CI {_f(np.array(m['peak_ci_s']) * 1000, 0)} ms, peak rho {m['peak_rho']:.3f}, rho(0) {m['rho0']:.3f}. "
              f"LLR(+-1 s) {_f(m['llr_1s'], 4)} CI {_f(m['llr_1s_ci'], 4)}; LLR(+-2 s) {_f(m['llr_2s'], 4)} "
              f"CI {_f(m['llr_2s_ci'], 4)}; LLR(+-10 s) {_f(m['llr_10s'], 4)} CI {_f(m['llr_10s_ci'], 4)}.\n",
              "\n![hy](hy.png)\n", "\n### Robustness (clock policies, proxies, shifts; +-3 s grid, 25 ms)\n",
              _md(R["hy"]["variants"], 4), "\n### Stability by day and by session\n",
              _md(R["hy"]["stability"], 3), "\n![stability](hy_stability.png)\n"]
    ctl = R.get("control")
    L += ["\n## 4. Calibration control: two brokers, same instrument\n"]
    if ctl:
        c = ctl["hy"]
        L += [f"{ctl['day']}, {ctl['hours']:.1f} joint hours; positive lag = acgmarkets leads icmarketssc. "
              f"HY peak {c['peak_lag_s'] * 1000:+.0f} ms (CI {_f(np.array(c['peak_ci_s']) * 1000, 0)}), "
              f"peak rho {c['peak_rho']:.3f}, rho(0) {c['rho0']:.3f}, LLR(+-2 s) {_f(c['llr_2s'], 3)} "
              f"CI {_f(c['llr_2s_ci'], 3)}. xcorr 100 ms peak {ctl['xcorr'][0.1]['peak_lag_s']:+.2f} s, "
              f"1 s peak {ctl['xcorr'][1.0]['peak_lag_s']:+.2f} s. Mid difference acg-icm (USD) p1/p50/p99: "
              f"{_f(list(ctl['mid_diff_usd'].values()), 3)}; median spreads {ctl['spread_usd']}.\n"]
    else:
        L += ["_Control day not available._\n"]
    V = R.get("vecm") or {}
    if V:
        L += ["\n## 5. Price discovery (VECM)\n",
              "Per contiguous joint segment >= 2 h, y = 1e4 x [log CFD mid, log Binance mid], restricted constant, "
              "lag order by BIC on the first segment. IS bounds from the two Cholesky orderings.\n"]
        for step, d in V.items():
            if len(d):
                L += [f"\n**{step:g} s sampling** (k_ar_diff = {d.k_ar_diff.iloc[0]}): medians IS_Binance "
                      f"[{d.is_bn_lo.median():.3f}, {d.is_bn_hi.median():.3f}], IS_CFD [{d.is_cfd_lo.median():.3f}, "
                      f"{d.is_cfd_hi.median():.3f}], CS_Binance {d.cs_bn.median():.3f}, beta2 {d.beta2.median():.4f}.\n",
                      _md(d[["start", "hours", "coint", "trace_r0", "crit95_r0", "beta2", "alpha_cfd", "alpha_bn",
                             "is_bn_lo", "is_bn_hi", "cs_bn"]], 3)]
        L += ["\n![vecm](vecm.png)\n"]
    E = R.get("events") or {}
    if E:
        rows = [{"trigger": k[0], "threshold_bp": k[1], "events": s["n"], "trigger_move_bp": s.get("trig_move_bp"),
                 "response_at_0_share": s.get("resp_at_0_share"), "response_at_60s_share": s.get("resp_final_share"),
                 "t50_s": s.get("t50_s"), "t90_s": s.get("t90_s")} for k, s in E.items()]
        L += ["\n## 6. Event study\n",
              "Trigger: |1 s move| above threshold on one venue (100 ms scan, 30 s de-clustering). Response: the other "
              "venue's signed move from t-1 s; shares are relative to the trigger's 1 s move; t50/t90 = first offset "
              "where the response reaches 50%/90% of its 60 s value.\n", _md(pd.DataFrame(rows), 3),
              "\n![events](events.png)\n"]
        T = R.get("trade_events") or {}
        if T:
            rows = []
            for name, s in T.items():
                off = s["offsets_s"]
                at = lambda arr, x: float(arr[np.argmin(np.abs(off - x))])  # noqa: E731
                rows.append({"event": name, "n": s["n"], **{f"cfd_{x}s": at(s["cfd"], x) for x in (0.5, 1, 5, 30, 60)},
                             **{f"bn_{x}s": at(s["bn"], x) for x in (0.5, 1, 5, 30, 60)}})
            L += ["\nH-OF2 event view: signed mid change (bp) after Binance top-1% taker orders / sweeps (>= 3 levels), "
                  "from the event time:\n", _md(pd.DataFrame(rows), 3), "\n![trade events](trade_events.png)\n"]
    F = R.get("flow")
    if F is not None and len(F):
        cols = ["key", "w", "h_s", "n_blocks", "ic", "ic_t", "pic", "pic_t", "beta_bp_per_sd", "beta_t", "beta_p",
                "q_bh_all", "p_holm_all", "q_bh_family", "oos_days", "d_r2", "frac_days_better", "oos_ic", "oos_ic_t"]
        d = F[F.target_venue == "cfd"]
        cols = [c for c in cols if c in d.columns]
        L += ["\n## 7. Predictive hypotheses (H-LL1, H-OF1, H-OF2, H-OF4a)\n",
              f"1 s decision grid ({R['flow_rows']} points). Target: CFD log-mid change (bp) over h. "
              "`ic`/`ic_t`: block rank IC (1 h blocks) and t across blocks; `pic`: partial rank IC after "
              "regressing signal and target on the controls; `beta_t`/`beta_p`: OLS slope per s.d. of the signal with "
              "lagged Binance and CFD returns (1/5/30/60 s) as controls (H-LL1: CFD lags only), cluster-by-hour SE, "
              "one-sided toward the pre-registered sign; `q_bh_all`/`p_holm_all` over every non-baseline CFD test; "
              "`d_r2`: walk-forward (expanding, by day) OOS R^2 gain of controls+signal over controls only; "
              "`oos_ic`: OOS rank IC of the incremental prediction.\n",
              "\n**Top 15 by incremental t:**\n", _md(d.sort_values("beta_t", ascending=False)[cols].head(15), 4),
              "\n![flow](flow_t.png)\n",
              "\n<details><summary>All CFD tests</summary>\n\n", _md(d[cols], 4), "\n</details>\n",
              "\n**Sanity: the same features predicting Binance's own forward return** (top 10 by t):\n",
              _md(F[F.target_venue == "bn"].sort_values("beta_t", ascending=False)[
                  ["key", "w", "h_s", "ic", "ic_t", "beta_t", "beta_p"]].head(10), 4)]
        L += ["\n## 8. Economics\n",
              "Walk-forward test days only; trade when |prediction| is in the train top quintile; hold h; taker on the "
              "CFD; cost = half the observed spread at entry + half at exit; entry delayed by the stated latency. "
              "The signals were chosen as the two best per family by full-sample t (so this is optimistic).\n",
              _md(R.get("econ"), 3), "\nPrice-lead strategies (Binance 1 s return -> CFD 5 s; Binance 5 s -> CFD 30 s):\n",
              _md(R.get("econ_ll"), 3)]
        L += [f"\nPending (need live L1/L2 from QuestDB): {', '.join(R.get('pending') or []) or 'none'}.\n"]
    g = R.get("gaps")
    if g is not None and len(g):
        L += ["\n## 9. Side study: CFD closures vs Binance's move\n",
              "CFD gap = log(mid 60 s after reopening / last mid before the close); Binance move over the same span.\n",
              _md(g, 2), "\n![gaps](gaps.png)\n"]
    live = R.get("live")
    if live:
        L += ["\n## 10. Live feed facts (QuestDB)\n", "```\n", json.dumps(_jsonable(
            {k: v for k, v in live.items() if k != "proxy_vs_l1"}), indent=1, default=str), "\n```\n"]
        p = live.get("proxy_vs_l1")
        if p:
            L += [f"Trade-based touch proxy vs true L1 mid (HY, positive = L1 mid leads proxy): peak "
                  f"{p['peak_lag_s'] * 1000:+.0f} ms, CI {_f(np.array(p['peak_ci_s']) * 1000, 0)}, rho {p['peak_rho']:.3f}.\n"]
    (out / "report.md").write_text("\n".join(L))
