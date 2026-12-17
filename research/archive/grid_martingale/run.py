"""Grid + martingale research run, one symbol (PREREGISTRATION.md). RESEARCH ONLY - NOT deployable to live.

    nice -n 10 venv/bin/python -m research.archive.grid_martingale.run --symbol BTCUSD

Writes research/output/grid_martingale/<SYMBOL>/ (gitignored: full results, equity series) and the catalog card
research/archive/strategy_catalog/<SYMBOL>-grid-martingale/{card.md, results.json}. Never writes strategy.toml or card.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import subprocess
import time

import numpy as np
import pandas as pd

from research.archive.grid_martingale import data as D
from research.archive.grid_martingale import grid as G

PKG = pathlib.Path(__file__).resolve().parent
PREREG = PKG / "PREREGISTRATION.md"

SPLIT = dict(in_sample=("2025-12-11", "2026-07-31"), embargo=("2026-08-01", "2026-08-01"),
             held_out=("2026-08-02", "2026-11-19"), forward=("2026-11-20", None))
SPACINGS = (25, 50, 100, 200, 400)
FACTORS = (1.3, 1.6, 2.0)
EQUITY0, BASE_FRAC, MMR, CAP_MULTIPLE = 10_000.0, 0.01, 0.005, 5.0
HORIZONS = (30, 90)
BOOT_PATHS, BOOT_DAYS, BOOT_BLOCK, SEED = 300, 90, 7, 20261125

FEE_BP, FEE_ALT_BP, DELAY_RT_BP = 4.5, 5.0, 0.42                     # strategy_factory registry
BN_SPREAD_RT_BP = dict(XAUUSD=0.03, BTCUSD=0.02, ETHUSD=0.06)       # strategy_factory README, median collected
CFD_RT_BP = dict(  # registry.CFD (commission + spread + slip) + delay; XAUUSD spread 0.50 from SYSTEM_MAP section 9
    XAUUSD=dict(commission=0.89, spread=0.50, slip=0.17),
    BTCUSD=dict(commission=0.0, spread=0.84, slip=0.17),
    ETHUSD=dict(commission=0.0, spread=17.6, slip=1.03))


def side_cost(symbol, path="binance", fee=FEE_BP):
    if path == "binance":
        return fee + BN_SPREAD_RT_BP[symbol] / 2 + DELAY_RT_BP / 2
    c = CFD_RT_BP[symbol]
    return (c["commission"] + c["spread"] + c["slip"] + DELAY_RT_BP) / 2


def params(symbol, s, m, variant, cost_bp=None):
    return G.Params(spacing_bp=s, factor=m, base_frac=BASE_FRAC, equity0=EQUITY0, mmr=MMR,
                    max_levels=G.ceiling_levels(m, CAP_MULTIPLE, BASE_FRAC) if variant == "ceiling" else None,
                    side_cost_bp=side_cost(symbol) if cost_bp is None else cost_bp)


def ts(minute):
    return pd.Timestamp(int(minute) * D.MIN_US, unit="us", tz="UTC").strftime("%Y-%m-%d %H:%M")


# --- one window ------------------------------------------------------------------------------------------

class Window:
    def __init__(self, k: pd.DataFrame, fund: pd.DataFrame, start, end):
        a = pd.Timestamp(start).value // 1000 // D.MIN_US
        b = (pd.Timestamp(end) + pd.Timedelta(days=1)).value // 1000 // D.MIN_US
        k = k[(k["minute"] >= a) & (k["minute"] < b)].reset_index(drop=True)
        self.start, self.end = start, end
        self.minute = k["minute"].to_numpy("int64")
        self.o, self.h, self.l, self.c = (k[x].to_numpy(float) for x in ("open", "high", "low", "close"))
        self.fund = D.funding_by_bar(self.minute, fund[(fund["minute"] >= a) & (fund["minute"] < b)])
        self.days = (self.minute // 1440)

    def run(self, p, i0=0, i1=None, record=True):
        i1 = len(self.o) if i1 is None else i1
        f = {i - i0: r for i, r in self.fund.items() if i0 <= i < i1}
        return G.simulate(self.o[i0:i1], self.h[i0:i1], self.l[i0:i1], self.c[i0:i1], p, f, record)


def metrics(R: G.Result, minute: np.ndarray, p0: float) -> dict:
    dd, dds = G.max_drawdown(R.eq_min, R.eq_max)
    t = minute[:len(R.eq_min)]
    u = G.underwater(R.eq_min, R.eq_max, t)
    trough = int(np.argmax(dds)) if dds.size else 0
    out = dict(
        return_pct=100 * R.ret, final_equity=R.final_equity, max_dd_pct=100 * dd,
        max_dd_at=ts(t[trough]) if t.size else None,
        ruined=R.ruined, ruin_at=ts(t[R.ruin_bar]) if R.ruined else None,
        days_to_ruin=float((t[R.ruin_bar] - t[0]) / 1440) if R.ruined else None,
        ruin_price=R.ruin_price, ruin_move_from_start_pct=(100 * (R.ruin_price / p0 - 1) if R.ruined else None),
        max_gross_usd=R.max_gross, max_gross_x_equity0=R.max_gross_x_equity0, max_leverage=R.max_leverage,
        max_basket_notional_usd=R.max_basket_notional,
        max_levels_long=R.max_levels_long, max_levels_short=R.max_levels_short,
        cycles_long=R.cycles_long, cycles_short=R.cycles_short, fills=R.fills,
        realised_usd=R.realised, costs_usd=R.costs, funding_usd=R.funding,
        longest_underwater_days=u["longest_days"], underwater_at_end_days=u["open_days"],
        recovered_at_end=u["recovered"] and not R.ruined)
    if R.params.kill_loss_usd is not None:          # kill switch (addendum A); absent from the gm-v1 outputs
        k = R.killed
        out.update(
            kill_loss_usd=R.params.kill_loss_usd, kill_mode=R.params.kill_mode, killed=k,
            kill_at=ts(t[R.kill_bar]) if k else None,
            days_to_kill=float((t[R.kill_bar] - t[0]) / 1440) if k else None,
            kill_price=R.kill_price, kill_move_from_start_pct=(100 * (R.kill_price / p0 - 1) if k else None),
            kill_cause=R.kill_cause, kill_loss_at_fire_usd=R.kill_loss_at_fire,
            kill_gap_overshoot_usd=(R.kill_loss_at_fire - R.params.kill_loss_usd) if k else None,
            kill_close_cost_usd=R.kill_close_cost, kill_loss_realised_usd=R.kill_loss_realised,
            kill_overshoot_usd=R.kill_overshoot, kill_gross_closed_usd=R.kill_gross_at_fire)
    return out


def daily_equity(R: G.Result, minute: np.ndarray) -> pd.DataFrame:
    n = len(R.eq_close)
    d = pd.DataFrame(dict(day=minute[:n] // 1440, eq_close=R.eq_close, eq_min=R.eq_min, eq_max=R.eq_max))
    g = d.groupby("day").agg(eq_close=("eq_close", "last"), eq_min=("eq_min", "min"), eq_max=("eq_max", "max"))
    g.index = pd.to_datetime(g.index * 86400, unit="s").strftime("%Y-%m-%d")
    return g


# --- ruin probability -------------------------------------------------------------------------------------

def rolling(W: Window, p) -> dict:
    """A fresh account every day at 00:00 UTC, run up to 90 days (inside the window)."""
    first = np.flatnonzero(np.r_[True, np.diff(W.days) > 0])
    ks = p.kill_loss_usd is not None
    rows = []
    for i0 in first:
        d0 = W.days[i0]
        i1 = int(np.searchsorted(W.days, d0 + max(HORIZONS)))
        R = W.run(p, i0, i1)
        n_days = (W.days[i1 - 1] - d0 + 1) if i1 > i0 else 0
        row = dict(start=pd.Timestamp(int(d0) * 86400, unit="s").strftime("%Y-%m-%d"), days=int(n_days))
        for H in HORIZONS:
            if n_days < H:
                continue
            j = int(np.searchsorted(W.days[i0:], d0 + H)) - 1          # last bar of day H
            ruined = R.ruined and R.ruin_bar <= j
            k = min(j, len(R.eq_close) - 1)
            row[f"ruin_{H}"] = bool(ruined)
            row[f"ret_{H}"] = -100.0 if ruined else 100 * (R.eq_close[k] / EQUITY0 - 1)
            row[f"dd_{H}"] = 100 * G.max_drawdown(R.eq_min[:k + 1], R.eq_max[:k + 1])[0]
            if ks:
                fired = bool(R.killed and R.kill_bar <= j)
                row[f"kill_{H}"] = fired
                row[f"kill_loss_{H}"] = R.kill_loss_realised if fired else np.nan
                row[f"kill_gap_{H}"] = (R.kill_loss_at_fire - R.params.kill_loss_usd) if fired else np.nan
        rows.append(row)
    df = pd.DataFrame(rows)
    out = dict(starts=len(df))
    for H in HORIZONS:
        col = f"ruin_{H}"
        sub = df[df[col].notna()] if col in df else df.iloc[:0]
        out[f"h{H}"] = dict(n=int(len(sub)), ruined=int(sub[col].sum()) if len(sub) else 0,
                            ruin_share=float(sub[col].mean()) if len(sub) else None,
                            ret_median_pct=float(sub[f"ret_{H}"].median()) if len(sub) else None,
                            ret_worst_pct=float(sub[f"ret_{H}"].min()) if len(sub) else None,
                            dd_median_pct=float(sub[f"dd_{H}"].median()) if len(sub) else None,
                            dd_worst_pct=float(sub[f"dd_{H}"].max()) if len(sub) else None,
                            losing_share=float((sub[f"ret_{H}"] < 0).mean()) if len(sub) else None)
        if ks:
            kc = f"kill_{H}"
            fired = sub[sub[kc].astype(bool)] if len(sub) else sub
            out[f"h{H}"].update(
                killed=int(len(fired)), kill_share=float(len(fired) / len(sub)) if len(sub) else None,
                ret_mean_pct=float(sub[f"ret_{H}"].mean()) if len(sub) else None,
                kill_loss_worst_usd=float(fired[f"kill_loss_{H}"].max()) if len(fired) else None,
                kill_gap_overshoot_worst_usd=float(fired[f"kill_gap_{H}"].max()) if len(fired) else None)
    return out, df


def bootstrap(W: Window, p) -> dict:
    """BOOT_PATHS synthetic paths of BOOT_DAYS days from BOOT_BLOCK-day blocks of the window's own bars."""
    rng = np.random.default_rng(SEED)
    pc = np.r_[W.o[0], W.c[:-1]]
    ro, rh, rl, rc = W.o / pc, W.h / pc, W.l / pc, W.c / pc
    fund = np.zeros(len(W.o))
    for i, r in W.fund.items():
        fund[i] = r
    first = np.flatnonzero(np.r_[True, np.diff(W.days) > 0])
    day_start = np.r_[first, len(W.days)]
    nd = len(first)
    starts = np.arange(0, nd - BOOT_BLOCK + 1)
    ruin30 = ruin90 = 0
    rets, dds = [], []
    ks = p.kill_loss_usd is not None
    kill30 = kill90 = 0
    kloss, kgap, kcause = [], [], {}
    for _ in range(BOOT_PATHS):
        parts, dparts, got = [], [], 0
        while got < BOOT_DAYS:
            b = int(rng.choice(starts))
            take = min(BOOT_BLOCK, BOOT_DAYS - got)
            for d in range(take):
                seg = np.arange(day_start[b + d], day_start[b + d + 1])
                parts.append(seg)
                dparts.append(np.full(len(seg), got + d))
            got += take
        idx, dayno = np.concatenate(parts), np.concatenate(dparts)
        c = W.o[0] * np.cumprod(rc[idx])
        prev = np.r_[W.o[0], c[:-1]]
        o, h, l = prev * ro[idx], prev * rh[idx], prev * rl[idx]
        f = {int(j): float(fund[i]) for j, i in enumerate(idx) if fund[i] != 0.0}
        R = G.simulate(o, h, l, c, p, f, record=True)
        if R.ruined:
            ruin90 += 1
            if dayno[R.ruin_bar] < 30:
                ruin30 += 1
        if ks and R.killed:
            kill90 += 1
            kill30 += int(dayno[R.kill_bar] < 30)
            kloss.append(R.kill_loss_realised)
            kgap.append(R.kill_loss_at_fire - p.kill_loss_usd)
            kcause[R.kill_cause] = kcause.get(R.kill_cause, 0) + 1
        rets.append(100 * R.ret)
        dds.append(100 * G.max_drawdown(R.eq_min, R.eq_max)[0])
    rets, dds = np.array(rets), np.array(dds)
    out = dict(paths=BOOT_PATHS, days=BOOT_DAYS, block_days=BOOT_BLOCK, seed=SEED,
               ruin_share_30=ruin30 / BOOT_PATHS, ruin_share_90=ruin90 / BOOT_PATHS,
               ret_median_pct=float(np.median(rets)), ret_p05_pct=float(np.percentile(rets, 5)),
               dd_median_pct=float(np.median(dds)), dd_p95_pct=float(np.percentile(dds, 95)))
    if ks:
        out.update(kill_share_30=kill30 / BOOT_PATHS, kill_share_90=kill90 / BOOT_PATHS,
                   ret_mean_pct=float(rets.mean()),
                   kill_loss_median_usd=float(np.median(kloss)) if kloss else None,
                   kill_loss_worst_usd=float(max(kloss)) if kloss else None,
                   kill_gap_overshoot_worst_usd=float(max(kgap)) if kgap else None, kill_causes=kcause)
    return out


# --- choice on in-sample ------------------------------------------------------------------------------------

def choose(cells: list) -> dict:
    """PREREGISTRATION section 6: eligible = not ruined; best return / max drawdown; ties lower m, then larger s.
    None eligible: the cell that survived longest (flagged)."""
    ok = [c for c in cells if not c["ruined"]]
    if ok:
        best = sorted(ok, key=lambda c: (-(c["return_pct"] / max(c["max_dd_pct"], 1e-9)), c["factor"], -c["spacing_bp"]))[0]
        return dict(best, choice_rule="best return / max drawdown among non-ruined cells", all_ruined=False)
    best = sorted(cells, key=lambda c: (-(c["days_to_ruin"] or 0), c["factor"], -c["spacing_bp"]))[0]
    return dict(best, choice_rule="every cell ruined in-sample: the one that survived longest", all_ruined=True)


def git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PKG, capture_output=True, text=True,
                              timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def sensitivity(sym, pick, variant, IS, HO):
    out = dict()
    for label, cost in (("fee_5bp", side_cost(sym, fee=FEE_ALT_BP)), ("cfd_costs", side_cost(sym, "cfd"))):
        pp = params(sym, pick["spacing_bp"], pick["factor"], variant, cost_bp=cost)
        row = dict(side_cost_bp=cost)
        for name, W in (("in_sample", IS), ("held_out", HO)):
            mt = metrics(W.run(pp), W.minute, W.o[0])
            row[name] = dict((x, mt[x]) for x in ("return_pct", "max_dd_pct", "ruined", "ruin_at"))
        out[label] = row
    return out


def header(sym, IS, HO, fund):
    bn = D.SYMBOLS[sym]
    return dict(symbol=sym, price_series="binance:" + bn + " 1m klines (archive)",
                created_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                git_commit=git_commit(), prereg_sha256=hashlib.sha256(PREREG.read_bytes()).hexdigest(),
                split=SPLIT, equity0=EQUITY0, base_frac=BASE_FRAC, mmr=MMR, cap_multiple=CAP_MULTIPLE,
                bootstrap_paths=BOOT_PATHS, funding_prints=len(fund),
                bars=dict(in_sample=len(IS.o), held_out=len(HO.o)),
                costs=dict(path="binance USD-M taker", side_cost_bp=side_cost(sym), fee_bp_per_side=FEE_BP,
                           spread_rt_bp=BN_SPREAD_RT_BP[sym], delay_rt_bp=DELAY_RT_BP,
                           funding="Binance fundingRate prints on (long - short) units x price",
                           cfd_sensitivity=dict(CFD_RT_BP[sym], delay=DELAY_RT_BP, side_cost_bp=side_cost(sym, "cfd"),
                                                financing="Binance funding stands in for the cTrader swap")),
                window_prices=dict(in_sample=[float(IS.o[0]), float(IS.c[-1]), float(IS.l.min()), float(IS.h.max())],
                                   held_out=[float(HO.o[0]), float(HO.c[-1]), float(HO.l.min()), float(HO.h.max())]),
                variants=dict())


def run_variant(sym, variant, IS, HO, out, log):
    cells = []
    for s in SPACINGS:
        for m in FACTORS:
            p = params(sym, s, m, variant)
            cells.append(dict(spacing_bp=s, factor=m, max_levels=p.max_levels, **metrics(IS.run(p), IS.minute, IS.o[0])))
    pick = choose(cells)
    log(variant, "chosen", pick["spacing_bp"], pick["factor"], "ALL RUINED" if pick["all_ruined"] else "")
    p = params(sym, pick["spacing_bp"], pick["factor"], variant)
    v = dict(chosen=dict(spacing_bp=pick["spacing_bp"], factor=pick["factor"], max_levels=p.max_levels,
                         tp_bp=pick["spacing_bp"], rule=pick["choice_rule"], all_ruined_in_sample=pick["all_ruined"]),
             in_sample_grid=cells)
    for name, W in (("in_sample", IS), ("held_out", HO)):
        R = W.run(p)
        v[name] = metrics(R, W.minute, W.o[0])
        daily_equity(R, W.minute).to_csv(out / ("equity_" + variant + "_" + name + ".csv"))
        roll, roll_df = rolling(W, p)
        roll_df.to_csv(out / ("rolling_" + variant + "_" + name + ".csv"), index=False)
        v[name]["rolling"] = roll
        log(variant, name, "ret %.1f%% dd %.1f%% ruined %s" % (v[name]["return_pct"], v[name]["max_dd_pct"], R.ruined),
            "rolling ruin30", roll["h30"]["ruin_share"], "ruin90", roll["h90"]["ruin_share"])
        v[name]["bootstrap"] = bootstrap(W, p)
        log(variant, name, "bootstrap ruin90", v[name]["bootstrap"]["ruin_share_90"])
    v["sensitivity"] = sensitivity(sym, pick, variant, IS, HO)
    return v


def main(argv=None):
    global BOOT_PATHS
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True, choices=sorted(D.SYMBOLS))
    ap.add_argument("--boot-paths", type=int, default=BOOT_PATHS)
    a = ap.parse_args(argv)
    BOOT_PATHS = a.boot_paths
    sym, bn = a.symbol, D.SYMBOLS[a.symbol]
    t0 = time.time()
    out = D.OUT / sym
    out.mkdir(parents=True, exist_ok=True)

    def log(*x):
        print("[%s %7.1fs]" % (sym, time.time() - t0), *x, flush=True)

    k = D.klines(bn, SPLIT["in_sample"][0], SPLIT["held_out"][1])
    fund = D.funding(bn, SPLIT["in_sample"][0], SPLIT["held_out"][1])
    IS = Window(k, fund, *SPLIT["in_sample"])
    HO = Window(k, fund, *SPLIT["held_out"])
    log("bars in-sample", len(IS.o), "held-out", len(HO.o), "funding prints", len(fund))
    res = header(sym, IS, HO, fund)
    for variant in ("no_stop", "ceiling"):
        ck = out / ("variant_" + variant + ".json")       # checkpoint: a stopped run resumes per variant
        if ck.exists():
            saved = json.loads(ck.read_text())
            if saved.get("prereg_sha256") == res["prereg_sha256"] and saved.get("boot_paths") == BOOT_PATHS:
                res["variants"][variant] = saved["result"]
                log(variant, "loaded from checkpoint", ck.name)
                continue
        res["variants"][variant] = run_variant(sym, variant, IS, HO, out, log)
        ck.write_text(json.dumps(dict(prereg_sha256=res["prereg_sha256"], boot_paths=BOOT_PATHS,
                                      result=res["variants"][variant]), default=float) + "\n")
    finish(sym, res)
    res["runtime_s"] = round(time.time() - t0, 1)
    (out / "results.json").write_text(json.dumps(res, indent=1, default=float) + "\n")
    from research.archive.grid_martingale import card
    card.write(res)
    log("done")


def finish(sym, res):
    """The ladder of the chosen spacing (m = 2 and the chosen m) and the pre-registered claim rule."""
    ch = res["variants"]["no_stop"]["chosen"]
    res["ladder_spacing_bp"] = ch["spacing_bp"]
    res["ladder"] = dict(("m" + str(m), G.ladder(params(sym, ch["spacing_bp"], m, "no_stop"), p0=1.0, n=24))
                         for m in sorted(set([2.0, ch["factor"]])))
    v = res["variants"]["no_stop"]["held_out"]
    claim = (v["return_pct"] > 0 and not v["ruined"] and v["rolling"]["h30"]["ruined"] == 0
             and v["rolling"]["h90"]["ruined"] == 0 and v["bootstrap"]["ruin_share_90"] == 0)
    res["claim"] = dict(edge_claimed=bool(claim), rule="held-out return > 0, no held-out ruin, no ruined held-out "
                        "rolling start, held-out bootstrap 90-day ruin share 0 (PREREGISTRATION section 7)")
    return res


if __name__ == "__main__":
    main()
