"""Real-data parity of the strategy-role signals: the bot's own 1-minute Binance bars vs the archive klines.

The 1-minute strategy factory (research/strategy_factory) computed its features from Binance USD-M archive 1m klines
(data.binance.vision: last-trade close, trade high / low). The bot builds its 1m bars from QuestDB bn_book_ticker:
10 s buckets of the last top-of-book mid, bar close = last bucket mid, high / low = max / min of the bar's 6 bucket
mids (autotrade/bars.py, export_flat.slot_metrics). This script rebuilds the bot's bars for a window with the bot's
own code (qdb_binance_source.fetch_blocking -> bars.replay_bars, read-only, one QuestDB query per hour with a pause),
joins the archive klines of the same minutes, optionally writes them as a test fixture, and prints the comparison
(compare()): close difference in bp, correlation of the role features and their z, and the per-bar entry signals of
the catalog strategies from either input.

    python ops/role_parity.py --symbol XAUUSDT --from 2026-11-21T14:00 --to 2026-11-22T00:00 \
        --klines <archive parquet> [--fixture tests/fixtures/role_parity_XAUUSDT.csv.gz]

Reads QuestDB (http://127.0.0.1:9000, read-only SELECTs) and parquet files; writes only the fixture when asked.
The window lies in the factory's sealed forward period: only feature inputs are compared, never forward returns.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from autotrade import _research                                   # noqa: E402
from autotrade.bars import replay_bars                            # noqa: E402
from autotrade.qdb_binance_source import QdbRequest, QuestDBReader, parse_buckets   # noqa: E402
from autotrade.timeframe import TF_1M                             # noqa: E402

MIN_MS = 60_000
# catalog strategies (research/archive/strategy_catalog/<name>/card.json "strategy"): direction, confirm, entry_z
STRATEGIES = dict(
    XAUUSDT=("XAUUSDT-rng60-rev1", "f_range_rev_60", "f_rev_1", 1.0),
    BTCUSDT=("BTCUSDT-rev1-rng60", "f_rev_1", "f_range_rev_60", 2.5),
    ETHUSDT=("ETHUSDT-rev1-rng60", "f_rev_1", "f_range_rev_60", 2.5),
)
COLS = ("m", "bot_has", "bot_close", "bot_high", "bot_low", "kl_close", "kl_high", "kl_low")


def bot_bars(symbol: str, from_ms: int, to_ms: int, url: str, pause_s: float = 0.5) -> pd.DataFrame:
    """The bot's 1m bars with slot_end in (from_ms, to_ms], built by its own code from QuestDB (read-only)."""
    reader = QuestDBReader(url, 60)
    req = QdbRequest(symbol, (1,), from_ms - TF_1M.vap_ms, to_ms)
    buckets = []
    for a, b in req.chunks():                  # one hour per query, as the bot's warm-up
        buckets += parse_buckets(QdbRequest(symbol, (1,), a, b), reader.run(req.bucket_query(a, b), 60))
        time.sleep(pause_s)
    bars = replay_bars(1, buckets, from_ms + MIN_MS, to_ms, req.from_ms, tf=TF_1M)
    rows = []
    for b in bars:
        end = int(b.slot_end.timestamp() * 1000)
        rows.append((end // MIN_MS - 1, int(b.has_data), b.mid_close, b.mid_high, b.mid_low))
    return pd.DataFrame(rows, columns=["m", "bot_has", "bot_close", "bot_high", "bot_low"])


def klines(paths) -> pd.DataFrame:
    d = pd.concat([pd.read_parquet(p) for p in paths], ignore_index=True).drop_duplicates("open_us")
    d["m"] = d["open_us"] // 60_000_000
    return d.rename(columns=dict(close="kl_close", high="kl_high", low="kl_low"))[["m", "kl_close", "kl_high", "kl_low"]]


def joined(bot: pd.DataFrame, kl: pd.DataFrame) -> pd.DataFrame:
    return bot.merge(kl, on="m", how="left")[list(COLS)]


def _build(df: pd.DataFrame, prefix: str, has=None) -> pd.DataFrame:
    feats, _ = _research.factory()
    m = df["m"].to_numpy("int64")
    ok = np.ones(len(df), bool) if has is None else has
    kl = pd.DataFrame(dict(close=np.where(ok, df[prefix + "close"], np.nan),
                           high=np.where(ok, df[prefix + "high"], np.nan),
                           low=np.where(ok, df[prefix + "low"], np.nan), volume=np.nan, tbv=np.nan, count=np.nan),
                      index=m)
    return feats.build(dict(m=m, kl=kl), prefix, horizons=(), with_poc=False)


def _sides(zd, zc, entry_z):
    """Per-bar entry side of the factory rule: abs(z_dir) > entry_z and sign(z_confirm) == side (0 = none)."""
    side = np.where(np.abs(zd) > entry_z, np.sign(zd), 0.0)
    ok = np.isfinite(zd) & np.isfinite(zc) & (np.sign(zc) == side)
    return np.where(ok, side, 0.0)


def _q(x, q):
    return float(np.quantile(x, q)) if len(x) else float("nan")


def compare(df: pd.DataFrame, symbol: str, zw: int = 60) -> dict:
    """Bot bars vs klines on the same minutes: inputs, role features, z and the strategy's per-bar entry signals."""
    feats, _ = _research.factory()
    has = df["bot_has"].to_numpy(bool)
    klok = np.isfinite(df["kl_close"].to_numpy(float))
    fb, fk = _build(df, "bot_", has), _build(df, "kl_", klok)
    both = has & klok
    cb = (1e4 * (np.log(df["bot_close"]) - np.log(df["kl_close"]))).to_numpy(float)[both]
    rb = (df["bot_high"] - df["bot_low"]).to_numpy(float)
    rk = (df["kl_high"] - df["kl_low"]).to_numpy(float)
    rr = (rb / np.where(rk > 0, rk, np.nan))[both]
    rr = rr[np.isfinite(rr)]
    out = dict(symbol=symbol, bars=int(len(df)), bars_both=int(both.sum()),
               close_diff_bp=dict(median=_q(cb, 0.5), mean_abs=float(np.mean(np.abs(cb))), p95_abs=_q(np.abs(cb), 0.95),
                                  max_abs=float(np.max(np.abs(cb)))),
               bar_range_ratio_median=_q(rr, 0.5))
    z = dict()
    for col in ("f_rev_1", "f_range_rev_60"):
        a, b = fb[col].astype(float), fk[col].astype(float)
        za, zb = feats.rz(a, zw, zw // 4), feats.rz(b, zw, zw // 4)
        z[col] = (za.to_numpy(), zb.to_numpy())
        ok = np.isfinite(a.to_numpy()) & np.isfinite(b.to_numpy())
        okz = np.isfinite(za.to_numpy()) & np.isfinite(zb.to_numpy())
        out[col] = dict(n=int(okz.sum()), corr_value=float(np.corrcoef(a[ok], b[ok])[0, 1]),
                        corr_z=float(np.corrcoef(za[okz], zb[okz])[0, 1]),
                        z_mean_abs_diff=float(np.mean(np.abs(za[okz] - zb[okz]))))
    name, d, c, ez = STRATEGIES[symbol]
    sb = _sides(z[d][0], z[c][0], ez)
    sk = _sides(z[d][1], z[c][1], ez)
    valid = np.isfinite(z[d][0]) & np.isfinite(z[d][1]) & np.isfinite(z[c][0]) & np.isfinite(z[c][1])
    sb, sk = sb[valid], sk[valid]
    union = int(((sb != 0) | (sk != 0)).sum())
    same = int(((sb != 0) & (sb == sk)).sum())
    out["signals"] = dict(strategy=name, entry_z=ez, bars=int(valid.sum()), bot=int((sb != 0).sum()),
                          klines=int((sk != 0).sum()), same=same, opposite=int(((sb != 0) & (sb == -sk)).sum()),
                          only_bot=int(((sb != 0) & (sk == 0)).sum()), only_klines=int(((sk != 0) & (sb == 0)).sum()),
                          agreement=same / union if union else float("nan"))
    return out


def _ms(text: str) -> int:
    return int(pd.Timestamp(text, tz="UTC").value // 1_000_000)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--symbol", required=True, choices=sorted(STRATEGIES))
    p.add_argument("--from", dest="start", required=True, help="UTC, e.g. 2026-11-21T14:00")
    p.add_argument("--to", dest="end", required=True)
    p.add_argument("--klines", nargs="+", required=True, help="archive 1m kline parquet file(s) covering the window")
    p.add_argument("--qdb-url", default="http://127.0.0.1:9000")
    p.add_argument("--fixture", help="write the joined minutes here (.csv.gz)")
    a = p.parse_args(argv)
    df = joined(bot_bars(a.symbol, _ms(a.start), _ms(a.end), a.qdb_url), klines(a.klines))
    if a.fixture:
        df.to_csv(a.fixture, index=False, float_format="%.10g", compression="gzip")
    print(json.dumps(compare(df, a.symbol), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
