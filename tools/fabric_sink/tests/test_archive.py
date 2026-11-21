"""Archive cache -> slices -> rows: de-duplication across caches, monthly + daily files, units."""
import datetime as dt

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tools.fabric_sink import archive as A

US = 1_000_000
D = lambda s: int((dt.datetime.fromisoformat(s) - dt.datetime(1970, 1, 1)).total_seconds()) * US   # noqa: E731


def write(path, table):
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)


def agg(ids, t0):
    return pa.table({"t_us": [t0 + i * US for i in ids], "price": [float(i) for i in ids],
                     "qty": [1.0] * len(ids), "n_fills": pa.array([1] * len(ids), pa.int32()),
                     "side": pa.array([1] * len(ids), pa.int8()), "agg_id": ids})


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "RESEARCH", tmp_path)
    A._read.cache_clear()
    return tmp_path


def src(name):
    return A.ArchiveSource(A.all_specs()[name])


def test_dedupe_across_caches_first_file_wins(root):
    t0 = D("2026-11-10T00:00:00")
    write(root / "binance_wide/cache/parsed/aggTrades/XAUUSDT-2026-11-10.parquet", agg([1, 2, 3], t0))
    write(root / "leadlag/cache/binance/XAUUSDT-aggTrades-2026-11-10.parquet", agg([2, 3, 4], t0))   # overlaps
    s = src("binance_aggtrades")
    sl = s.plan()
    assert len(sl) == 1 and sl[0].filters == (("symbol", "XAUUSDT"),)
    tb = s.fetch(sl[0])
    assert tb.column("agg_id").to_pylist() == [1, 2, 3, 4]
    assert tb.column("symbol").to_pylist() == ["XAUUSDT"] * 4
    assert tb.schema.field("ts").type == pa.timestamp("us")


def test_repeats_inside_one_file_are_kept(root):
    t0 = D("2026-11-10T00:00:00")
    write(root / "binance_wide/cache/parsed/aggTrades/XAUUSDT-2026-11-10.parquet", agg([1, 1, 2], t0))
    s = src("binance_aggtrades")
    assert s.fetch(s.plan()[0]).num_rows == 3


def kl(opens):
    return pa.table({"open_us": opens, "close_us": [o + 59_999_000 for o in opens], "open": [1.0] * len(opens),
                     "high": [2.0] * len(opens), "low": [0.5] * len(opens), "close": [1.5] * len(opens),
                     "volume": [1.0] * len(opens), "taker_buy_volume": [0.5] * len(opens),
                     "count": [3] * len(opens)})


def test_monthly_and_daily_kline_files_and_kind(root):
    p = root / "binance_wide/cache/parsed"
    d1, d2, d3 = D("2026-05-01T00:00:00"), D("2026-05-02T00:00:00"), D("2026-06-01T00:00:00")
    write(p / "klines/BTCUSDT-2026-05.parquet", kl([d1, d1 + 60 * US, d2]))
    write(p / "klines/BTCUSDT-2026-05-02.parquet", kl([d2, d2 + 60 * US]))        # daily overlaps the monthly
    write(p / "markPriceKlines/BTCUSDT-2026-06-01.parquet", kl([d3]))
    s = src("binance_klines")
    sl = {(dict(x.filters)["kind"], x.lo): x for x in s.plan()}
    assert set(sl) == {("klines", dt.datetime(2026, 5, 1)), ("mark", dt.datetime(2026, 6, 1))}
    tb = s.fetch(sl[("klines", dt.datetime(2026, 5, 1))])
    assert tb.num_rows == 4                              # d1, d1+60s, d2, d2+60s ; duplicate d2 dropped
    assert set(tb.column("kind").to_pylist()) == {"klines"}
    assert tb.column("open_time").to_pylist()[0] == dt.datetime(2026, 5, 1)
    assert tb.column("close_time").to_pylist()[0] == dt.datetime(2026, 5, 1, 0, 0, 59, 999000)
    st = s.expected(None)
    assert st[("BTCUSDT", "klines", dt.date(2026, 5, 2))].n == 2


def test_file_spanning_two_days_is_split_by_timestamp(root):
    t0 = D("2026-11-10T23:59:58")
    write(root / "binance_wide/cache/parsed/aggTrades/XAUUSDT-2026-11-10.parquet", agg([1, 2, 3, 4], t0))
    s = src("binance_aggtrades")
    sl = s.plan()
    assert [x.lo for x in sl] == [dt.datetime(2026, 11, 10), dt.datetime(2026, 11, 11)]
    assert [s.fetch(x).num_rows for x in sl] == [1, 3]


def test_minute_flow_minutes_to_timestamp(root):
    m0 = D("2026-11-10T00:00:00") // (60 * US)
    t = pa.table({"m": [m0, m0 + 1], "n_buy": [1, 2], "n_sell": [1, 2], "ev_buy_n": [0, 0], "ev_sell_n": [0, 0],
                  "ev_buy_size": [0.0, 0.0], "ev_sell_size": [0.0, 0.0], "big_signed": [0.0, 0.0],
                  "sweep_signed": [0.0, 0.0], "qty": [1.0, 2.0]})
    write(root / "binance_wide/cache/parsed/minute_flow/XAUUSDT-2026-11-10.parquet", t)
    s = src("binance_minute_flow")
    tb = s.fetch(s.plan()[0])
    assert tb.column("ts").to_pylist() == [dt.datetime(2026, 11, 10, 0, 0), dt.datetime(2026, 11, 10, 0, 1)]


def test_kusto_tables_named_per_broker_and_symbol_skip_empty_files(root):
    k = root / "leadlag/cache/kusto"
    t0 = D("2026-11-04T00:00:00")
    write(k / "acgmarkets_136_2026-11-04.parquet", pa.table({"t_us": [t0, t0 + US], "it_us": [t0, t0], "seq": [1, 2],
                                                             "bid": [1.0, 2.0], "ask": [1.1, 2.1]}))
    (k / "acgmarkets_136_2026-11-05.parquet").write_bytes(b"")                 # empty file: skipped
    (k / "ignored.csv").write_text("x")
    specs = A.all_specs()
    assert "kusto_agg_dom_acgmarkets_136" in specs
    s = A.ArchiveSource(specs["kusto_agg_dom_acgmarkets_136"])
    assert [c.name for c in s.describe()] == ["ts", "ingest_ts", "seq", "bid", "ask"]
    assert s.fetch(s.plan()[0]).num_rows == 2


def test_day_stats_sums_and_bounds():
    tb = pa.table({"symbol": ["A", "A", "A"], "ts": pa.array([dt.datetime(2026, 1, 1, 1), dt.datetime(2026, 1, 1, 2),
                                                               dt.datetime(2026, 1, 2)], pa.timestamp("us")),
                   "price": [1.0, 2.0, 4.0]})
    st = A.day_stats(tb, "ts", "price", ("symbol",))
    assert st[("A", dt.date(2026, 1, 1))].n == 2 and st[("A", dt.date(2026, 1, 1))].total == 3.0
    assert st[("A", dt.date(2026, 1, 1))].tmax == dt.datetime(2026, 1, 1, 2)
