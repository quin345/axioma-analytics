"""P7c equivalence gate: every repointed research loader, read from the current source and from
Fabric on fixed past windows, must give exactly equal DataFrames (after a stable sort on all
columns; the loaders' own outputs are compared too, no sorting needed when they sort themselves).

    nice -n 10 venv/bin/python research/common/equiv_check.py [--json out.json] [--quick]

Needs QuestDB (127.0.0.1:9000) for the bn_* / ct_tick comparisons, the local Kusto parquet cache
(LEADLAG_CACHE, default research/leadlag/cache; in a git worktree point it at the main checkout)
for the agg_dom comparison, and Fabric. One Fabric connection at a time. Exit 1 on any mismatch.
Windows must exist in both sources: Fabric's bn_* stop at 2026-11-21 12:59:59 until the shipper
(P4) runs, ct_tick ends 2026-11-20 21:56, archive.kusto_agg_dom_* ends 2026-11-19.
"""
import argparse
import json
import pathlib
import sys
import time

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import fabric as F   # noqa: E402

BN_WINDOWS = [("2026-11-20 15:00", "2026-11-20 16:00"),       # first full hours after the collector start
              ("2026-11-20 23:30", "2026-11-21 00:30"),       # across UTC midnight
              ("2026-11-21 08:00", "2026-11-21 09:00")]       # latest day, before the l5 switch
CT_DAYS = [("2026-11-18", "2026-11-19"), ("2026-11-19", "2026-11-20"), ("2026-11-20", "2026-11-21")]
KUSTO_DAYS = [("acgmarkets", "2026-11-10"), ("acgmarkets", "2026-11-15"), ("acgmarkets", "2026-11-19"),
              ("icmarketssc", "2026-11-19")]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def _cmp(name, x, y, keys=None):
    ok, detail = F.sorted_equal(x, y, keys)
    log(("PASS " if ok else "FAIL ") + name + f": {detail}")
    return {"check": name, "ok": bool(ok), "detail": detail, "rows": int(len(x))}


def check_bn(a, b):
    from leadlag import questdb as Q
    out = []
    w = f"{a} .. {b}"
    for t in ("bn_book_ticker", "bn_agg_trade", "bn_book_l2", "bn_mark_price", "bn_collector_event"):
        out.append(_cmp(f"raw {t} {w}", Q.load(t, a, b, source="questdb"), Q.load(t, a, b, source="fabric")))
    out.append(_cmp(f"load_aggtrades {w}", Q.load_aggtrades(a, b, source="questdb"),
                    Q.load_aggtrades(a, b, source="fabric")))
    out.append(_cmp(f"load_book_ticker_compact {w}", Q.load_book_ticker_compact(a, b, source="questdb"),
                    Q.load_book_ticker_compact(a, b, source="fabric")))
    out.append(_cmp(f"load_l2_features {w}", Q.load_l2_features(a, b, source="questdb"),
                    Q.load_l2_features(a, b, source="fabric")))
    out.append(_cmp(f"load_l2_features auto {w}", Q.load_l2_features(a, b, source="questdb"),
                    Q.load_l2_features(a, b, source="auto")))
    return out


def check_live(a, b):
    """binance_wide.live.load on the 1-minute grid of the window."""
    from binance_wide import live
    m = pd.Series(range(int(pd.Timestamp(a).value // 60_000_000_000),
                        int(pd.Timestamp(b).value // 60_000_000_000) - 2)).to_numpy("int64")
    return [_cmp(f"binance_wide.live.load {a} .. {b}", live.load(m, "confirm", source="questdb"),
                 live.load(m, "confirm", source="fabric"))]


def check_ct(a, b):
    from binance_wide import ctick
    out = []
    for broker in ("icmarketssc", "acgmarkets"):
        x = ctick.quotes(broker, a, b, source="questdb")
        y = ctick.quotes(broker, a, b, source="fabric")
        out.append(_cmp(f"ctick.quotes {broker} {a}", x, y))
        for side in ("bid", "ask"):
            out.append(_cmp(f"ctick.load_side {broker} {side} {a}", ctick.load_side(broker, side, a, b, source="questdb"),
                            ctick.load_side(broker, side, a, b, source="fabric")))
    return out


def check_kusto(broker, day):
    from leadlag import kusto
    x = kusto.load_cfd_day(broker, day, source="questdb")        # local parquet cache (what the runs used)
    y = kusto.load_cfd_day(broker, day, source="fabric")
    if not len(y) or not len(x):
        d = f"{len(x)} rows in the cache, {len(y)} in Fabric archive.kusto_agg_dom_*: nothing to compare"
        log(f"SKIP kusto {broker} {day}: {d}")
        return [{"check": f"kusto.load_cfd_day {broker} {day}", "ok": None, "detail": d, "rows": int(len(x))}]
    return [_cmp(f"kusto.load_cfd_day {broker} {day}", x, y)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json")
    ap.add_argument("--quick", action="store_true", help="first window / day only")
    args = ap.parse_args(argv)
    res = []
    for a, b in BN_WINDOWS[:1] if args.quick else BN_WINDOWS:
        res += check_bn(a, b)
    res += check_live(*BN_WINDOWS[0])
    for a, b in CT_DAYS[:1] if args.quick else CT_DAYS:
        res += check_ct(a, b)
    for broker, day in KUSTO_DAYS[:1] if args.quick else KUSTO_DAYS:
        res += check_kusto(broker, day)
    F.close()
    bad = [r for r in res if r["ok"] is False]
    log(f"{sum(r['ok'] is True for r in res)} passed, {len(bad)} failed, "
        f"{sum(r['ok'] is None for r in res)} not comparable; loader stats {F.stats}")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps({"results": res, "stats": F.stats}, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
