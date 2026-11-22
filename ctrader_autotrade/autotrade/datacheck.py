"""`autotrade data-check`: read-only pre-deploy check of a pull data source (questdb_binance here; kql has
`kql-check`). Prints the slot-close fetch timing, bucket counts, watermark lag and gaps for the last N minutes,
how much history the warm-up can use and when the first bar can trade, optionally the bucketing against the
pure-Python reference (--verify) and the features against the cTrader/KQL feed of the same slots (--compare-kql).
No cTrader connection, nothing written."""
from __future__ import annotations

import math
import time
from typing import Optional

from . import qdb_binance_source as qb
from .bars import replay_bars
from .features import FeatureEngine
from .kql_source import window_gaps

NAN = float("nan")


def _hm(ms: Optional[int]) -> str:
    if ms is None:
        return "n/a"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ms / 1000))


def readiness(data_start_ms: Optional[int], now_ms: int, tf, warmup_hours: float) -> dict:
    """When bars from a source whose data begins at data_start_ms can trade.

    vap_full: first slot end whose VAP window lies entirely after the data start (before it the POC is NaN and
    the <tag>_gap gate blocks entries); z_ready: + (min_periods - 1) slots, the first finite z_poc (research
    _rolling_z min_periods); z_full: a whole z-window of valid bars."""
    if data_start_ms is None:
        return {"available_h": 0.0, "needed_h": warmup_hours, "vap_full": None, "z_ready": None, "z_full": None}
    slot = tf.slot_ms
    start = data_start_ms - data_start_ms % 10_000
    vap_full = -(-(start + tf.vap_ms) // slot) * slot
    return {"available_h": max(0.0, (now_ms - data_start_ms) / 3600_000), "needed_h": warmup_hours,
            "vap_full": vap_full, "z_ready": vap_full + (tf.min_periods - 1) * slot,
            "z_full": vap_full + (tf.zwindow - 1) * slot}


def verify(reader, symbol: str, sid: int, from_ms: int, to_ms: int) -> tuple[int, int, int]:
    """(buckets from QuestDB, buckets recomputed from raw rows, differing) for [from_ms, to_ms)."""
    req = qb.QdbRequest(symbol, (sid,), from_ms, to_ms)
    a = qb.fetch_blocking(reader, req).buckets[sid]
    raw = reader.run(req.raw_query())
    b = qb.reference_rows(req, [{"ts_ms": qb._ms(r["ts"]), "update_id": r["update_id"], "bid_px": r["bid_px"],
                                 "ask_px": r["ask_px"]} for r in raw])
    diff = sum(1 for x, y in zip(a, b) if x != y) + abs(len(a) - len(b))
    return len(a), len(b), diff


def features(sid: int, buckets, first_end: int, last_end: int, data_start_ms: int, tf):
    """Research features (pandas frame indexed by slot_end) of the bars the bot would build from `buckets`."""
    bars = replay_bars(sid, buckets, first_end, last_end, data_start_ms, tf=tf)
    f = FeatureEngine.research_features(FeatureEngine.frame([(b, True) for b in bars], tf), tf)
    return f.set_index("slot_end")


def compare(fa, fb, tf, entry_z: float) -> dict:
    """Pearson correlations of z_poc, poc_dist, realised_vol_pct, events_z on common slots with both finite, and
    how often the entry signal (|z_poc| > entry_z and its sign) agrees."""
    import pandas as pd
    cols = {"z_poc": "z_poc", tf.poc_col: tf.poc_col, "realised_vol_pct": "realised_vol_pct", "events_z": "events_z"}
    j = fa.merge(fb, how="inner", left_index=True, right_index=True, suffixes=("_a", "_b"))
    out: dict = {"slots": len(j)}
    for name, c in cols.items():
        x = pd.concat([j[f"{c}_a"], j[f"{c}_b"]], axis=1).dropna()
        out[name] = (float(x.iloc[:, 0].corr(x.iloc[:, 1])) if len(x) >= 3 else NAN, len(x))
    z = j[["z_poc_a", "z_poc_b"]].dropna()

    def sig(v):
        return 0 if abs(v) <= entry_z else (1 if v > 0 else -1)
    sa, sb = z["z_poc_a"].map(sig), z["z_poc_b"].map(sig)
    out["signal_slots"] = len(z)
    out["signal_agree"] = float((sa == sb).mean()) if len(z) else NAN
    either = (sa != 0) | (sb != 0)
    out["entries_a"], out["entries_b"] = int((sa != 0).sum()), int((sb != 0).sum())
    out["entry_agree"] = float((sa[either] == sb[either]).mean()) if either.any() else NAN
    out["opposite"] = int(((sa * sb) < 0).sum())
    m = j[["mid_close_a", "mid_close_b"]].dropna()
    out["basis_bp"] = float(((m["mid_close_b"] / m["mid_close_a"] - 1) * 1e4).median()) if len(m) else NAN
    v = j[["realised_vol_pct_a", "realised_vol_pct_b"]].dropna()
    v = v[v["realised_vol_pct_a"] > 0]
    out["vol_ratio"] = float((v["realised_vol_pct_b"] / v["realised_vol_pct_a"]).median()) if len(v) else NAN
    return out


def run(settings, minutes: float, verify_minutes: float = 0, compare_hours: float = 0,
        kql_symbol_id: Optional[int] = None, symbol_id: Optional[int] = None, out=print, reader=None,
        now_ms: Optional[int] = None) -> int:
    """Every symbol of the instance in turn (data.binance_symbols: one block of lines per cTrader symbol);
    the exit code is the worst of them. --compare-kql needs a one-symbol instance."""
    pairs = list(settings.binance_map().items())
    if len(pairs) > 1 and compare_hours:
        out("--compare-kql compares one cTrader symbol: not supported for an instance with several symbols")
        return 1
    ct_pairs = list(settings.signal_ctrader().items())
    if ct_pairs and compare_hours:
        out("--compare-kql is not supported for an instance with a [signal] table")
        return 1
    code = 0
    acct = settings.secrets.account_id if settings.secrets else "?"
    for ct_sym, e in ct_pairs:
        code = max(code, _run_ctrader(settings, ct_sym, e, acct, minutes, out, reader, now_ms))
    for i, (ct_sym, sym) in enumerate(pairs):
        if len(pairs) + len(ct_pairs) > 1:
            out(f"--- {ct_sym} <- Binance {sym} ---")
        sid = symbol_id if symbol_id is not None else (kql_symbol_id or 0)      # only labels the buckets
        code = max(code, _run_symbol(settings, ct_sym, sym, minutes, verify_minutes, compare_hours, kql_symbol_id,
                                     sid + i, out, reader, now_ms))
    return code


def _run_ctrader(st, ct_sym: str, e: dict, exec_acct, minutes: float, out, reader, now_ms: Optional[int]) -> int:
    """[signal] venue = "ctrader": the collected account's ct_depth rows in QuestDB (read-only), per symbol."""
    from . import qdb_source as qs
    reader = reader or qb.QuestDBReader(st.data_qdb_url, st.data_timeout_s)
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    out(f"--- {ct_sym}: trade {exec_acct} {ct_sym}, signal {e['account']} symbolId {e['symbol_id']} "
        f"(cTrader, data.source = {st.data_source}) ---")
    to_ms = now // 10_000 * 10_000
    req = qs.CtRequest(e["account"], (int(e["symbol_id"]),), to_ms - int(minutes * 60_000), to_ms)
    try:
        res = qs.fetch_blocking(reader, req)
    except Exception as exc:
        out(f"QuestDB ct_depth read failed: {type(exc).__name__}: {str(exc)[:300]}")
        return 1
    sid = int(e["symbol_id"])
    bks, wm = res.buckets[sid], res.watermark[sid]
    lag = "n/a" if wm is None else f"{(now - wm) / 1000:.1f}s"
    out(f"last {minutes:g} min: {len(bks)} of {(to_ms - req.from_ms) // 10_000} buckets from QuestDB ct_depth, "
        f"watermark lag {lag}")
    return 0 if bks and wm is not None and now - wm < st.data_freshness_s * 1000 else 1


def _run_symbol(settings, ct_sym: str, sym: str, minutes: float, verify_minutes: float, compare_hours: float,
                kql_symbol_id: Optional[int], symbol_id: int, out, reader, now_ms: Optional[int]) -> int:
    from . import timeframe
    tf = timeframe.of(settings)
    st = settings
    reader = reader or qb.QuestDBReader(st.data_qdb_url, st.data_timeout_s)
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    out(f"instance {st.instance_name}: {tf.key} bars from QuestDB {qb.TABLE} {sym} (-> cTrader {ct_sym}), "
        f"VAP window {tf.vap_minutes} min; gates: freshness {st.data_freshness_s:g}s, gap > {st.data_gap_max_s:g}s; "
        f"first query slot_end + {st.data_grace_s:g}s, retry every {st.data_retry_s:g}s x{st.data_retries}, "
        f"deadline slot_end + {st.data_deadline_s:g}s")
    t_slot = now // tf.slot_ms * tf.slot_ms
    inc = qb.QdbRequest(sym, (symbol_id,), t_slot - 2 * tf.slot_ms, t_slot)
    timings = []
    for _ in range(3):
        t0 = time.time()
        try:
            qb.fetch_blocking(reader, inc)
        except Exception as exc:
            out(f"QuestDB slot-close fetch failed: {type(exc).__name__}: {str(exc)[:300]}")
            return 1
        timings.append(time.time() - t0)
    out(f"slot-close fetch ({2 * tf.slot_minutes} min of buckets + watermark + data start): "
        + ", ".join(f"{x:.2f}s" for x in timings))
    to_ms = now // 10_000 * 10_000
    req = qb.QdbRequest(sym, (symbol_id,), to_ms - int(minutes * 60_000), to_ms)
    t0 = time.time()
    res = qb.fetch_blocking(reader, req)
    bks, wm = res.buckets[symbol_id], res.watermark[symbol_id]
    gaps = window_gaps([b.start_ms for b in bks], req.from_ms, to_ms, st.data_gap_max_s * 1000)
    at = now_ms if now_ms is not None else int(time.time() * 1000)     # lag at the time of the fetch
    lag = "n/a" if wm is None else f"{(at - wm) / 1000:.1f}s"
    ev = [b.events for b in bks]
    out(f"last {minutes:g} min (fetch {time.time() - t0:.2f}s): {len(bks)} of {(to_ms - req.from_ms) // 10_000} "
        f"buckets, {sum(ev)} events (per bucket min {min(ev, default=0)} / median "
        f"{sorted(ev)[len(ev) // 2] if ev else 0} / max {max(ev, default=0)}), watermark lag {lag}, gaps > "
        f"{st.data_gap_max_s:g}s: {len(gaps)}" + (f" (longest {max(g[1] - g[0] for g in gaps) / 1000:.0f}s)" if gaps else ""))
    code = 0 if bks and wm is not None and at - wm < st.data_freshness_s * 1000 else 1
    if bks:
        last = bks[-1]
        out(f"last bucket {_hm(last.start_ms)}: bid {last.best_bid / 1e5:.2f} ask {last.best_ask / 1e5:.2f} "
            f"events {last.events}")
    need = max(st.warmup_hours, tf.history_minutes(tf.history_bars) / 60)
    r = readiness(res.data_start_ms, now, tf, need)
    out(f"history: data since {_hm(res.data_start_ms)} = {r['available_h']:.2f} h in QuestDB; the warm-up reads "
        f"{need:g} h ({tf.history_bars} bars + {tf.vap_minutes} min VAP)")
    if r["vap_full"] is not None:
        state = "now" if r["z_ready"] <= now else "from"
        out(f"tradable {state} {_hm(r['z_ready'])} (first full {tf.vap_minutes}-min VAP window {_hm(r['vap_full'])}, "
            f"+{tf.min_periods - 1} slots to the first z_poc; full {tf.zwindow}-bar z-window {_hm(r['z_full'])})")
    if verify_minutes:
        a, b, diff = verify(reader, sym, symbol_id, to_ms - int(verify_minutes * 60_000), to_ms)
        out(f"verify last {verify_minutes:g} min: {a} buckets from QuestDB vs {b} recomputed from raw rows: {diff} differ")
        code = code or (1 if diff else 0)
    if compare_hours:
        code = max(code, _compare(st, tf, reader, sym, symbol_id, kql_symbol_id, now, compare_hours, out, ct_sym))
    return code


def _compare(st, tf, reader, sym, sid, kql_sid, now, hours, out, ct_sym) -> int:
    from . import kql_source as kq
    if kql_sid is None:
        out("--compare-kql needs --kql-symbol-id (the cTrader symbolId of the traded symbol)")
        return 1
    last_end = now // tf.slot_ms * tf.slot_ms
    first_end = last_end - int(hours * 3600_000)
    hist = first_end - tf.vap_ms - tf.zwindow * tf.slot_ms     # each compared bar: full VAP + full z-window
    try:
        cfg = kq.load_kql_config(st.data_env_path())
        rows = kq.KustoReader(cfg, 60).rows(kq.KqlRequest(cfg.table, str(st.secrets.account_id), (kql_sid,),
                                                          hist, last_end))
        ka = kq.parse_result(kq.KqlRequest(cfg.table, str(st.secrets.account_id), (kql_sid,), hist, last_end), rows)
    except Exception as exc:
        out(f"KQL not usable: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    qa = qb.fetch_blocking(reader, qb.QdbRequest(sym, (sid,), hist, last_end))
    qstart = max(hist, qa.data_start_ms or hist)
    fa = features(kql_sid, ka.buckets[kql_sid], hist + tf.slot_ms, last_end, hist, tf)
    fb = features(sid, qa.buckets[sid], hist + tf.slot_ms, last_end, qstart - qstart % 10_000, tf)
    import pandas as pd
    lo = pd.Timestamp(first_end, unit="ms", tz="UTC")
    c = compare(fa[fa.index >= lo], fb[fb.index >= lo], tf, st.entry_z)

    def f(v):
        return "n/a" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:+.3f}"
    out(f"compare last {hours:g} h ({c['slots']} common slots, cTrader {ct_sym} via KQL vs Binance {sym}):")
    for k in ("z_poc", tf.poc_col, "realised_vol_pct", "events_z"):
        out(f"  corr {k:<18} {f(c[k][0])}  (n={c[k][1]})")
    out(f"  entry signal (|z_poc| > {st.entry_z:g}, sign): agree on {f(c['signal_agree'])} of {c['signal_slots']} "
        f"slots; entries cTrader {c['entries_a']}, Binance {c['entries_b']}, agree on {f(c['entry_agree'])} of "
        f"slots where either enters, opposite sides {c['opposite']}")
    out(f"  median basis (Binance mid / cTrader mid - 1): {f(c['basis_bp'])} bp; median realised_vol ratio "
        f"Binance/cTrader {f(c['vol_ratio'])} (scales the stop distance)")
    return 0
