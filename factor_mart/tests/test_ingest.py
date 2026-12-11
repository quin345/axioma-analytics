"""python -m pytest -q factor_mart/tests  (no network, no dbt needed)"""
import csv
import datetime as dt
import json
import pathlib

import pytest

from factor_mart.ingest import fred, sample, sources, store, yahoo

SEED = pathlib.Path(__file__).resolve().parent.parent / "dbt" / "seeds" / "series_catalog.csv"


def test_fred_parse_both_headers_and_skips_missing():
    for head in ("observation_date", "DATE"):
        got = fred.parse(f"{head},DGS10\n2024-01-02,3.95\n2024-01-03,.\n2024-01-04,\n".encode(), "DGS10")
        assert got == {dt.date(2024, 1, 2): 3.95}


def test_fred_parse_rejects_other_series():
    with pytest.raises(ValueError):
        fred.parse(b"observation_date,DGS2\n2024-01-02,4.3\n", "DGS10")


def test_yahoo_parse_uses_exchange_day_and_adjclose():
    ts = int(dt.datetime(2024, 1, 3, 0, 30, tzinfo=dt.timezone.utc).timestamp())  # 19:30 on Jan 2 in New York
    doc = {"chart": {"error": None, "result": [{"meta": {"symbol": "URTH", "gmtoffset": -18000},
           "timestamp": [ts], "indicators": {"quote": [{"close": [130.0]}], "adjclose": [{"adjclose": [128.5]}]}}]}}
    assert yahoo.parse(json.dumps(doc).encode(), "URTH") == {dt.date(2024, 1, 2): 128.5}


def test_yahoo_parse_rejects_wrong_symbol():
    doc = {"chart": {"error": None, "result": [{"meta": {"symbol": "ACWI"}, "timestamp": [],
           "indicators": {"quote": [{"close": []}]}}]}}
    with pytest.raises(ValueError):
        yahoo.parse(json.dumps(doc).encode(), "URTH")


def test_load_is_idempotent_and_keeps_revisions(tmp_path):
    con = store.connect(str(tmp_path / "t.duckdb"))
    d1, d2 = dt.date(2024, 1, 2), dt.date(2024, 1, 3)
    t1, t2, t3 = (dt.datetime(2024, 1, 5, h) for h in (1, 2, 3))
    assert store.load(con, "fred", "DGS10", {d1: 3.9, d2: 4.0}, t1, "a") == 2
    assert store.load(con, "fred", "DGS10", {d1: 3.9, d2: 4.0}, t2, "b") == 0   # same values: nothing new
    assert store.load(con, "fred", "DGS10", {d1: 3.9, d2: 4.1}, t3, "c") == 1   # one revision
    rows = con.execute("select obs_date, value, fetched_at from raw.observations order by 1, 3").fetchall()
    assert rows == [(d1, 3.9, t1), (d2, 4.0, t1), (d2, 4.1, t3)]


def test_land_never_rewrites_a_file(tmp_path):
    t = dt.datetime(2024, 1, 5, 1)
    p = store.land(tmp_path, "yahoo", "EURUSD=X", b"first", t)
    store.land(tmp_path, "yahoo", "EURUSD=X", b"second", t)
    assert p.read_bytes() == b"first" and p.name == "20240105T010000Z.json"


def test_loader_and_dbt_catalog_list_the_same_series():
    with SEED.open() as f:
        seed = {(r["source"], r["series_id"]) for r in csv.DictReader(f)}
    loader = {(src, s) for src, cat in sources.SOURCES.items() for s in cat}
    assert seed == loader


def test_sample_payloads_parse():
    for src, s, payload in sample.payloads():
        rows = (fred.parse if src == "fred" else yahoo.parse)(payload, s)
        assert len(rows) > 1000
