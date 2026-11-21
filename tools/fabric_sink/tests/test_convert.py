"""CSV export -> Arrow rows: microsecond timestamps, NULLs, booleans, naive UTC."""
import datetime as dt
import io

import pyarrow as pa

from tools.fabric_sink import questdb as qm
from tools.fabric_sink.model import analyze_text, parse_ts
from tools.fabric_sink.schema import Col, arrow_schema
from tools.fabric_sink.sources import naive_ts

CSV = ('"ts","sym","px","n","k","flag","note"\n'
       '"2026-11-10T00:00:00.123456Z","XAU",4138.95,5,7,true,"a, b"\n'
       '"2026-11-10T00:00:00.000001Z","XAU",,,,false,\n')
COLS = [Col("ts", "TIMESTAMP"), Col("sym", "SYMBOL", 3), Col("px", "DOUBLE"), Col("n", "LONG"),
        Col("k", "INT"), Col("flag", "BOOLEAN"), Col("note", "STRING", 4)]


class FakeResp:
    status_code = 200

    def __init__(self, data):
        self.raw = io.BytesIO(data.encode())

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def table():
    q = qm.QuestDB()
    q.s.get = lambda *a, **k: FakeResp(CSV)
    sch = arrow_schema(COLS)
    return naive_ts(pa.Table.from_batches(list(q.export_batches("select * from t", sch)), schema=sch))


def test_timestamps_microseconds_naive():
    tb = table()
    assert tb.schema.field("ts").type == pa.timestamp("us")
    v = tb.column("ts").to_pylist()
    assert v[0] == dt.datetime(2026, 11, 10, 0, 0, 0, 123456) and v[1].microsecond == 1
    assert v[0].tzinfo is None


def test_nulls_and_bools_and_ints():
    tb = table()
    assert tb.column("px").to_pylist() == [4138.95, None]
    assert tb.column("n").to_pylist() == [5, None] and tb.column("k").to_pylist() == [7, None]
    assert tb.column("flag").to_pylist() == [True, False]
    assert tb.column("note").to_pylist() == ["a, b", None]


def test_only_select_allowed():
    q = qm.QuestDB()
    for bad in ("drop table ct_tick", "alter table x set ttl 1d", "insert into x values (1)"):
        try:
            q.exec(bad)
        except qm.QuestDBError:
            continue
        raise AssertionError(bad)


def test_parse_ts_variants():
    assert parse_ts("2026-11-10T00:00:00.118000Z") == dt.datetime(2026, 11, 10, 0, 0, 0, 118000)
    assert parse_ts("2026-11-10") == dt.datetime(2026, 11, 10)
    assert parse_ts("2026-11-10T00:00:00.5Z").microsecond == 500000


def test_analyze_text_cp1252_vs_unicode():
    assert analyze_text(pa.array(["abc", "é", None])) == (3, False)         # é is in cp1252
    assert analyze_text(pa.array(["日本"])) == (2, True)
    assert analyze_text(pa.array([], pa.string())) == (0, False)
