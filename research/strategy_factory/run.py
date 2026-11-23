"""One research run for one symbol: data -> features -> screen -> top 3 -> strategy -> backtest -> catalog card.

Real runs refuse to start unless the pre-registration lock holds. A dry run (--dry-run) ignores the lock,
defaults to one day, labels everything DRYRUN and never writes to the catalog (outputs go to the run folder).
"""
import json
import subprocess
import time

import numpy as np
import pandas as pd

from . import backtest as BT
from . import catalog as C
from . import deploy as D
from . import features as FE
from . import paths as P
from . import prereg
from . import registry as R
from . import screen as S
from . import sources as SRC
from . import strategy as ST

DRY_DEFAULT_DAY = "2026-11-18"     # inside the test window; one day is far below every minimum sample
DRY_LATE_END = "2026-11-21"       # dry runs read the late tiers on 2026-11-20 .. 21 only (bounded)


def _git_commit():
    try:
        return subprocess.run(["git", "-C", str(P.REPO), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except Exception:                                          # noqa: BLE001
        return None


def verdict(sp, bt, symbol):
    prim = R.PRIMARY_PATH[symbol]
    if not sp["tradeable"]:
        return dict(grade="NOT DEPLOYABLE", primary_path=prim,
                    reasons=["NO EDGE: no direction hypothesis survived discovery + validation"])
    t = (bt.get(prim) or dict()).get("test") or dict()
    v = (bt.get(prim) or dict()).get("validation") or dict()
    net, lo = t.get("net_bp"), (t.get("boot") or dict()).get("net_bp_lo")
    vnet = v.get("net_bp")
    if not t.get("trades"):
        return dict(grade="NOT DEPLOYABLE", primary_path=prim, reasons=["no test trades on the primary path"])
    r = [f"test net {net:+.2f} bp/trade on {prim} ({t['trades']} trades), 90% lower bound "
         + ("-" if lo is None else f"{lo:+.2f}") + ", validation net " + ("-" if vnet is None else f"{vnet:+.2f}")]
    if net is not None and net > 0 and lo is not None and lo > 0 and vnet is not None and vnet > 0:
        return dict(grade="DEPLOYABLE (demo forward test)", primary_path=prim, reasons=r)
    if net is not None and net > 0:
        return dict(grade="FORWARD-TEST CANDIDATE", primary_path=prim, reasons=r)
    return dict(grade="NOT DEPLOYABLE", primary_path=prim, reasons=r + ["test net <= 0 after costs"])


def backtest_all(Fz, seg, sp, symbol, bn_spread, log):
    out, trades = dict(), dict()
    disc = Fz[(seg == "discovery").to_numpy()]
    ez, grid = BT.choose_entry_z(disc, sp, symbol, bn_spread)
    sp["entry_z"], sp["entry_z_grid_discovery"] = ez, grid
    for path in ("binance", "cfd"):
        out[path] = dict()
        for s in ("discovery", "validation", "test"):
            Fs = Fz[(seg == s).to_numpy()]
            if Fs.empty:
                continue
            m, tr = BT.run_segment(Fs, sp, symbol, path, ez, bn_spread)
            out[path][s] = m
            trades[(path, s)] = tr
            if log:
                log(f"  backtest {path} {s}: {m['trades']} trades, net {m.get('net_bp', float('nan')):+.2f} bp")
    Ft = Fz[(seg == "test").to_numpy()]
    if len(Ft):
        out["binance"]["test_fee_5bp"] = BT.run_segment(Ft, sp, symbol, "binance", ez, bn_spread,
                                                        fee_bp=R.BINANCE_TAKER_FEE_BP_ALT)[0]
    return out, trades


def run(symbol, start=None, end=None, dry_run=False, source=None, download=True, sources=None, log=print,
        late_end=None, write_catalog=True):
    t0 = time.time()
    if symbol not in R.SYMBOLS:
        raise SystemExit("unknown symbol " + symbol)
    ok, detail = prereg.check()
    if not ok and not dry_run:
        raise SystemExit("refusing to run: " + detail)
    now = pd.Timestamp.now(tz="UTC")
    run_id = symbol + "-" + now.strftime("%Y%m%dT%H%M%SZ") + ("-DRYRUN" if dry_run else "")
    if start is None:
        start = DRY_DEFAULT_DAY if dry_run else (pd.Timestamp(R.SPLIT["discovery"][0])
                                                 - pd.Timedelta(days=R.WARMUP_DAYS)).strftime("%Y-%m-%d")
    if end is None:
        end = DRY_DEFAULT_DAY if dry_run else R.SPLIT["test"][1]
    say = log or (lambda *a: None)
    say(f"run {run_id}: {symbol} {start} .. {end} (prereg: {detail})")
    src = sources if sources is not None else SRC.load_all(symbol, start, end, source=source, download=download,
                                                          log=log, late_end=late_end if not dry_run else DRY_LATE_END)
    F = FE.build(src, symbol)
    seg = FE.segments(F)
    late = FE.build(src["late"], symbol) if src.get("late") else None
    hyps = R.hypotheses(symbol)
    rows = S.screen(F, seg, hyps, late=late, log=log)
    surv = [r for r in rows if r.get("pass_validation") and r.get("_frame") == "main"]
    corr = S.redundancy_matrix(F, seg, [(r["key"], r["feature"]) for r in surv]) if len(surv) > 1 else None
    picks, notes = S.select(rows, corr)
    sp = ST.spec(picks, symbol)
    bn_spread = SRC.binance_spread_bp(src)
    bt, trades = dict(), dict()
    if sp["tradeable"]:
        frame_late = any(p.get("frame") == "late" for p in picks)
        if frame_late:
            notes.append("a pick comes from a late tier: backtest on the late frame with its own split")
            lk = [p for p in picks if p.get("frame") == "late"][0]["key"]
            bseg, _ = S.late_split(late, R.by_key(symbol)[lk])
            Fz = ST.signals(late, sp)
        else:
            Fz, bseg = ST.signals(F, sp), seg
        bt, trades = backtest_all(Fz, bseg, sp, symbol, bn_spread, log)
    test_ic = S.test_ic(F, seg, dict(R.by_key(symbol), B00=R.BASELINE), picks)
    gaps, live_ok = D.gaps(sp, symbol)
    v = verdict(sp, bt, symbol)
    if dry_run:
        v["grade"] = "DRY RUN (" + v["grade"] + ")"
        v["reasons"] = ["dry run on " + str(start) + " .. " + str(end) + ": machinery check, not evidence"] + v["reasons"]
    lock = json.loads(prereg.LOCK.read_text()) if prereg.LOCK.exists() else dict()
    name = C.unique_name(symbol, C.strat_name(picks), run_id) if not dry_run else symbol + "-" + C.strat_name(picks)
    costs = dict(binance=dict(fee_bp_per_side=R.BINANCE_TAKER_FEE_BP, fee_alt_bp=R.BINANCE_TAKER_FEE_BP_ALT,
                              spread_bp_median_collected=bn_spread, exec_delay_rt_bp=R.EXEC_DELAY_RT_BP),
                 cfd=dict(R.CFD[symbol], exec_delay_rt_bp=R.EXEC_DELAY_RT_BP))
    card = dict(
        name=name, symbol=symbol, strat_name=name.split("-", 1)[1], run_id=run_id,
        created_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), git_commit=_git_commit(), dry_run=dry_run,
        prereg=dict(version=R.PREREG_VERSION, sha256=prereg.digest(), lock_sha256=lock.get("sha256"), lock_ok=ok),
        data=dict(requested=[str(start), str(end)], segments=dict((k, list(v_)) for k, v_ in R.SPLIT.items()),
                  bars=int(len(F)), bars_with_price=int(np.isfinite(F["close"]).sum()),
                  late_bars=int(len(late)) if late is not None else 0,
                  cfd_bars=int(np.isfinite(F["cfd_mid"]).sum()), costs=costs),
        hypotheses=rows, top3=picks, selection_notes=notes, test_ic=test_ic,
        strategy=sp, backtest=bt, verdict=v, deployability=dict(bot_gaps=gaps, live_ok=live_ok),
        runtime_s=round(time.time() - t0, 1))
    out = P.output_dir() / run_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "card.json").write_text(json.dumps(C._clean(card), indent=1) + "\n")
    (out / "card.md").write_text(C.card_md(C._clean(card)) + "\n")
    for (path, s), tr in trades.items():
        tr.to_parquet(out / f"trades_{path}_{s}.parquet", index=False)
    if not dry_run and write_catalog:
        d = C.write_card(card)
        say(f"catalog: {d}")
    say(f"done in {time.time() - t0:.0f}s: {name} -> {v['grade']}; outputs {out}")
    return card
