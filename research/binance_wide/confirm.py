"""Tier B confirmation of a sealed hypothesis list. Refuses to run before the seal's date and
refuses a modified seal (SHA-256 in sealed/<name>.sha256).

    DB_PATH=/root/axioma-analytics/webapp/data/axioma.db LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache \
    LEADLAG_ENV_FILE=/root/axioma-analytics/.env \
    nice -n 10 venv/bin/python research/binance_wide/confirm.py --seal confirm_v1.json

Engines (the seal's "engine" field; SEAL-1 entries without it are C01 = binance1m_ic, C02 = overlay):
  binance1m_ic  binance1m frame on the sealed broker/window; binance1m.stats.ic_test partial IC
  overlay       overlay.agree_test / filter_test on the bot simulator
  panel         this package's panel with CFD quotes from Kusto (sealed broker); screen.run_cell on the frozen cell
  closure       F7 closure table from the same CFD quotes; screen.run_cell
Pass: the sealed rule, at alpha = seal["alpha_each"] (0.05 / 15).
"""
import argparse
import json
import pathlib
import resource
import sys
import time

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

from . import tiers   # noqa: E402

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]
ENGINE_DEFAULT = {"C01": "binance1m_ic", "C02": "overlay"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def run(seal, db, out, force_date=None):
    from binance1m import stats as B1S
    from . import overlay as O
    w = seal["window"]
    alpha = seal["alpha_each"]
    broker = "icmarketssc"
    results, cache = [], {}

    def ax1m():
        if "ax1m" not in cache:
            cache["ax1m"] = O.ax1m_build(broker, w["start"], w["end"], db, "confirm")
        return cache["ax1m"]

    def cfd_panel(win):
        key = ("panel", win["start"], win["end"])
        if key not in cache:
            from leadlag import kusto, prep
            from . import panel as Pn
            from .own import CfdQuotes
            m, F, X = Pn.binance_inputs(win["start"], win["end"], "confirm", log=log)
            q = prep.clean_cfd(kusto.load_cfd(broker, pd.Timestamp(win["start"]) - pd.Timedelta(days=1), win["end"]),
                               "last")
            own = CfdQuotes(m, q)
            cache[key] = (Pn.build_panel(m, F, X, own, win["start"], win["end"]),
                          Pn.closures(m, F, X, own, win["start"], win["end"]),
                          Pn.funding_events(m, F, own, win["start"], win["end"]))
        return cache[key]

    for h in seal["hypotheses"]:
        if not tiers.confirm_allowed({"confirm_date": h.get("confirm_date", seal["confirm_date"])}):
            results.append({"id": h["id"], "registry": h["registry"], "skipped": f"confirm date {h.get('confirm_date')}"})
            continue
        eng = h.get("engine", ENGINE_DEFAULT.get(h["id"]))
        rec = {"id": h["id"], "registry": h["registry"], "engine": eng}
        if eng == "binance1m_ic":
            F, ticks, iv, meta = ax1m()
            ctr = tuple(h["controls"])
            r = B1S.ic_test(F[F["valid"]], "bn_act_vol_z", "rv_1", ctr)
            rec.update({"stat": r.get("pic"), "t": r.get("pic_t"), "p": r.get("pic_p"), "n": r.get("n")})
            rec["pass"] = bool(np.isfinite(rec["p"] or np.nan) and rec["stat"] > 0 and rec["p"] < alpha)
        elif eng == "overlay" and h["registry"] == "H54":
            from binance1m import econ as E
            F, ticks, iv, meta = ax1m()
            end_T = int(F["T"].max()) + 60_000_000
            sim = lambda allow: E.simulate_bot(F, ticks, iv, O.ENTRY_US, allow=allow, end_T=end_T)   # noqa: E731
            r = O.agree_test(F, sim(None), "tfi_vol_60s", h["id"], sim)
            rec.update(r)
            rec["pass"] = bool(np.isfinite(r["p_one_sided"]) and r["p_one_sided"] < alpha
                               and r["filtered_bp"] > r["base_bp"])
        elif eng in ("panel", "closure", "funding"):
            from . import screen as Sc
            P, D7, DF = cfd_panel(h.get("window", w))
            c = {"variant": h["variant"], "target": h["target"], "src": h["src"], "mask": h.get("mask", ""),
                 "ctrl": tuple(h.get("controls", ())), "sign": 1, "tk": h["target"].rsplit("_", 1)[0], "h": h.get("h", 0)}
            r = Sc.run_cell(c, P, D7, DF, sign_override=1, flip=int(h.get("flip", 1)))
            rec.update(r)
            if eng == "panel":     # report-only: the block IC is biased for slow features (FINDINGS)
                from . import stats as S
                hv = S.hac(P.assign(**{c["variant"]: P[c["variant"]] * int(h.get("flip", 1))}), c["variant"],
                           c["target"], c["ctrl"], c["h"])
                rec.update({"hac_beta_report_only": hv["beta"], "hac_t_report_only": hv["beta_t"]})
            rec["pass"] = bool(np.isfinite(r["p"] or np.nan) and r["t"] > 0 and r["p"] < alpha)
        else:
            rec["error"] = f"unknown engine {eng}"
        log(rec)
        results.append(rec)
    out.mkdir(parents=True, exist_ok=True)
    (out / "confirm_results.json").write_text(json.dumps(results, indent=1, default=str))
    return results


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seal", required=True)
    ap.add_argument("--db", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-mem-gb", type=float, default=8.0)
    a = ap.parse_args(argv)
    cap = int(a.max_mem_gb * 2 ** 30)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    seal = tiers.load_seal(a.seal)
    if not tiers.confirm_allowed(seal):
        raise SystemExit(f"confirmation date {seal['confirm_date']} not reached; Tier B stays unread")
    if a.db is None:
        sys.path.insert(0, str(RESEARCH_DIR))
        import config as rconfig
        a.db = str(rconfig.db_path())
    out = pathlib.Path(a.out or RESEARCH_DIR / "output" / "binance_wide" / f"confirm_{seal['seal']}")
    run(seal, a.db, out)


if __name__ == "__main__":
    main()
