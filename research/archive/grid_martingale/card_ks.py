"""Catalog card of the 500 USD kill switch variant (card.md + results.json, never strategy.toml or card.json).

research/archive/strategy_catalog/<SYMBOL>-grid-killswitch500/. Without card.json the factory's regenerate()/write_index()
skip the folder; without strategy.toml the admin deploy loader never lists it.
"""
from __future__ import annotations

import json
import pathlib

from research.archive.grid_martingale import card as C

HEADER = "RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog."
WINDOW_LABEL = dict(in_sample="in-sample", held_out="held-out")
pct, num, share = C.pct, C.num, C.share


def name_of(sym):
    return sym + "-grid-killswitch500"


def usd(x, nd=0):
    if x is None:
        return "-"
    if abs(x) < 0.5 * 10 ** -nd:
        x = 0.0                         # no "-0.00"
    return ("{:,.%df}" % nd).format(x)


def _fired(v):
    if not v["killed"]:
        return "never"
    return "%s (day %.1f, %s)" % (v["kill_at"], v["days_to_kill"], v["kill_cause"])


CAUSE = dict(continuous="none: it fired at the exact threshold price inside a bar",
             gap="a price gap between bars (it could only fire at the next open)",
             fill_cost="the cost of the grid fill that crossed the threshold",
             funding="a funding payment", bar_close="the move inside the minute before the bar's close")


def _loss(v):
    if not v["killed"]:
        return "-"
    head = "%s / %s (overshoot %s: " % (usd(v["kill_loss_at_fire_usd"]), usd(v["kill_loss_realised_usd"]),
                                        usd(v["kill_overshoot_usd"]))
    if abs(v["kill_gap_overshoot_usd"]) < 0.005:
        return head + "all closing cost)"
    return head + "%s at the fire from %s + closing cost %s)" % (usd(v["kill_gap_overshoot_usd"]),
                                                                 v["kill_cause"].replace("_", " "),
                                                                 usd(v["kill_close_cost_usd"]))


def _hit(r):
    return "-" if not r["n"] else "%d / %d (%.0f %%)" % (r["killed"], r["n"], 100.0 * r["killed"] / r["n"])


def results_table(res):
    ch = res["chosen"]
    cell = "%d bp / %.1f" % (ch["spacing_bp"], ch["factor"])
    L = ["| Window | Spacing / factor | Return | Max DD | Switch fired | Loss when it fired / realised loss, USD | "
         "Rolling 90-day starts that hit the switch | Bootstrap 90-day paths that hit the switch | Mean 90-day return: "
         "rolling / bootstrap | Ruined |", "|---|---|---|---|---|---|---|---|---|---|"]
    for w in ("in_sample", "held_out"):
        v = res[w]
        r, b = v["rolling"]["h90"], v["bootstrap"]
        L.append("| " + " | ".join([
            WINDOW_LABEL[w], cell, pct(v["return_pct"]), num(v["max_dd_pct"], 1) + " %", _fired(v), _loss(v), _hit(r),
            "%d / %d (%.0f %%)" % (round(b["kill_share_90"] * b["paths"]), b["paths"], 100 * b["kill_share_90"]),
            pct(r["ret_mean_pct"]) + " / " + pct(b["ret_mean_pct"]),
            ("yes, " + v["ruin_at"]) if v["ruined"] else "no"]) + " |")
    return L


def _verdict(res):
    v = res["held_out"]
    if res["claim"]["edge_claimed"]:
        return ("held-out edge under addendum A.5: held-out return " + pct(v["return_pct"]) + " with max drawdown "
                + num(v["max_dd_pct"], 1) + " %, switch not fired")
    why = []
    if v["killed"]:
        why.append("the switch fired on the held-out path on %s (realised loss %s USD)" % (
            v["kill_at"], usd(v["kill_loss_realised_usd"])))
    elif v["return_pct"] <= 0:
        why.append("the held-out return is not positive (the switch did not fire)")
    if v["ruined"]:
        why.append("the held-out account was ruined on " + str(v["ruin_at"]))
    r, b = v["rolling"]["h90"], v["bootstrap"]
    if r["ret_mean_pct"] is not None and r["ret_mean_pct"] <= 0:
        why.append("mean held-out rolling 90-day return " + pct(r["ret_mean_pct"]))
    if b["ret_mean_pct"] <= 0:
        why.append("mean held-out bootstrap 90-day return " + pct(b["ret_mean_pct"]))
    if r["ruined"] or b["ruin_share_90"] > 0:
        why.append("ruin still occurs in held-out rolling starts or bootstrap paths")
    return ("no claimable edge - held-out return " + pct(v["return_pct"]) + " with max drawdown "
            + num(v["max_dd_pct"], 1) + " %; " + "; ".join(why or ["claim rule not met"]))


def _words(res, w):
    v = res[w]
    start = res["split"][w][0]
    if v["killed"]:
        s = ("Started with 10,000 USD on %s. The switch fired on %s (day %.1f) at %s, %+.1f %% from the window's first "
             "price. It closed %s USD of gross notional (deepest basket %d levels). Loss at that moment %s USD "
             "(%s USD beyond 500; cause: %s); the closing fills cost %s USD; realised "
             "loss %s USD, **%s USD beyond the 500 USD limit**. Max drawdown %.1f %% (%s): the threshold is from the "
             "starting equity, so profits made before the stop were given back as well."
             % (start, v["kill_at"], v["days_to_kill"], usd(v["kill_price"], 2), v["kill_move_from_start_pct"],
                usd(v["kill_gross_closed_usd"]), max(v["max_levels_long"], v["max_levels_short"]),
                usd(v["kill_loss_at_fire_usd"], 2), usd(v["kill_gap_overshoot_usd"], 2), CAUSE[v["kill_cause"]],
                usd(v["kill_close_cost_usd"], 2),
                usd(v["kill_loss_realised_usd"], 2), usd(v["kill_overshoot_usd"], 2), v["max_dd_pct"], v["max_dd_at"]))
    else:
        s = ("Started with 10,000 USD on %s: the switch never fired; ended at %s USD (%s), max drawdown %.1f %% (%s). "
             "Worst gross exposure %.1fx the starting equity, deepest basket %d levels."
             % (start, usd(v["final_equity"]), pct(v["return_pct"]), v["max_dd_pct"], v["max_dd_at"],
                v["max_gross_x_equity0"], max(v["max_levels_long"], v["max_levels_short"])))
    r30, r90, b = v["rolling"]["h30"], v["rolling"]["h90"], v["bootstrap"]
    worst_roll = max([x for x in (r30.get("kill_loss_worst_usd"), r90.get("kill_loss_worst_usd")) if x is not None],
                     default=None)
    s += (" Accounts started every day: %s hit the switch within 30 days, %s within 90 days (overlapping starts; "
          "%s). Bootstrap (%d resampled 90-day paths): %.0f %% hit it by day 30, %.0f %% by "
          "day 90, worst realised loss %s USD; mean return %s, median %s, 5th percentile %s."
          % (_hit(r30), _hit(r90), ("worst realised loss %s USD" % usd(worst_roll, 2)) if worst_roll is not None
             else "none of them stopped",
             b["paths"], 100 * b["kill_share_30"], 100 * b["kill_share_90"], usd(b["kill_loss_worst_usd"], 2),
             pct(b["ret_mean_pct"]), pct(b["ret_median_pct"]), pct(b["ret_p05_pct"])))
    return s


def comparison_table(res):
    L = ["| Design | Window | Spacing / factor | Return | Max DD | Ruined | Switch fired | Rolling 90-day starts ruined | "
         "Bootstrap 90-day ruin |", "|---|---|---|---|---|---|---|---|---|"]
    for var, lab in (("no_stop", "gm-v1 no stop, no cap"), ("ceiling", "gm-v1 ceiling, no stop")):
        g = res["gm_v1"][var]
        ch = g["chosen"]
        cell = "%d bp / %.1f" % (ch["spacing_bp"], ch["factor"]) + (" (max %d levels)" % ch["max_levels"] if ch["max_levels"] else "")
        for w in ("in_sample", "held_out"):
            x = g[w]
            L.append("| %s | %s | %s | %s | %s %% | %s | n/a | %s | %.0f %% |" % (
                lab, WINDOW_LABEL[w], cell, pct(x["return_pct"]), num(x["max_dd_pct"], 1),
                ("yes, " + x["ruin_at"]) if x["ruined"] else "no",
                share(x["rolling_h90"]["ruined"], x["rolling_h90"]["n"]), 100 * x["bootstrap_ruin_share_90"]))
    ch = res["chosen"]
    for w in ("in_sample", "held_out"):
        v = res[w]
        L.append("| %s | %s | %d bp / %.1f | %s | %s %% | %s | %s | %s | %.0f %% |" % (
            "**ks500 kill switch (this card)**", WINDOW_LABEL[w], ch["spacing_bp"], ch["factor"], pct(v["return_pct"]),
            num(v["max_dd_pct"], 1), ("yes, " + v["ruin_at"]) if v["ruined"] else "no", _fired(v),
            share(v["rolling"]["h90"]["ruined"], v["rolling"]["h90"]["n"]), 100 * v["bootstrap"]["ruin_share_90"]))
    return L


def detail_table(res):
    L = ["| Window | Sample | Accounts | Hit the switch | Ruined | Mean return | Median return | Worst return | "
         "Worst realised loss (USD) | Worst overshoot at the fire: gap, fill cost or funding (USD) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for w in ("in_sample", "held_out"):
        v = res[w]
        for H in (30, 90):
            r = v["rolling"]["h%d" % H]
            L.append("| %s | rolling starts, %d days | %d | %s | %d | %s | %s | %s | %s | %s |" % (
                WINDOW_LABEL[w], H, r["n"], _hit(r), r["ruined"], pct(r["ret_mean_pct"]), pct(r["ret_median_pct"]),
                pct(r["ret_worst_pct"]), usd(r["kill_loss_worst_usd"], 2), usd(r["kill_gap_overshoot_worst_usd"], 2)))
        b = v["bootstrap"]
        L.append("| %s | bootstrap, 90 days | %d | %.0f %% (by day 30: %.0f %%) | %.0f %% | %s | %s | 5th pct %s | %s | %s |" % (
            WINDOW_LABEL[w], b["paths"], 100 * b["kill_share_90"], 100 * b["kill_share_30"], 100 * b["ruin_share_90"],
            pct(b["ret_mean_pct"]), pct(b["ret_median_pct"]), pct(b["ret_p05_pct"]), usd(b["kill_loss_worst_usd"], 2),
            usd(b["kill_gap_overshoot_worst_usd"], 2)))
    return L


def grid_table(cells):
    L = ["| Spacing (bp) | Factor | Return | Max DD | Return / DD | Switch fired | Realised loss (USD) | Ruined | "
         "Deepest level L, S |", "|---|---|---|---|---|---|---|---|---|"]
    for c in cells:
        rd = "-" if (c["ruined"] or c["killed"]) else num(c["return_pct"] / max(c["max_dd_pct"], 1e-9), 2)
        L.append("| %d | %.1f | %s | %.1f %% | %s | %s | %s | %s | %d, %d |" % (
            c["spacing_bp"], c["factor"], pct(c["return_pct"]), c["max_dd_pct"], rd,
            c["kill_at"] if c["killed"] else "never", usd(c["kill_loss_realised_usd"], 2),
            ("yes, " + c["ruin_at"]) if c["ruined"] else "no", c["max_levels_long"], c["max_levels_short"]))
    return L


def sensitivity_table(res):
    L = ["| Sensitivity | Side cost (bp) | Switch checked | In-sample return / DD / switch | Held-out return / DD / switch |",
         "|---|---|---|---|---|"]
    lab = dict(bar_close_monitoring="switch checked once per 1m bar, filled at its close", fee_5bp="fee 5 bp per side",
               cfd_costs="cTrader CFD costs")
    for k, row in res["sensitivity"].items():
        cell = lambda x: "%s / %s %% / %s" % (pct(x["return_pct"]), num(x["max_dd_pct"], 1), (
            "fired %s, realised %s USD" % (x["kill_at"], usd(x["kill_loss_realised_usd"], 2)) if x["killed"] else "never")
            + (" (ruined %s)" % x["ruin_at"] if x["ruined"] else ""))
        L.append("| %s | %.3f | %s | %s | %s |" % (lab.get(k, k), row["side_cost_bp"],
                                                   "every path point" if row["kill_mode"] == "tick" else "bar close",
                                                   cell(row["in_sample"]), cell(row["held_out"])))
    return L


LIMITS = [
    "The switch closes the whole position at one price with no market impact. At the deepest levels the gross "
    "notional closed is many times the account; a real close of that size would move the price against it, so the "
    "realised loss here is a lower bound.",
    "Inside a 1-minute bar the price path is modelled (open, low/high, high/low, close) and the switch fires at the "
    "exact crossing price, as if equity were watched tick by tick and the close were instant. The bar-close "
    "sensitivity shows what once-a-minute polling costs.",
    "Gaps: a Binance perp trades around the clock, so 1m open-to-previous-close gaps are small. The cTrader XAUUSD "
    "CFD closes every weekend and daily; its gaps (not modelled here) would make the overshoot larger.",
    "Grid orders inside a gap are booked at their level prices (pre-registered convention, section 4); a real gap "
    "would fill them at the open.",
    "The threshold is fixed at 9,500 USD and does not trail: an account that first earned 3,000 USD loses 3,500 USD "
    "from its peak before the switch fires.",
    "One market period per window (in-sample about 7.7 months, held-out 3.6 months); rolling starts overlap; the "
    "7-day block bootstrap shortens real multi-week trends.",
    "The in-sample re-pick looks at 15 cells on one path and keeps the best; the chosen cell is a survivor of that "
    "filter.",
]


def write(res, root=None):
    """card.md + results.json for one symbol (never strategy.toml or card.json)."""
    sym = res["symbol"]
    d = (pathlib.Path(root) if root else C.catalog_dir()) / name_of(sym)
    d.mkdir(parents=True, exist_ok=True)
    ch = res["chosen"]
    L = ["# " + name_of(sym), "", "**" + HEADER + "**", "",
         "**Deploy status: NOT DEPLOYED** (research only; card.md and results.json only, no strategy.toml and no "
         "card.json, so neither the deploy loader nor the factory index lists it; no bot, config, unit or cron job "
         "runs it). Research verdict: " + _verdict(res), "",
         "Run `%s-ks500-%s`, pre-registration gm-v1 + addendum A (ks500), research/grid_martingale/PREREGISTRATION.md "
         "sha256 `%s` at the held-out run (`%s` at the in-sample run, before A.6 was appended); in-sample phase done "
         "%s, held-out run started %s; code base `%s`." % (
             sym, res["created_utc"].replace("-", "").replace(":", ""), res["prereg_sha256"][:12],
             res["prereg_sha256_in_sample"][:12], res["in_sample_done_utc"], res["held_out_started_utc"],
             res["git_commit"]), ""]
    L += C._split()
    L += ["## Price series", "", C.DATA_NOTE[sym], "",
          "Window prices (first open, last close, low, high): in-sample %s; held-out %s." % (
              ", ".join("%.2f" % x for x in res["window_prices"]["in_sample"]),
              ", ".join("%.2f" % x for x in res["window_prices"]["held_out"])), ""]
    k = sum(1 for c in res["in_sample_grid"] if c["killed"])
    L += ["## Strategy and the kill switch", "",
          "The gm-v1 grid + martingale unchanged: two baskets always on, long (buys every s below its last fill) and "
          "short (sells every s above), level k holds 100 USD x m^k, a basket closes whole at its average price +- s "
          "and restarts; no level limit, no exposure cap. Account: 10,000 USD per symbol, Binance taker costs and "
          "funding as in gm-v1.", "",
          "**Kill switch:** when the account's loss from its starting 10,000 USD reaches 500 USD (equity <= 9,500 "
          "USD, open positions marked to market) every position is closed at the market price, every grid order is "
          "cancelled and the account stops trading for the rest of the run. Inside a bar it fires at the exact "
          "price where equity reaches 9,500 USD; after a gap (previous close to open) it can only fire at the open; "
          "the closing fills pay the normal cost. Overshoot = realised loss - 500 USD.", "",
          "* chosen on in-sample with the switch on (addendum A.3, re-picked): spacing %d bp, factor %.1f, "
          "take-profit %d bp (%s)" % (ch["spacing_bp"], ch["factor"], ch["tp_bp"], ch["rule"]),
          "* gm-v1 choice without the switch, for comparison: no stop %d bp / %.1f, ceiling %d bp / %.1f" % (
              res["gm_v1"]["no_stop"]["chosen"]["spacing_bp"], res["gm_v1"]["no_stop"]["chosen"]["factor"],
              res["gm_v1"]["ceiling"]["chosen"]["spacing_bp"], res["gm_v1"]["ceiling"]["chosen"]["factor"]),
          "* in-sample, **the switch fired in %d of %d cells** on the single in-sample path" % (k, len(res["in_sample_grid"])),
          ""]
    if ch["all_stopped_in_sample"]:
        L += ["**Every cell's switch fired in-sample**; the cell that lasted longest was carried forward.", ""]
    L += ["## Results (starting equity 10,000 USD; return always next to its drawdown)", ""]
    L += results_table(res) + [""]
    L += ["Loss column: loss marked to market at the moment the switch fired / realised loss after closing (USD). "
          "Overshoot = realised - 500.", ""]
    L += ["## The overshoot, in plain words", ""]
    for w in ("held_out", "in_sample"):
        L.append("* **" + WINDOW_LABEL[w] + ".** " + _words(res, w))
    wr = res["worst_realised"]
    if wr["fired_anywhere"]:
        L.append("* **Worst over every simulated account** (both windows: single paths, rolling starts, bootstrap "
                 "paths): realised loss %s USD (%s), i.e. %s USD beyond the 500 USD limit. The largest loss beyond "
                 "500 USD already present at the moment of firing (price gap, fill cost or funding) was %s USD in any "
                 "account; the rest of every overshoot is the cost of closing the position."
                 % (usd(wr["realised_loss_usd"], 2), wr["where"].replace("_", "-"), usd(wr["overshoot_usd"], 2),
                    usd(wr["gap_overshoot_worst_usd"], 2)))
    bc = res["sensitivity"].get("bar_close_monitoring")
    if bc:
        parts = []
        for w in ("in_sample", "held_out"):
            x = bc[w]
            parts.append("%s: %s" % (WINDOW_LABEL[w], ("fired %s, realised loss %s USD" % (x["kill_at"], usd(x["kill_loss_realised_usd"], 2)))
                                     if x["killed"] else "never fired"))
        L.append("* **If the switch is checked only once a minute** (at each bar's close, filled there): " + "; ".join(parts) + ".")
    lk = res.get("ladder_kill")
    if lk:
        L.append("* One basket alone with no retracement (spacing %d bp, factor %.1f, costs included) is 500 USD down "
                 "by the time its order number %d fills (the first order is number 1), a %.2f %% move against its first entry, with up to %s USD of notional "
                 "open: the stop closes a position up to %.0fx the loss it limits. On real paths both baskets and the "
                 "profits made before the stop change this (see the gross notional closed above)." % (
                     ch["spacing_bp"], ch["factor"], lk["levels_held"], lk["move_to_level_pct"],
                     usd(lk["cum_notional_at_level_usd"]), lk["cum_notional_at_level_usd"] / 500.0))
    L.append("")
    L += ["## Comparison with the earlier no-stop results (gm-v1, unchanged)", ""] + comparison_table(res) + [""]
    L += ["## Rolling starts and bootstrap", ""] + detail_table(res) + [""]
    L += ["## In-sample grid with the switch (the choice; held-out never used)", ""] + grid_table(res["in_sample_grid"]) + [""]
    L += ["## Sensitivities (chosen cell, not used for the choice or the claim)", ""] + sensitivity_table(res) + [""]
    L += ["## Reproduction check (switch off)", ""]
    for rp in res["reproduction"]:
        L.append("* %s: %d gm-v1 runs re-run with the switch off: %s (largest absolute difference %.3g over %s)." % (
            WINDOW_LABEL[rp["window"]], rp["runs_compared"], "identical to the gm-v1 card" if rp["identical"]
            else "MISMATCH " + ", ".join(rp["mismatches"][:5]), rp["max_abs_diff"], ", ".join(rp["keys"])))
    L += ["", "## Costs", "", "```json", json.dumps(res["costs"], indent=1), "```", ""]
    L += ["## Limits", ""] + ["* " + x for x in LIMITS] + [""]
    (d / "card.md").write_text("\n".join(L))
    (d / "results.json").write_text(json.dumps(res, indent=1, default=float) + "\n")
    return d
