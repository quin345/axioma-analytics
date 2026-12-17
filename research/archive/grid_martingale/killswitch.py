"""Grid + martingale with a 500 USD account kill switch (PREREGISTRATION.md addendum A). RESEARCH ONLY - NOT deployed.

Two phases, so the in-sample choice is written into the pre-registration (addendum A.6) before the held-out run:

    nice -n 10 venv/bin/python -m research.archive.grid_martingale.killswitch --symbol XAUUSD --phase in_sample
    # append the chosen cell to PREREGISTRATION.md A.6, then:
    nice -n 10 venv/bin/python -m research.archive.grid_martingale.killswitch --symbol XAUUSD --phase held_out

Writes research/output/grid_martingale/<SYMBOL>/ks500_*.json (gitignored) and the catalog card
research/archive/strategy_catalog/<SYMBOL>-grid-killswitch500/{card.md, results.json}. Never writes strategy.toml or
card.json. The in-sample phase also re-runs every gm-v1 in-sample cell with the switch off and compares it with the
gm-v1 card in the repo (reproduction check); the held-out phase does the same for the gm-v1 held-out runs.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import time

from research.archive.grid_martingale import card as C
from research.archive.grid_martingale import data as D
from research.archive.grid_martingale import grid as G
from research.archive.grid_martingale import run as RN

KILL_USD = 500.0
TAG = "ks500"
REPRO_KEYS = ("return_pct", "final_equity", "max_dd_pct", "max_gross_usd", "max_leverage", "realised_usd",
              "costs_usd", "funding_usd", "fills", "cycles_long", "cycles_short", "max_levels_long",
              "max_levels_short", "ruined", "ruin_at", "ruin_price")


def params_ks(sym, s, m, cost_bp=None, mode="tick"):
    """The gm-v1 headline cell (no level limit) with the kill switch on."""
    return dataclasses.replace(RN.params(sym, s, m, "no_stop", cost_bp), kill_loss_usd=KILL_USD, kill_mode=mode)


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def prereg_sha():
    return hashlib.sha256(RN.PREREG.read_bytes()).hexdigest()


def choose_ks(cells: list) -> dict:
    """Addendum A.3: eligible = not ruined and the switch did not fire in-sample; best return / max drawdown; ties
    lower m, then larger s. None eligible: the cell whose switch fired latest (flagged)."""
    ok = [c for c in cells if not c["ruined"] and not c["killed"]]
    if ok:
        best = sorted(ok, key=lambda c: (-(c["return_pct"] / max(c["max_dd_pct"], 1e-9)), c["factor"], -c["spacing_bp"]))[0]
        return dict(best, choice_rule="best return / max drawdown among cells not stopped and not ruined in-sample",
                    all_stopped=False)
    stop_day = lambda c: c["days_to_kill"] if c["killed"] else (c["days_to_ruin"] or 0.0)
    best = sorted(cells, key=lambda c: (-stop_day(c), c["factor"], -c["spacing_bp"]))[0]
    return dict(best, choice_rule="every cell stopped in-sample: the one whose switch fired latest", all_stopped=True)


def gm_v1(sym):
    return json.loads((C.catalog_dir() / C.name_of(sym) / "results.json").read_text())


def _cmp(new, old):
    worst, bad = 0.0, []
    for k in REPRO_KEYS:
        a, b = new.get(k), old.get(k)
        if isinstance(a, (bool, str)) or a is None or b is None:
            if a != b:
                bad.append(k)
            continue
        d = abs(float(a) - float(b))
        worst = max(worst, d)
        if d > 1e-9 * max(1.0, abs(float(b))):
            bad.append(k)
    return worst, bad


def reproduce(sym, W, window):
    """Re-run the gm-v1 runs of one window with the switch off (the default) and compare with the gm-v1 card."""
    old = gm_v1(sym)
    worst, bad, n = 0.0, [], 0
    for var in ("no_stop", "ceiling"):
        V = old["variants"][var]
        if window == "in_sample":
            runs = [(c["spacing_bp"], c["factor"], c) for c in V["in_sample_grid"]]
            runs.append((V["chosen"]["spacing_bp"], V["chosen"]["factor"], V["in_sample"]))
        else:
            runs = [(V["chosen"]["spacing_bp"], V["chosen"]["factor"], V["held_out"])]
        for s, m, ref in runs:
            p = RN.params(sym, s, m, var)
            assert p.kill_loss_usd is None
            mt = RN.metrics(W.run(p, record=True), W.minute, W.o[0])
            w, b = _cmp(mt, ref)
            worst = max(worst, w)
            bad += ["%s %s %d/%.1f %s" % (var, window, s, m, k) for k in b]
            n += 1
    return dict(window=window, runs_compared=n, keys=list(REPRO_KEYS), max_abs_diff=worst, mismatches=bad,
                identical=not bad, gm_v1_card_created_utc=old["created_utc"])


def windows(sym, upto):
    bn = D.SYMBOLS[sym]
    k = D.klines(bn, RN.SPLIT["in_sample"][0], RN.SPLIT[upto][1])
    fund = D.funding(bn, RN.SPLIT["in_sample"][0], RN.SPLIT[upto][1])
    IS = RN.Window(k, fund, *RN.SPLIT["in_sample"])
    HO = RN.Window(k, fund, *RN.SPLIT["held_out"]) if upto == "held_out" else None
    return IS, HO, fund


def evaluate(W, p, log, name):
    R = W.run(p)
    v = RN.metrics(R, W.minute, W.o[0])
    v["rolling"], _ = RN.rolling(W, p)
    log(name, "ret %.2f%% dd %.2f%% killed %s %s realised %s" % (v["return_pct"], v["max_dd_pct"], v["killed"],
                                                                  v["kill_at"], v["kill_loss_realised_usd"]))
    v["bootstrap"] = RN.bootstrap(W, p)
    log(name, "bootstrap kill90", v["bootstrap"]["kill_share_90"], "mean", v["bootstrap"]["ret_mean_pct"])
    return v


def phase_in_sample(sym, log):
    out = D.OUT / sym
    out.mkdir(parents=True, exist_ok=True)
    IS, _, fund = windows(sym, "in_sample")
    log("bars in-sample", len(IS.o))
    cells = []
    for s in RN.SPACINGS:
        for m in RN.FACTORS:
            p = params_ks(sym, s, m)
            cells.append(dict(spacing_bp=s, factor=m, **RN.metrics(IS.run(p), IS.minute, IS.o[0])))
            c = cells[-1]
            log("cell", s, m, "ret %.2f dd %.2f killed %s %s" % (c["return_pct"], c["max_dd_pct"], c["killed"], c["kill_at"]))
    pick = choose_ks(cells)
    log("chosen", pick["spacing_bp"], pick["factor"], "ALL STOPPED" if pick["all_stopped"] else "")
    p = params_ks(sym, pick["spacing_bp"], pick["factor"])
    res = dict(symbol=sym, phase="in_sample", prereg_sha256_in_sample=prereg_sha(),
               chosen=dict(spacing_bp=pick["spacing_bp"], factor=pick["factor"], tp_bp=pick["spacing_bp"],
                           max_levels=None, kill_loss_usd=KILL_USD, kill_mode="tick", rule=pick["choice_rule"],
                           all_stopped_in_sample=pick["all_stopped"]),
               in_sample_grid=cells, in_sample=evaluate(IS, p, log, "in_sample"),
               reproduction=[reproduce(sym, IS, "in_sample")])
    log("reproduction in-sample", res["reproduction"][0]["identical"], res["reproduction"][0]["max_abs_diff"],
        res["reproduction"][0]["mismatches"][:5])
    res["in_sample_done_utc"] = now()
    (out / (TAG + "_in_sample.json")).write_text(json.dumps(res, indent=1, default=float) + "\n")
    return res


def a6_line(sym, ch):
    return "* %s: spacing %d bp, factor %.1f" % (sym, ch["spacing_bp"], ch["factor"])


def a6_recorded(text, line):
    marker = "## A.6"
    return marker in text and line in text.split(marker, 1)[1]


def worst_loss(res):
    """Worst realised loss and overshoot over every simulated account with the switch (tick mode, base costs)."""
    rows = []
    for w in ("in_sample", "held_out"):
        v = res[w]
        if v["killed"]:
            rows.append((v["kill_loss_realised_usd"], v["kill_gap_overshoot_usd"], w + " path"))
        for H in RN.HORIZONS:
            r = v["rolling"]["h%d" % H]
            if r.get("kill_loss_worst_usd") is not None:
                rows.append((r["kill_loss_worst_usd"], r["kill_gap_overshoot_worst_usd"], w + " rolling %d d" % H))
        b = v["bootstrap"]
        if b.get("kill_loss_worst_usd") is not None:
            rows.append((b["kill_loss_worst_usd"], b["kill_gap_overshoot_worst_usd"], w + " bootstrap"))
    if not rows:
        return dict(fired_anywhere=False)
    top = max(rows, key=lambda r: r[0])
    return dict(fired_anywhere=True, realised_loss_usd=top[0], overshoot_usd=top[0] - KILL_USD, where=top[2],
                gap_overshoot_worst_usd=max(r[1] for r in rows))


def claim_ok(res):
    v = res["held_out"]
    return bool(v["return_pct"] > 0 and not v["killed"] and not v["ruined"] and not res["in_sample"]["ruined"]
                and v["rolling"]["h90"]["ruined"] == 0 and v["bootstrap"]["ruin_share_90"] == 0
                and (v["rolling"]["h90"]["ret_mean_pct"] if v["rolling"]["h90"]["ret_mean_pct"] is not None else -1) > 0
                and v["bootstrap"]["ret_mean_pct"] > 0)


def gm_v1_summary(sym):
    g = gm_v1(sym)
    out = dict()
    for var in ("no_stop", "ceiling"):
        V = g["variants"][var]
        out[var] = dict(chosen=V["chosen"])
        for w in ("in_sample", "held_out"):
            x = V[w]
            out[var][w] = dict(return_pct=x["return_pct"], max_dd_pct=x["max_dd_pct"], ruined=x["ruined"],
                               ruin_at=x["ruin_at"], bootstrap_ruin_share_90=x["bootstrap"]["ruin_share_90"],
                               rolling_h90=dict(n=x["rolling"]["h90"]["n"], ruined=x["rolling"]["h90"]["ruined"]))
    return out


def phase_held_out(sym, log):
    out = D.OUT / sym
    ck = out / (TAG + "_in_sample.json")
    if not ck.exists():
        raise SystemExit("run --phase in_sample first")
    res = json.loads(ck.read_text())
    line = a6_line(sym, res["chosen"])
    if not a6_recorded(RN.PREREG.read_text(), line):
        raise SystemExit("PREREGISTRATION.md A.6 must record %r before the held-out run" % line)
    res["prereg_sha256"] = prereg_sha()
    res["held_out_started_utc"] = now()
    IS, HO, fund = windows(sym, "held_out")
    log("bars held-out", len(HO.o))
    ch = res["chosen"]
    p = params_ks(sym, ch["spacing_bp"], ch["factor"])
    res["held_out"] = evaluate(HO, p, log, "held_out")
    sens = dict()
    for label, cost, mode in (("bar_close_monitoring", None, "bar_close"),
                              ("fee_5bp", RN.side_cost(sym, fee=RN.FEE_ALT_BP), "tick"),
                              ("cfd_costs", RN.side_cost(sym, "cfd"), "tick")):
        pp = params_ks(sym, ch["spacing_bp"], ch["factor"], cost, mode)
        row = dict(side_cost_bp=pp.side_cost_bp, kill_mode=mode)
        for name, W in (("in_sample", IS), ("held_out", HO)):
            mt = RN.metrics(W.run(pp), W.minute, W.o[0])
            row[name] = dict((x, mt[x]) for x in ("return_pct", "max_dd_pct", "ruined", "ruin_at", "killed", "kill_at",
                                                  "kill_cause", "kill_loss_at_fire_usd", "kill_loss_realised_usd"))
        sens[label] = row
        log("sensitivity", label, row["held_out"]["return_pct"], row["held_out"]["kill_at"])
    res["sensitivity"] = sens
    res["reproduction"].append(reproduce(sym, HO, "held_out"))
    log("reproduction held-out", res["reproduction"][-1]["identical"], res["reproduction"][-1]["max_abs_diff"])
    hdr = RN.header(sym, IS, HO, fund)
    hdr.pop("variants")
    res.update(hdr)
    res["phase"] = "done"
    res["variant"] = "no level limit, no exposure cap, account kill switch at -%d USD (flatten, cancel, stop)" % KILL_USD
    res["kill_loss_usd"] = KILL_USD
    res["worst_realised"] = worst_loss(res)
    rows = G.ladder(RN.params(sym, ch["spacing_bp"], ch["factor"], "no_stop"), p0=1.0, n=24)
    hit = next((r for r in rows if r["loss_at_level"] >= KILL_USD), None)
    res["ladder_kill"] = None if hit is None else dict(
        levels_held=hit["level"] + 1, move_to_level_pct=hit["move_to_level_pct"], loss_at_level_usd=hit["loss_at_level"],
        cum_notional_at_level_usd=hit["cum_notional_at_level"])
    res["claim"] = dict(edge_claimed=claim_ok(res), rule="held-out return > 0 with the switch not fired, no ruin, mean "
                        "held-out rolling 90-day return > 0, mean held-out bootstrap 90-day return > 0 (addendum A.5)")
    res["gm_v1"] = gm_v1_summary(sym)
    res["held_out_done_utc"] = now()
    (out / (TAG + "_results.json")).write_text(json.dumps(res, indent=1, default=float) + "\n")
    from research.archive.grid_martingale import card_ks
    card_ks.write(res)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", required=True, choices=sorted(D.SYMBOLS))
    ap.add_argument("--phase", required=True, choices=("in_sample", "held_out"))
    a = ap.parse_args(argv)
    t0 = time.time()

    def log(*x):
        print("[%s %s %7.1fs]" % (a.symbol, a.phase, time.time() - t0), *x, flush=True)

    (phase_in_sample if a.phase == "in_sample" else phase_held_out)(a.symbol, log)
    log("done")


if __name__ == "__main__":
    main()
