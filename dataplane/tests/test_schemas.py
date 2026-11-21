import copy
import json

import pytest

from .. import schema_check
from . import golden_cases as g


def test_additive_payload_fields_stay_valid():
    d = g.envelope("binance.depth_update").to_dict()
    d["payload"]["new_field"] = 1
    assert schema_check.check(d) == []


@pytest.mark.parametrize("name,field", [
    ("binance.book_ticker", "update_id"), ("binance.depth_update", "bids"), ("binance.agg_trade", "is_buyer_maker"),
    ("binance.mark_price", "next_funding_ts"), ("binance.depth_snapshot", "snapshot_id"),
    ("binance.collector_event", "kind"), ("ctrader.depth", "eventId"), ("ctrader.spot", "seq")])
def test_missing_payload_field_is_invalid(name, field):
    d = g.envelope(name).to_dict()
    del d["payload"][field]
    assert schema_check.check(d)


def test_wrong_types_are_invalid():
    d = g.envelope("binance.book_ticker").to_dict()
    d["payload"]["bid_px"] = "3581.95"
    assert schema_check.check(d)
    d = g.envelope("binance.collector_event").to_dict()
    d["payload"]["kind"] = "exploded"
    assert schema_check.check(d)
    d = g.envelope("ctrader.depth").to_dict()
    d["payload"]["best_bid"] = None           # nullable, valid
    assert schema_check.check(d) == []
    d["payload"]["total_bid"] = None          # not nullable
    assert schema_check.check(d)


def test_envelope_schema_rejects_unknown_envelope_fields_and_bad_clocks():
    d = g.envelope("binance.agg_trade").to_dict()
    assert schema_check.errors_envelope({**d, "extra": 1})
    assert schema_check.errors_envelope({**d, "ts_recv": 0})
    assert schema_check.errors_envelope({**d, "ts_exch_src": "magic"})


def test_schema_files_are_valid_json_schema():
    from jsonschema import Draft202012Validator
    for name, sv in schema_check.available():
        Draft202012Validator.check_schema(json.loads((schema_check.SCHEMA_DIR / name / f"v{sv}.json").read_text()))
