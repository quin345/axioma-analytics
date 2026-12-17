"""Catalog card of the grid + martingale research (card.md + results.json, never strategy.toml or card.json).

research/archive/strategy_catalog/<SYMBOL>-grid-martingale/: card.md (summary, same layout as the factory cards) and
results.json (every number). Without card.json the factory's regenerate()/write_index() skip the folder; without
strategy.toml the admin deploy loader never lists it.
"""
from __future__ import annotations

import json
import pathlib

from research.archive.grid_martingale import RESEARCH_DIR

HEADER = "RESEARCH ONLY - demo-only at most - NOT deployable to live"
SPLIT_TEXT = [
    ("in-sample", "2025-12-11 .. 2026-07-31", "choose spacing and martingale factor"),
    ("embargo", "2026-08-01 .. 2026-08-01", "unused"),
    ("held-out", "2026-08-02 .. 2026-11-19", "frozen choice evaluated once; never seen by the choice"),
    ("forward", "2026-11-20 .. None", "sealed, not read"),
]
BINANCE = dict(XAUUSD="XAUUSDT", BTCUSD="BTCUSDT", ETHUSD="ETHUSDT")


def catalog_dir():
    return RESEARCH_DIR / "archive" / "strategy_catalog"


def name_of(sym):
    return sym + "-grid-martingale"


def _head(sym):
    return ["# " + name_of(sym), "", "**" + HEADER + "**", ""]


def _split():
    L = ["## Data window (split fixed before the run, PREREGISTRATION.md section 2)", ""]
    for seg, days, use in SPLIT_TEXT:
        L.append("* " + seg + ": " + days + " (" + use + ")")
    return L + [""]


def skeleton(sym):
    """The card before any result: header, deploy status, split (written before the backtest runs)."""
    d = catalog_dir() / name_of(sym)
    d.mkdir(parents=True, exist_ok=True)
    L = _head(sym) + [
        "**Deploy status: NOT DEPLOYABLE** (research only; no strategy.toml, not in the deploy catalog, no bot, unit "
        "or cron job runs it). Results pending: the backtest has not been run yet.", "",
        "Pre-registration: research/grid_martingale/PREREGISTRATION.md (gm-v1). Price series: Binance "
        + BINANCE[sym] + " 1m klines.", ""] + _split()
    (d / "card.md").write_text("\n".join(L) + "\n")


def pct(x, nd=1):
    return "-" if x is None else ("%+." + str(nd) + "f %%") % x


def num(x, nd=2):
    return "-" if x is None else ("%." + str(nd) + "f") % x


def share(n_ruined, n):
    return "-" if not n else "%d / %d (%.0f %%)" % (n_ruined, n, 100.0 * n_ruined / n)


def _verdict(res):
    v = res["variants"]["no_stop"]["held_out"]
    if res["claim"]["edge_claimed"]:
        return ("held-out edge under the pre-registered rule: held-out return " + pct(v["return_pct"])
                + " with max drawdown " + num(v["max_dd_pct"], 1) + " %")
    why = []
    if v["ruined"]:
        why.append("the held-out account was ruined on " + str(v["ruin_at"]))
    elif v["return_pct"] <= 0:
        why.append("held-out return " + pct(v["return_pct"]))
    r = v["rolling"]
    if r["h30"]["ruined"] or r["h90"]["ruined"]:
        why.append("held-out rolling starts ruined: " + share(r["h30"]["ruined"], r["h30"]["n"]) + " within 30 days, "
                   + share(r["h90"]["ruined"], r["h90"]["n"]) + " within 90 days")
    if v["bootstrap"]["ruin_share_90"] > 0:
        why.append("held-out bootstrap: %.0f %% of 90-day paths ruined" % (100 * v["bootstrap"]["ruin_share_90"]))
    return ("no claimable edge - held-out return " + pct(v["return_pct"]) + " with max drawdown "
            + num(v["max_dd_pct"], 1) + " %; " + "; ".join(why))


VARIANT_LABEL = dict(no_stop="no stop, no cap (headline)", ceiling="explicit ceiling (comparison)")
WINDOW_LABEL = dict(in_sample="in-sample", held_out="held-out")


def _exposure(v):
    return "%.1fx / %.1fx / %d, %d" % (v["max_gross_x_equity0"], v["max_leverage"], v["max_levels_long"],
                                         v["max_levels_short"])


def _ruin_cell(v):
    return ("yes, " + v["ruin_at"] + " (day %.1f)" % v["days_to_ruin"]) if v["ruined"] else "no"


def _recovery(v):
    if v["ruined"]:
        return "never (ruined)"
    if v["recovered_at_end"] or v["underwater_at_end_days"] < 0.1:
        return "longest %.1f d; at peak at end" % v["longest_underwater_days"]
    return "longest %.1f d; %.1f d below peak at end" % (v["longest_underwater_days"], v["underwater_at_end_days"])


def results_table(res):
    L = ["| Variant | Window | Spacing / factor | Return | Max DD | Worst exposure: gross x equity0 / peak leverage / "
         "deepest level L, S (leverage 200x = liquidated: 1 / 0.5 %) | Ruined | Rolling ruin 30 d | Rolling ruin 90 d | Bootstrap ruin 30 d / 90 d | "
         "Underwater, recovery |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for var in ("no_stop", "ceiling"):
        V = res["variants"][var]
        ch = V["chosen"]
        cell = "%d bp / %.1f" % (ch["spacing_bp"], ch["factor"]) + (" (max %d levels)" % ch["max_levels"] if ch["max_levels"] else "")
        for w in ("in_sample", "held_out"):
            v = V[w]
            r, b = v["rolling"], v["bootstrap"]
            L.append("| " + " | ".join([
                VARIANT_LABEL[var], WINDOW_LABEL[w], cell, pct(v["return_pct"]), num(v["max_dd_pct"], 1) + " %",
                _exposure(v), _ruin_cell(v), share(r["h30"]["ruined"], r["h30"]["n"]),
                share(r["h90"]["ruined"], r["h90"]["n"]),
                "%.0f %% / %.0f %%" % (100 * b["ruin_share_30"], 100 * b["ruin_share_90"]), _recovery(v)]) + " |")
    return L


def _words_window(res, var, w):
    v = res["variants"][var][w]
    start = res["split"][w][0]
    eq0 = res["equity0"]
    if v["ruined"]:
        s = ("Started with %s USD on %s: ruined on %s after %.1f days, when the price had moved %+.1f %% from the "
             "window's first price; the account was liquidated and everything was lost. Before that, gross exposure "
             "reached %.1fx the starting equity and the deepest basket held %d levels."
             % ("{:,.0f}".format(eq0), start, v["ruin_at"], v["days_to_ruin"], v["ruin_move_from_start_pct"],
                v["max_gross_x_equity0"], max(v["max_levels_long"], v["max_levels_short"])))
    else:
        s = ("Started with %s USD on %s: ended at %s USD (%s) with a worst drawdown of %.1f %% (%s). Worst gross "
             "exposure %.1fx the starting equity, peak leverage %.1fx, deepest basket %d levels. Longest time below a "
             "previous equity peak %.1f days; %s."
             % ("{:,.0f}".format(eq0), start, "{:,.0f}".format(v["final_equity"]), pct(v["return_pct"]),
                v["max_dd_pct"], v["max_dd_at"], v["max_gross_x_equity0"], v["max_leverage"],
                max(v["max_levels_long"], v["max_levels_short"]), v["longest_underwater_days"],
                "back at its peak at the end" if (v["recovered_at_end"] or v["underwater_at_end_days"] < 0.1) else
                "still %.1f days below its peak at the end (not recovered)" % v["underwater_at_end_days"]))
    r, b = v["rolling"], v["bootstrap"]
    s += (" Accounts started every day in this window: %s ruined within 30 days, %s within 90 days (overlapping "
          "starts). Bootstrap (%d resampled 90-day paths): %.0f %% ruined by day 30, %.0f %% by day 90; median "
          "return %s, 5th percentile %s." % (share(r["h30"]["ruined"], r["h30"]["n"]), share(r["h90"]["ruined"], r["h90"]["n"]),
                                             b["paths"], 100 * b["ruin_share_30"], 100 * b["ruin_share_90"],
                                             pct(b["ret_median_pct"]), pct(b["ret_p05_pct"])))
    return s


def _ladder_summary(rows, m, s_bp, eq0):
    over = next((r for r in rows if r["cum_notional_x_equity"] > 1.0), None)
    ruin = next((r for r in rows if r["ruin_before_next"]), None)
    out = "m = %.1f, spacing %d bp: level k is %.1f^k x the base (%s USD). " % (m, s_bp, m, "{:,.0f}".format(rows[0]["level_notional"]))
    if over:
        out += ("The basket's notional passes the account's equity at level %d (%.0fx the base on that level alone), "
                "after a %.1f %% move against the first entry. " % (over["level"], over["size_mult"], over["move_to_level_pct"]))
    single = next((r for r in rows if r["level_notional"] > eq0), None)
    if single:
        out += ("A single order alone is larger than the equity at level %d (%.0fx the base, %.1f %% against the first "
                "entry). " % (single["level"], single["size_mult"], single["move_to_level_pct"]))
    if ruin:
        out += ("Without a retracement the account is ruined while holding %d levels, at a %.1f %% move against the "
                "first entry%s." % (ruin["level"] + 1, ruin["ruin_move_pct"],
                                    " (at the fill of that level)" if ruin.get("ruin_at_fill") else ""))
    return out


def ladder_table(rows):
    ruin = next((r["level"] for r in rows if r["ruin_before_next"]), len(rows) - 1)
    L = ["| Level | Size x base | Adverse move to level | Cumulative notional x equity | Loss at level (USD) | "
         "Ruin price move (this many levels held) | Ruined before next level |", "|---|---|---|---|---|---|---|"]
    for r in rows[:ruin + 1]:
        rm = "not reachable" if r["ruin_price"] <= 0 else "%.2f %%" % r["ruin_move_pct"]
        L.append("| %d | %.1f | %.2f %% | %.2f | %s | %s | %s |" % (
            r["level"], r["size_mult"], r["move_to_level_pct"], r["cum_notional_x_equity"],
            "{:,.0f}".format(r["loss_at_level"]), rm, "yes" if r["ruin_before_next"] else "no"))
    return L


def grid_table(cells):
    L = ["| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |",
         "|---|---|---|---|---|---|---|---|"]
    for c in cells:
        rd = "-" if c["ruined"] else num(c["return_pct"] / max(c["max_dd_pct"], 1e-9), 2)
        L.append("| %d | %.1f | %s | %s | %.1f %% | %s | %s | %d, %d |" % (
            c["spacing_bp"], c["factor"], c["max_levels"] or "none", pct(c["return_pct"]), c["max_dd_pct"], rd,
            ("yes, " + c["ruin_at"]) if c["ruined"] else "no", c["max_levels_long"], c["max_levels_short"]))
    return L


DATA_NOTE = dict(
    XAUUSD="Binance XAUUSDT perp 1m klines (from its listing, 2025-12-11 08:05 UTC). The icmarketssc XAUUSD CFD tick "
           "history exists (Fabric market.ct_tick since 2025-12-11) and carries the same price (SYSTEM_MAP section 9), "
           "but the perp is the execution model here; the CFD's weekend closures and gaps are not modelled.",
    BTCUSD="Binance BTCUSDT perp 1m klines. cTrader BTCUSD depth exists only for 2026-11-07 .. 11-23 (48449283/114, "
           "48664595/10026, both retired), far too short for this test.",
    ETHUSD="Binance ETHUSDT perp 1m klines. **No cTrader ETHUSD price series exists**: Fabric market.ct_tick holds "
           "XAUUSD only, market.ct_depth (Fabric) and ct_depth (QuestDB) hold no ETHUSD stream; icmarketssc symbol 10029 "
           "appears only in journalled demo trades (checked 2026-11-25).",
)

LIMITS = [
    "Bar path: open, then low and high in the order implied by the close, then close; the true order inside a "
    "minute is unknown. Fills at the level price exactly (no queue, no partial fill, no slippage beyond the delay "
    "allowance); the deepest levels would move a real book.",
    "Ruin = equity <= 0.5 % of gross notional (an assumed maintenance rate; Binance's tiers rise with position "
    "size, which would liquidate the deep baskets earlier). Hedge mode assumed. No initial-margin check: the "
    "headline variant adds levels at any leverage (the peak leverage column shows how far beyond an exchange "
    "limit it went).",
    "Base size fixed at 1 % of the starting equity (100 USD); returns scale with it, and the ruin distance shrinks "
    "as it grows.",
    "Rolling starts overlap and are not independent. The bootstrap resamples 7-day blocks, which shortens real "
    "multi-week trends, the very thing that ruins a martingale: its ruin shares can understate the risk.",
    "One market period per window (in-sample about 7.7 months, held-out 3.6 months). A held-out window without a "
    "large one-way move would show few ruins and still say nothing about the next one.",
    "CFD sensitivity uses Binance funding as the financing stand-in; the cTrader swap rates are not recorded in the "
    "repo (unverified).",
]


def write(res, root=None):
    """card.md + results.json for one symbol (never strategy.toml or card.json)."""
    sym = res["symbol"]
    d = (pathlib.Path(root) if root else catalog_dir()) / name_of(sym)
    d.mkdir(parents=True, exist_ok=True)
    V = res["variants"]
    ns, ce = V["no_stop"]["chosen"], V["ceiling"]["chosen"]
    L = _head(sym)
    L += ["**Deploy status: NOT DEPLOYABLE** (research only; no strategy.toml, not in the deploy catalog, no bot, "
          "unit or cron job runs it). Research verdict: " + _verdict(res), ""]
    L += ["Run `%s-gm-%s` (%s), pre-registration gm-v1 sha256 `%s` (research/grid_martingale/PREREGISTRATION.md), "
          "code base commit `%s`, starting equity %s USD per symbol, base order %.0f %% of it." % (
              sym, res["created_utc"].replace("-", "").replace(":", ""), res["created_utc"], res["prereg_sha256"][:12],
              res["git_commit"], "{:,.0f}".format(res["equity0"]), 100 * res["base_frac"]), ""]
    L += _split()
    L += ["## Price series", "", DATA_NOTE[sym], "",
          "Window prices (first open, last close, low, high): in-sample %s; held-out %s." % (
              ", ".join("%.2f" % x for x in res["window_prices"]["in_sample"]),
              ", ".join("%.2f" % x for x in res["window_prices"]["held_out"])), ""]
    L += ["## Strategy", "",
          "Two baskets always on, long (buys every s below its last fill) and short (sells every s above). Level k "
          "holds base x m^k; a basket closes whole at its average price +- s (take-profit) and restarts at once. "
          "**No stop loss, no level limit, no exposure cap** in the headline variant: a basket ends only at its "
          "take-profit or when the account is liquidated. The ceiling variant is the same with at most N levels per "
          "basket (N: cumulative notional at the first price <= 5x equity), still without a stop.", "",
          "* chosen on in-sample, headline (no stop, no cap): spacing %d bp, factor %.1f, take-profit %d bp (%s)"
          % (ns["spacing_bp"], ns["factor"], ns["tp_bp"], ns["rule"]),
          "* chosen on in-sample, ceiling: spacing %d bp, factor %.1f, max %d levels (%s)"
          % (ce["spacing_bp"], ce["factor"], ce["max_levels"], ce["rule"]), ""]
    if ns["all_ruined_in_sample"]:
        L += ["**Every headline cell was ruined in-sample**; the cell that survived longest was carried forward.", ""]
    for var in ("no_stop", "ceiling"):
        cells = V[var]["in_sample_grid"]
        k = sum(1 for c in cells if c["ruined"])
        L += ["In-sample, " + VARIANT_LABEL[var] + ": **%d of %d cells were ruined** on the single in-sample path; the "
              "chosen cell is a survivor of that filter, not evidence that the cell is safe." % (k, len(cells)), ""]
    L += ["## Results (starting equity %s USD; return always next to its drawdown)" % "{:,.0f}".format(res["equity0"]), ""]
    L += results_table(res) + [""]
    L += ["## Ruin picture", ""]
    for var in ("no_stop", "ceiling"):
        for w in ("held_out", "in_sample"):
            L.append("* **" + VARIANT_LABEL[var] + ", " + WINDOW_LABEL[w] + ".** " + _words_window(res, var, w))
    L.append("")
    L += ["## Doubling versus equity (one basket, no retracement)", ""]
    s_bp = res["ladder_spacing_bp"]
    for key in sorted(res["ladder"]):
        m = float(key[1:])
        rows = res["ladder"][key]
        L += ["* " + _ladder_summary(rows, m, s_bp, res["equity0"]), ""]
        L += ladder_table(rows) + [""]
    L += ["Costs of the fills are included; the other basket's level 0 (it offsets one base) is ignored.", ""]
    L += ["## In-sample grid (the choice; held-out never used)", ""]
    for var in ("no_stop", "ceiling"):
        L += ["### " + VARIANT_LABEL[var], ""] + grid_table(V[var]["in_sample_grid"]) + [""]
    L += ["## Cost sensitivity (chosen cells, not used for the choice)", "",
          "| Variant | Costs | Side cost (bp) | In-sample return / DD | Held-out return / DD |", "|---|---|---|---|---|"]
    for var in ("no_stop", "ceiling"):
        for lab, row in V[var]["sensitivity"].items():
            cell = lambda x: pct(x["return_pct"]) + " / " + num(x["max_dd_pct"], 1) + " %" + (" (ruined " + x["ruin_at"] + ")" if x["ruined"] else "")
            L.append("| %s | %s | %.3f | %s | %s |" % (VARIANT_LABEL[var], lab, row["side_cost_bp"], cell(row["in_sample"]), cell(row["held_out"])))
    L += ["", "## Costs", "", "```json", json.dumps(res["costs"], indent=1), "```", ""]
    L += ["## Limits", ""] + ["* " + x for x in LIMITS] + [""]
    (d / "card.md").write_text("\n".join(L))
    (d / "results.json").write_text(json.dumps(res, indent=1, default=float) + "\n")
    return d
