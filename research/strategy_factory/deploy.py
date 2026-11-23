"""Deployability and the deploy artifact of a strategy.

gaps(sp, symbol): which parts of a strategy the live bot (ctrader_autotrade) cannot run as the research defined
them. The bot takes every role, the z-window, the hold and the Parkinson stop as [strategy] keys
(ctrader_autotrade/autotrade/roles.py, docs/STRATEGY_ARTIFACTS.md "Bot keys") and computes C01-C04 and C13 from its
own 1-minute bars. What remains is a gap: a signal the bot cannot compute (a role it cannot drive, a journal entry it
journals as null) or a different input. Gaps are information for the owner, not a gate.

artifact(card): the text of strategy.toml, the monolith the admin deploy page deploys (parameters baked in; the
instance name, the account and the symbols are chosen at deploy). Written next to card.json by catalog.write_card.
"""
from . import registry as R

# Deploy status is separate from the research verdict: every strategy the factory emits is DEPLOYABLE for a forward
# test or discretionary use (the owner decides); the verdict (card.json "verdict", unchanged) is the research outcome.
DEPLOY_STATUS = "DEPLOYABLE"
DEPLOY_PURPOSE = "forward test / discretionary"


def verdict_label(grade):
    """The card's grade as a research-verdict wording ("NOT DEPLOYABLE" would read as a deploy status)."""
    g = str(grade or "")
    return "no edge after costs" if g.upper().startswith("NOT") else g.lower() or "-"

# Hypotheses the bot computes live on its 1-minute bars (roles.SIGNALS kind "bars"): code -> bars of lookback.
BOT_BARS = dict(C01=2, C02=16, C03=61, C04=60, C13=241)
# The rest cannot be computed live; they can be journalled as null only (roles.SIGNALS kind "unavailable").
_TRADES = "needs Binance trade data (taker-buy volume, bn_agg_trade); the bot reads top of book only"
_DEPTH = "needs the +-1 % bookDepth notional; the bot reads top of book only"
_FEEDS = "needs a second feed joined per bar; the bot reads one signal feed per traded symbol"
BOT_UNAVAILABLE = dict(
    C05="needs traded volume per 1m bar; the bot's bars carry quote-update counts of 10 s mids",
    C06=_TRADES, C07=_TRADES, C08=_TRADES,
    C09="needs the Binance premium index (bn_mark_price); not read by the bot",
    C10="needs the Binance index price (bn_mark_price); not read by the bot",
    C11=_DEPTH, C15=_DEPTH,
    C12="needs the trade count per bar; the bot counts quote updates (size events_z is that proxy)",
    C14="needs open interest; not collected live",
    L01="needs bn_book_l5 quantities; the bot reads bn_book_ticker prices",
    L02="needs bid/ask quantities; the bot's 10 s buckets keep prices only",
    L03="not implemented in the bot",
    X01=_FEEDS, X02=_FEEDS, E01=_FEEDS, E02=_FEEDS)
BOT_INPUT_NOTE = ("input: the bot's 1-minute bars are built from 10 s mid buckets, the research used trade klines "
                  "(docs/STRATEGY_ARTIFACTS.md, Input differences: range_reversal_60m differs most)")

# Settings the research does not decide: the bot's own values for the 1m bars (config.1m.toml / ax1m).
BOT_STRATEGY = dict(limit_ttl_s=45, exit_mode="taker", grace_s=2)
BOT_RISK = dict(base_size_x_min=2, max_orders_min=10, daily_loss_pct=0, daily_loss_bps=0, max_consec_losses=15,
                pause_after_losses_min=60, no_entry_before_close_min=10, flat_before_close_min=2,
                spread_guard_x_median=2.0, stale_s=30, reject_breaker=[3, 10], flatten_after_disconnect_s=120,
                close_on_shutdown=True, daily_reset="00:00", daily_reset_tz="UTC")
BOT_KILL = dict(enabled=True, max_loss=500, profit_target=1000, profit_action="kill", daily_max_loss=0,
                check_interval_s=5)
BOT_DATA = dict(grace_s=2, retry_s=1, retries=4, deadline_s=6, timeout_s=5, freshness_s=5, gap_max_s=30)
MAX_TRADES_DAY_PER_SYMBOL = 1000     # the 1m instances' scale (config.1m.toml: 1000 for two symbols -> 500 each;
                                     # a hold of 15 bars trades far less, the cap is a safety net)
VAP_MINUTES = 60                     # the bot's VAP window is fetched on top of the feature history at warm-up


def gaps(sp, symbol):
    """(bot_gaps, live_ok) lists of strings for a strategy spec."""
    by = R.by_key(symbol)
    need, ok = [], []
    roles = sp.get("roles") or dict()
    if not roles.get("direction"):
        return ["no direction role: nothing to deploy"], ok
    for role, r in roles.items():
        h = by.get(r["key"])
        if h is None:
            continue
        if r["key"] in BOT_BARS:
            ok.append(role + " " + r["key"] + " " + h.name + ": computed live from the bot's 1-minute bars")
        elif role == "size" and r["key"] == "C12":
            ok.append("size C12: the bot sizes with events_z (quote updates)")
            need.append("size C12 " + h.name + ": " + BOT_UNAVAILABLE["C12"] + "; deploys as size events_z")
        else:
            need.append(role + " " + r["key"] + " " + h.name + ": cannot drive a role in the bot ("
                        + BOT_UNAVAILABLE.get(r["key"], "not implemented in the bot")
                        + "); the deploy preview is refused until the role is overridden")
    for code in sp.get("journal") or []:
        h = by.get(code)
        if h is None:
            continue
        if code in BOT_BARS:
            ok.append("journal " + code + " " + h.name + ": computed live")
        else:
            need.append("journal " + code + " " + h.name + ": journal only, logged as null in the bot's journal ("
                        + BOT_UNAVAILABLE.get(code, "not implemented in the bot") + ")")
    ok.append("hold " + str(sp.get("hold_bars")) + " bars, z-window " + str(sp.get("zwindow"))
              + " bars, Parkinson stop: bot keys hold_bars, zwindow_bars, stop_sigma")
    ok.append("signal feed: Binance " + symbol + " as a [signal] source (deploy form: Binance source)")
    if any(r["key"] in BOT_BARS for r in roles.values()):
        ok.append(BOT_INPUT_NOTE)
    return need, ok


def _q(s):
    return '"' + str(s).replace('"', "'").replace("\\", "/").replace("\n", " ") + '"'


def _v(x):
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, list):
        return "[" + ", ".join(_v(i) for i in x) + "]"
    if isinstance(x, str):
        return _q(x)
    return repr(x)


def _warmup_hours(names_lookback, zwindow):
    """Hours of warm-up: history bars (max lookback + z-window of any key, 13 for the Parkinson stop, the default
    120 at 1m) plus the VAP window, rounded up; 3 for the catalog strategies."""
    hist = max([lb + zwindow for lb in names_lookback] + [13, 120])
    return -(-(hist + VAP_MINUTES) // 60)


def strategy_block(card):
    """The bot [strategy] values of a card: {key: value} in file order, plus (key -> comment)."""
    s, sym = card["strategy"], card["symbol"]
    by = R.by_key(sym)
    roles = s["roles"]
    d = roles["direction"]
    conf = roles.get("confirm")
    st = dict(direction=d["name"])
    note = dict(direction=d["key"] + ", horizon " + str(d["horizon"]))
    if conf:
        st["confirm"] = conf["name"]
        note["confirm"] = conf["key"] + ", confirm_rule " + _q(s["confirm_rule"])
    st["confirm_mode"] = "sign" if conf and s["confirm_rule"] == "sign" else "off"
    st["journal"] = [by[c].name for c in s.get("journal") or []]
    size = roles.get("size")
    if size is None:
        st["size"] = "off"
        note["size"] = "the card has no size role"
    elif size["key"] in BOT_BARS:
        st["size"] = size["name"]
        note["size"] = size["key"] + ": half size when its z > vol_shrink_z"
    else:
        st["size"] = "events_z"
        note["size"] = size["key"] + " is not computable live: the bot's events_z (quote updates) is the proxy"
    flt = roles.get("filter")
    if flt:
        st["filter"] = flt["name"]
        st["filter_z"] = float(s["filter_z"])
        note["filter"] = flt["key"] + ": no entry when its z > filter_z"
    st["zwindow_bars"] = s["zwindow"]
    note["zwindow_bars"] = "zmin_periods " + str(s["zmin_periods"]) + " (= zwindow // 4 in the bot)"
    st["hold_bars"] = s["hold_bars"]
    st["stop_sigma"] = "parkinson"
    note["stop_sigma"] = "research sigma_bar: median Parkinson vol of " + str(s["vol_bars"]) + " bars"
    st["entry_z"] = float(s["entry_z"])
    st["vol_shrink_z"] = float(s["size_z"])
    st["exec"] = s["exec"]
    st["limit_ttl_s"] = BOT_STRATEGY["limit_ttl_s"]
    st["rollover_same_side"] = bool(s["rollover_same_side"])
    st["exit_mode"] = BOT_STRATEGY["exit_mode"]
    st["stop_k"] = float(s["stop_k"])
    st["grace_s"] = BOT_STRATEGY["grace_s"]
    lbs = [BOT_BARS[r["key"]] for r in roles.values() if r["key"] in BOT_BARS]
    lbs += [BOT_BARS[c] for c in s.get("journal") or [] if c in BOT_BARS]
    st["warmup_hours"] = _warmup_hours(lbs, s["zwindow"])
    note["warmup_hours"] = "feature history + z-window + the 60 min VAP window"
    return st, note


def feed_hint(card):
    """(signal feed, suggested traded symbol) of a card: binance:<SYMBOL>, <SYMBOL>-><CFD symbol>."""
    sym = card["symbol"]
    cfd = ((card.get("data") or {}).get("costs") or {}).get("cfd", {}).get("symbol")
    if not cfd:
        cfd = sym[:-1] if sym.endswith("USDT") else sym
    return "binance:" + sym, sym + "->" + cfd


def artifact(card):
    """strategy.toml text of a card (None for a card without a direction role: nothing to deploy)."""
    s = card["strategy"]
    if not (s.get("roles") or dict()).get("direction") or not s.get("tradeable"):
        return None
    st, note = strategy_block(card)
    feed, hint = feed_hint(card)
    v, seg = card["verdict"], card["data"]["segments"]
    d = s["roles"]["direction"]
    conf = s["roles"].get("confirm")
    title = card["name"]
    desc = ("Research strategy " + card["name"] + ": direction " + d["name"]
            + (", confirm " + conf["name"] + " (" + s["confirm_rule"] + ")" if conf else "")
            + ", hold " + str(s["hold_bars"]) + " bars, entry_z " + str(s["entry_z"]) + ", z over " + str(s["zwindow"])
            + " 1-minute bars, taker, stop " + str(s["stop_k"]) + " x Parkinson sigma. Signal feed " + feed + ".")
    L = ["# Strategy artifact generated from research/strategy_catalog/" + card["name"] + "/card.json (run "
         + card["run_id"] + ").",
         "# Parameters are baked in; the admin deploy page adds the instance name, the account and the symbols and may",
         "# override any [strategy] / [risk] / [kill] value. Format: docs/STRATEGY_ARTIFACTS.md \"Artifact format\".",
         "", "[artifact]",
         "name = " + _q(card["name"]), "title = " + _q(title), "description = " + _q(desc),
         'origin = "research"', "strategy = " + _q(d["name"]), "symbol = " + _q(card["symbol"]),
         "run_id = " + _q(card["run_id"]), "created = " + _q(card["created_utc"]),
         "prereg_sha256 = " + _q(card["prereg"]["sha256"]),
         "card = " + _q("research/strategy_catalog/" + card["name"] + "/card.json"),
         "deploy_status = " + _q(DEPLOY_STATUS), "deploy_purpose = " + _q(DEPLOY_PURPOSE),
         "research_grade = " + _q(verdict_label(v["grade"])), "research_reason = " + _q("; ".join(v["reasons"])),
         "# data windows: discovery " + " .. ".join(str(x) for x in seg["discovery"]) + ", validation "
         + " .. ".join(str(x) for x in seg["validation"]) + ", test " + " .. ".join(str(x) for x in seg["test"]),
         "signal_feed = " + _q(feed), "suggested_symbol = " + _q(hint),
         "max_trades_day_per_symbol = " + str(MAX_TRADES_DAY_PER_SYMBOL)
         + "   # risk.max_trades_day = this x number of symbols; risk.max_positions = number of symbols",
         "bot_gaps = " + ("[]" if not card["deployability"]["bot_gaps"] else
                          "[\n" + "".join("  " + _q(g) + ",\n" for g in card["deployability"]["bot_gaps"]) + "]"),
         "", "[instance]", "timeframe = " + _q(s["timeframe"]), "", "[strategy]"]
    for k, x in st.items():
        L.append(k + " = " + _v(x) + ("   # " + note[k] if k in note else ""))
    for sec, vals in (("risk", BOT_RISK), ("kill", BOT_KILL), ("data", BOT_DATA)):
        L += ["", "[" + sec + "]" + ("     # timing only; source and signal feed come from the deploy form"
                                      if sec == "data" else "")]
        L += [k + " = " + _v(x) for k, x in vals.items()]
    return "\n".join(L) + "\n"
