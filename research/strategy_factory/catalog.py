"""The strategy catalog: research/strategy_catalog/SYMBOL-strat-name/ (card.json, card.md, family_stub.toml)
plus INDEX.md / index.json listing every strategy. Small files only; large run outputs stay in
research/output/strategy_factory/RUN_ID (gitignored).

Naming (PREREGISTRATION.md section 9): strat-name = role slugs in the order direction, confirm, filter, size
(journal omitted); no direction pick -> "noedge" + the survivor slugs (or "none"); an existing name from another
run gets -r2, -r3, ... The card can later become a deployable family file (docs/STRATEGY_FAMILIES.md on branch
feat/poc-family-deploy): family_stub.toml carries [family] (code left to the owner), [research] provenance and
[[pick]] rows; [deploy] is written only when the bot implements every role (it does not yet: bot_gaps).
"""
import json
import re

import numpy as np

from . import paths as P
from . import registry as R

NAME_RE = re.compile(r"^[A-Z0-9]+-[a-z0-9]+(-[a-z0-9]+)*$")
BT = chr(96)
DQ = chr(34)


def strat_name(picks):
    by_role = dict((p["role"], p["slug"]) for p in picks)
    if "direction" in by_role:
        parts = [by_role[r] for r in R.ROLE_ORDER if r in by_role]
    else:
        parts = ["noedge"] + ([p["slug"] for p in picks] or ["none"])
    return "-".join(parts)


def unique_name(symbol, strat, run_id, root=None):
    root = root or P.catalog_dir()
    base = symbol + "-" + strat
    name, k = base, 1
    while (root / name / "card.json").exists():
        try:
            if json.loads((root / name / "card.json").read_text()).get("run_id") == run_id:
                break
        except ValueError:
            pass
        k += 1
        name = base + "-r" + str(k)
    if not NAME_RE.match(name):
        raise ValueError("bad strategy name " + name)
    return name


def _clean(x):
    """JSON-safe copy (NaN/inf -> None, numpy scalars -> python, timestamps -> str)."""
    if isinstance(x, dict):
        return dict((str(k), _clean(v)) for k, v in x.items() if not str(k).startswith("_"))
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return float(x) if np.isfinite(x) else None
    if hasattr(x, "isoformat"):
        return x.isoformat()
    return x


def _f(x, fmt="+.2f"):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "-"
    return format(x, fmt)


def _code(s):
    return BT + str(s) + BT


def card_md(c):
    v = c["verdict"]
    L = ["# " + c["name"], "",
         "**Verdict: " + v["grade"] + "** - " + "; ".join(v["reasons"]), "",
         "Run " + _code(c["run_id"]) + " (" + c["created_utc"] + "), pre-registration " + c["prereg"]["version"]
         + " sha256 " + _code(c["prereg"]["sha256"][:12]) + " (lock ok: " + str(c["prereg"]["lock_ok"]) + "), commit "
         + _code(c.get("git_commit")) + "." + (" **DRY RUN: not evidence.**" if c.get("dry_run") else ""), "",
         "## Data window", ""]
    for k, w in c["data"]["segments"].items():
        L.append("* " + k + ": " + str(w[0]) + " .. " + str(w[1]))
    L += ["", "## Top 3 and roles", "",
          "| Rank | Key | Hypothesis | Role | h | Disc pIC (t) | q | Val pIC (t, p) | Test pIC (t) |",
          "|---|---|---|---|---|---|---|---|---|"]
    tic = c.get("test_ic") or dict()
    for p in c["top3"]:
        t = tic.get(p["key"]) or dict()
        L.append("| " + " | ".join([str(p["rank"]), p["key"], p["name"], p["role"], str(p["horizon"]),
                                     _f(p["disc_pic"], "+.4f") + " (" + _f(p["disc_t"]) + ")", _f(p["q"], ".3f"),
                                     _f(p["val_pic"], "+.4f") + " (" + _f(p["val_t"]) + ", " + _f(p["val_p"], ".3f") + ")",
                                     _f(t.get("pic"), "+.4f") + " (" + _f(t.get("t")) + ")"]) + " |")
    if not c["top3"]:
        L.append("| - | - | no survivor | - | - | - | - | - | - |")
    s = c["strategy"]
    L += ["", "## Strategy", "",
          "hold " + str(s.get("hold_bars")) + " bars, entry_z " + str(s.get("entry_z")) + " (chosen on discovery), z over "
          + str(s["zwindow"]) + " bars, stop " + str(s["stop_k"]) + " x sigma_bar, size x0.5 when z_size > "
          + str(s["size_z"]) + ", filter z > " + str(s["filter_z"]) + ", primary path " + s["primary_path"] + ".", "",
          "## Backtest (size-weighted bp per trade; test = the verdict window)", "",
          "| Path | Segment | Trades | Gross | Net | Net 90% lower | Hit | Sharpe/day (ann) | Max DD | Trades/day | Stops |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for path, segs in (c.get("backtest") or dict()).items():
        for seg, m in segs.items():
            if not isinstance(m, dict) or "trades" not in m:
                continue
            b = m.get("boot") or dict()
            L.append("| " + " | ".join([path, seg, str(m["trades"]), _f(m.get("gross_bp")), _f(m.get("net_bp")),
                                         _f(b.get("net_bp_lo")), _f(m.get("hit_rate"), ".2f"),
                                         _f(m.get("sharpe_daily_ann")), _f(m.get("max_drawdown_bp"), ".0f"),
                                         _f(m.get("trades_per_day"), ".1f"), _f(m.get("stops_share"), ".2f")]) + " |")
    L += ["", "## All 20 hypotheses (discovery best cell; validation at that cell)", "",
          "| Key | Name | Family | Tier | Status | Valid days d/v/t | h | Disc pIC (t, HAC t) | q | Val pIC (t, p) | Pass d / v |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for h in c["hypotheses"]:
        cov = h.get("coverage") or dict()
        if "discovery" in cov:
            vd = "/".join(str(cov.get(k, "-")) for k in ("discovery", "validation", "test"))
        else:
            vd = str(cov.get("valid_days", 0)) + " (late tier; eligible " + str(cov.get("eligible_from")) + ")"
        b, w = h.get("best") or dict(), h.get("validation") or dict()
        L.append("| " + " | ".join([h["key"], h["name"], h["family"], h["tier"], h["status"], vd, str(b.get("h", "-")),
                                     _f(b.get("pic"), "+.4f") + " (" + _f(b.get("t")) + ", " + _f(b.get("hac_t")) + ")",
                                     _f(h.get("q"), ".3f"),
                                     _f(w.get("pic"), "+.4f") + " (" + _f(w.get("t")) + ", " + _f(w.get("p"), ".3f") + ")",
                                     ("y" if h.get("pass_discovery") else "n") + " / "
                                     + ("y" if h.get("pass_validation") else "n")]) + " |")
    L += ["", "## Deployability", ""]
    L += ["* needs bot work: " + g for g in c["deployability"]["bot_gaps"]]
    L += ["* live today: " + g for g in c["deployability"]["live_ok"]]
    L += ["", "## Costs", "", BT * 3 + "json", json.dumps(c["data"]["costs"], indent=1), BT * 3, ""]
    return "\n".join(L)


def _q(s):
    return DQ + str(s).replace(DQ, "'") + DQ


def family_stub(c):
    """TOML text for a future deploy/catalog/families file (no [deploy] until the bot implements every role)."""
    seg = c["data"]["segments"]
    L = ["# Generated from research/strategy_catalog/" + c["name"] + "/card.json. Not a deploy file.",
         "[family]", "code = " + _q("") + "   # the owner names the family (docs/STRATEGY_FAMILIES.md)",
         "title = " + _q(c["name"]), "placeholder = true", "",
         "[research]", "run_id = " + _q(c["run_id"]),
         "card = " + _q("research/strategy_catalog/" + c["name"] + "/card.json"),
         "prereg_sha256 = " + _q(c["prereg"]["sha256"]), "timeframe = " + _q(R.TIMEFRAME),
         "discovery = " + _q(" .. ".join(str(x) for x in seg["discovery"])),
         "validation = " + _q(" .. ".join(str(x) for x in seg["validation"])),
         "test = " + _q(" .. ".join(str(x) for x in seg["test"])),
         "verdict = " + _q(c["verdict"]["grade"]), ""]
    for p in c["top3"]:
        L += ["[[pick]]", "key = " + _q(p["name"]), "rank = " + str(p["rank"]), "role = " + _q(p["role"]),
              "horizon_bars = " + str(p["horizon"]), "ic_discovery = " + (_f(p["disc_pic"], ".4f") if p["disc_pic"] is not None else "nan"),
              "ic_validation = " + (_f(p["val_pic"], ".4f") if p["val_pic"] is not None else "nan"), ""]
    if c["deployability"]["bot_gaps"]:
        L.append("# [deploy] omitted: the bot does not implement: " + "; ".join(c["deployability"]["bot_gaps"]))
    return "\n".join(L) + "\n"


def write_card(card, root=None):
    root = root or P.catalog_dir()
    d = root / card["name"]
    d.mkdir(parents=True, exist_ok=True)
    clean = _clean(card)
    (d / "card.json").write_text(json.dumps(clean, indent=1) + "\n")
    (d / "card.md").write_text(card_md(clean) + "\n")
    (d / "family_stub.toml").write_text(family_stub(clean))
    write_index(root)
    return d


def write_index(root=None):
    root = root or P.catalog_dir()
    root.mkdir(parents=True, exist_ok=True)
    rows = []
    for f in sorted(root.glob("*/card.json")):
        c = json.loads(f.read_text())
        prim = c["strategy"]["primary_path"]
        t = ((c.get("backtest") or dict()).get(prim) or dict()).get("test") or dict()
        rows.append(dict(name=c["name"], symbol=c["symbol"], run_id=c["run_id"], created_utc=c["created_utc"],
                         grade=c["verdict"]["grade"], primary_path=prim, test_trades=t.get("trades"),
                         test_net_bp=t.get("net_bp"), top3=[p["key"] + ":" + p["role"] for p in c["top3"]],
                         bot_gaps=len(c["deployability"]["bot_gaps"])))
    (root / "index.json").write_text(json.dumps(rows, indent=1) + "\n")
    L = ["# Strategy catalog", "",
         "One folder per strategy produced by research/strategy_factory (1-minute bars, one symbol each). Each holds",
         "card.json (all results), card.md (summary) and family_stub.toml (input for a future deploy family file).",
         "This is the list the autotrade deployment side reads; a strategy is deployable only when its verdict says so",
         "and its bot_gaps list is empty. Generated by the factory; do not edit by hand.", "",
         "| Strategy | Symbol | Verdict | Primary path | Test trades | Test net bp/trade | Top 3 (key:role) | Bot gaps | Run |",
         "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| " + " | ".join(["[" + r["name"] + "](" + r["name"] + "/card.md)", r["symbol"], r["grade"],
                                     r["primary_path"], "-" if r["test_trades"] is None else str(r["test_trades"]),
                                     _f(r["test_net_bp"]), ", ".join(r["top3"]) or "-", str(r["bot_gaps"]),
                                     r["run_id"]]) + " |")
    if not rows:
        L.append("| (none yet) | | | | | | | | |")
    (root / "INDEX.md").write_text("\n".join(L) + "\n")
    return rows
