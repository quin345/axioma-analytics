"""Event envelope v1 (docs/DATA_PLATFORM.md section 5).

One JSON message per source message. The JetStream header `Nats-Msg-Id` is "<type>:<key>";
the server drops a second publish with the same id inside the stream's duplicate window.
Three clocks: ts_exch (exchange time), ts_event (venue event time), ts_recv (local receipt,
before parse). ts_pub is when the message was enqueued for publishing. All in integer
microseconds since the epoch, UTC. (run, pseq) is the producer's own sequence: +1 per
message within one run, so a hole means messages were lost before the bus.
"""
import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional

try:
    import orjson
except ImportError:     # pragma: no cover  (stdlib fallback, ~3x slower)
    orjson = None

from . import ENVELOPE_VERSION
from .types import TYPES, subject_for

MSG_ID_HEADER = "Nats-Msg-Id"

# ts_exch outside this window is rejected (section 3.6: null / 1970 timestamps seen in agg_dom).
TS_MIN_US = 1_420_070_400_000_000          # 2015-01-01
TS_FUTURE_SLACK_US = 86_400 * 1_000_000    # now + 1 day

_REQUIRED = ("v", "type", "sv", "key", "src", "run", "pseq", "ts_exch", "ts_event",
             "ts_recv", "ts_pub", "payload")


class EnvelopeError(ValueError):
    pass


def now_us():
    return time.time_ns() // 1000


@dataclass
class Envelope:
    type: str
    sv: int
    key: str
    src: str
    run: str
    pseq: int
    ts_exch: Optional[int]
    ts_event: Optional[int]
    ts_recv: int
    ts_pub: int
    payload: dict
    ts_exch_src: Optional[str] = None
    v: int = ENVELOPE_VERSION
    # set by the consumer on receipt (not part of the wire format)
    raw_size: int = field(default=0, compare=False, repr=False)
    stream_seq: int = field(default=0, compare=False, repr=False)
    delivered: int = field(default=0, compare=False, repr=False)

    # -- identity -------------------------------------------------------------
    @property
    def msg_id(self):
        return f"{self.type}:{self.key}"

    @property
    def subject(self):
        return subject_for(self.type, self.payload)

    @property
    def dedup_key(self):
        """Sink idempotency key for the whole message (rows add their own, see rows.KEYS)."""
        return self.msg_id

    # -- wire -----------------------------------------------------------------
    def to_dict(self):
        d = {"v": self.v, "type": self.type, "sv": self.sv, "key": self.key, "src": self.src,
             "run": self.run, "pseq": self.pseq, "ts_exch": self.ts_exch}
        if self.ts_exch_src is not None:
            d["ts_exch_src"] = self.ts_exch_src
        d.update(ts_event=self.ts_event, ts_recv=self.ts_recv, ts_pub=self.ts_pub,
                 payload=self.payload)
        return d

    def to_bytes(self):
        # allow_nan=False: NaN/Infinity are not JSON; a producer bug must fail loudly here.
        return json.dumps(self.to_dict(), separators=(",", ":"), allow_nan=False).encode()

    @classmethod
    def from_dict(cls, d):
        if type(d) is not dict:
            raise EnvelopeError("envelope is not an object")
        try:
            v, type_, sv, key, src, run, pseq = (d["v"], d["type"], d["sv"], d["key"], d["src"],
                                                 d["run"], d["pseq"])
            ts_exch, ts_event, ts_recv, ts_pub, payload = (d["ts_exch"], d["ts_event"], d["ts_recv"],
                                                           d["ts_pub"], d["payload"])
        except KeyError:
            missing = [k for k in _REQUIRED if k not in d]
            raise EnvelopeError(f"missing fields: {missing}") from None
        # type(x) is int: rejects bool and float, and is much cheaper than isinstance on the hot path
        if v != ENVELOPE_VERSION or type(v) is not int:
            raise EnvelopeError(f"unsupported envelope version {v!r}")
        if type_ not in TYPES:
            raise EnvelopeError(f"unknown type {type_!r}")
        for name, val in (("sv", sv), ("pseq", pseq), ("ts_recv", ts_recv), ("ts_pub", ts_pub)):
            if type(val) is not int:
                raise EnvelopeError(f"{name} must be an integer")
        for name, val in (("ts_exch", ts_exch), ("ts_event", ts_event)):
            if val is not None and type(val) is not int:
                raise EnvelopeError(f"{name} must be an integer or null")
        for name, val in (("key", key), ("src", src), ("run", run)):
            if type(val) is not str or not val:
                raise EnvelopeError(f"{name} must be a non-empty string")
        if type(payload) is not dict:
            raise EnvelopeError("payload must be an object")
        return cls(type=type_, sv=sv, key=key, src=src, run=run, pseq=pseq, ts_exch=ts_exch,
                   ts_event=ts_event, ts_recv=ts_recv, ts_pub=ts_pub, payload=payload,
                   ts_exch_src=d.get("ts_exch_src"), v=v)

    @classmethod
    def from_bytes(cls, data):
        try:
            d = orjson.loads(data) if orjson else json.loads(data)
        except ValueError as e:
            raise EnvelopeError(f"not JSON: {e}") from None
        env = cls.from_dict(d)
        env.raw_size = len(data)
        return env


def validate(env, now=None):
    """Semantic checks beyond shape: raises EnvelopeError (consumer routes it to ops.reject)."""
    spec = TYPES[env.type]
    if env.ts_recv <= 0:
        raise EnvelopeError("ts_recv is mandatory")
    if env.ts_exch is None:
        if spec.ts_exch_required:
            raise EnvelopeError(f"{env.type}: ts_exch is null")
    else:
        hi = (now if now is not None else now_us()) + TS_FUTURE_SLACK_US
        if not TS_MIN_US <= env.ts_exch <= hi:
            raise EnvelopeError(f"ts_exch out of range: {env.ts_exch}")
    if env.ts_exch_src not in (None, "exchange", "last_spot"):
        raise EnvelopeError(f"bad ts_exch_src {env.ts_exch_src!r}")
    try:
        env.subject
    except (KeyError, TypeError) as e:
        raise EnvelopeError(f"payload lacks the instrument fields: {e!r}") from None
    return env
