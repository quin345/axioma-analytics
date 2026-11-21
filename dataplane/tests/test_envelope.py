import json

import pytest

from ..envelope import Envelope, EnvelopeError, validate
from ..types import subject_for, token
from . import golden_cases as g


def test_roundtrip_and_header_and_subject():
    env = g.envelope("binance.book_ticker")
    back = Envelope.from_bytes(env.to_bytes())
    assert back == env and back.raw_size == len(env.to_bytes())
    assert env.msg_id == "binance.book_ticker:XAUUSDT:12179792477312"
    assert env.subject == "md.binance.book_ticker.XAUUSDT"


def test_wire_field_order_and_optional_ts_exch_src():
    d = json.loads(g.envelope("binance.book_ticker").to_bytes())
    assert list(d) == ["v", "type", "sv", "key", "src", "run", "pseq", "ts_exch", "ts_event",
                       "ts_recv", "ts_pub", "payload"]
    d = json.loads(g.envelope("ctrader.depth").to_bytes())
    assert d["ts_exch_src"] == "last_spot" and d["ts_event"] is None


def test_subjects_match_the_design_doc():
    assert g.envelope("ctrader.depth").subject == "md.ctrader.depth.acgmarkets.49208255.136"
    assert g.envelope("ctrader.spot").subject == "md.ctrader.spot.acgmarkets.49208255.136"
    assert g.envelope("binance.collector_event").subject == "ops.binance.collector_event.XAUUSDT"
    # multi-symbol collector events must not break the subject
    assert subject_for("binance.collector_event", {"symbol": "XAUUSDT,XAGUSDT"}) == \
        "ops.binance.collector_event.XAUUSDT_XAGUSDT"
    assert token("a.b*c>d e") == "a_b_c_d_e"


@pytest.mark.parametrize("field", ["v", "type", "key", "run", "pseq", "ts_exch", "ts_recv", "ts_pub", "payload"])
def test_missing_required_field(field):
    d = g.envelope("binance.agg_trade").to_dict()
    del d[field]
    with pytest.raises(EnvelopeError):
        Envelope.from_dict(d)


def test_bad_shapes():
    d = g.envelope("binance.agg_trade").to_dict()
    for k, v in (("v", 2), ("type", "nope"), ("pseq", "1"), ("pseq", True), ("key", ""),
                 ("payload", []), ("ts_exch", 1.5)):
        with pytest.raises(EnvelopeError):
            Envelope.from_dict({**d, k: v})
    with pytest.raises(EnvelopeError):
        Envelope.from_bytes(b"{not json")


def test_nan_in_payload_fails_loudly_at_encode():
    env = g.envelope("binance.agg_trade")
    env.payload = {**env.payload, "price": float("nan")}
    with pytest.raises(ValueError):
        env.to_bytes()


def test_validate_rejects_bad_ts_exch_and_missing_instrument():
    env = g.envelope("ctrader.depth")
    validate(env, now=env.ts_recv)
    for bad in (None, 0, 3_000_000, env.ts_recv + 10 * 86400 * 1_000_000):
        env.ts_exch = bad
        with pytest.raises(EnvelopeError):
            validate(env, now=env.ts_recv)
    ev = g.envelope("binance.collector_event")        # null ts_exch is legal here
    validate(ev, now=ev.ts_recv)
    env = g.envelope("binance.book_ticker")
    env.payload = {}
    with pytest.raises(EnvelopeError):
        validate(env, now=env.ts_recv)
    env = g.envelope("binance.book_ticker")
    env.ts_recv = 0
    with pytest.raises(EnvelopeError):
        validate(env, now=1)
