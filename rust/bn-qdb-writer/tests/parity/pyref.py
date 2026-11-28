"""Python side of the Python/Rust parity harness for bn-qdb-writer.

Run from the repository root with the venv (it imports dataplane); stdin and stdout carry the data:
    pyref.py cases            the parity inputs (tests/fixtures/parity_cases.jsonl)
    pyref.py dump             per-message reference output (tests/fixtures/parity_expected.txt)
    pyref.py batch            the ILP request bodies of one batch (tests/fixtures/parity_batch_expected.txt)
    pyref.py ctcases          the cTrader parity inputs (tests/fixtures/ct_parity_cases.jsonl); `dump` and
                              `batch` on them give ct_parity_expected.txt / ct_parity_batch_expected.txt
    pyref.py xcases           the bn-collector-only types (binance.forceorder, binance.trading_session,
                              binance.book_l20; tests/fixtures/extra_parity_cases.jsonl); `dump` and `batch` on them
                              give extra_parity_expected.txt / extra_parity_batch_expected.txt
    pyref.py ddl              qdb_writer.ddl_statements as JSON
    pyref.py synth N          benchmark input in the live MD_BINANCE mix
    pyref.py bench FILE [R]   the Python hot path on FILE

One input line = a JSON string holding the raw message bytes. `dump` / `batch` use the code of the
live writer: Envelope.from_bytes + validate (Consumer._ingest), rows.qdb_rows + the QDB_SKIP filter
+ format_row (QdbSink.write), QdbSink.write_rows (per-table stable sort by ts, QDB_BATCH_ROWS chunks).
"""
import asyncio
import json
import os
import random
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
sys.path.insert(0, ROOT)

from dataplane.envelope import Envelope, EnvelopeError, validate  # noqa: E402
from dataplane.gaps import GapTracker  # noqa: E402
from dataplane.qdb_writer import QdbSink, load_config  # noqa: E402
from dataplane.rows import format_row, qdb_rows, supported  # noqa: E402
from dataplane.rows.ilp import format_rows  # noqa: E402

NOW_US = 1_795_184_800_000_000          # validate(now=...) for the fixtures (ts_exch upper bound)
GOLDEN = os.path.join(ROOT, "dataplane", "tests", "golden")
BN_TYPES = ("binance.book_ticker", "binance.agg_trade", "binance.mark_price", "binance.depth_snapshot",
            "binance.book_l5", "binance.collector_event")


def read_cases(f):
    return [json.loads(line).encode("utf-8", "surrogatepass") for line in f if line.strip()]


def write_case(out, raw):
    out.write(json.dumps(raw.decode("utf-8", "surrogatepass")) + "\n")


# -- reference outputs ------------------------------------------------------------------------------
def dump_one(raw, cfg, now=NOW_US):
    """Output lines in the format of `bn-qdb-writer dump`."""
    try:
        env = Envelope.from_bytes(raw)
        validate(env, now=now)
    except EnvelopeError as e:
        return ["REJECT\t" + str(e).replace("\n", " ")]
    if not supported(env.type):
        return ["UNSUPPORTED"]
    rev = {v: k for k, v in cfg.names.items()}
    try:
        built = qdb_rows(env, cfg.names)
    except (KeyError, TypeError, ValueError, IndexError) as e:
        return ["BAD\t%r" % (e,)]
    kept = [r for r in built if (str(r.symbols.get("symbol", "")).upper(), rev.get(r.table)) not in cfg.skip]
    return ["ROWS\t%d\t%d" % (len(kept), len(built) - len(kept))] + [format_row(r) for r in kept]


def batch_bodies(raws, cfg, now=NOW_US):
    """The ILP request bodies QdbSink.write sends for these messages as one batch."""
    envs = []
    for raw in raws:
        try:
            env = Envelope.from_bytes(raw)
            validate(env, now=now)
        except EnvelopeError:
            continue
        envs.append(env)
    sent = []

    def send(rows):
        sent.append((rows[0].table, len(rows), format_rows(rows)))
        return 204, ""

    sink = QdbSink(cfg, send=send, query=lambda sql: {})
    asyncio.run(sink.write(envs))
    return sent


def env_config():
    return load_config(dict(os.environ, PROBE_INTERVAL_S="0"))


# -- synthetic cases --------------------------------------------------------------------------------
def rand_float(rng):
    k = rng.random()
    if k < 0.25:
        return round(rng.uniform(0, 100_000), rng.randint(0, 8))
    if k < 0.45:
        return float(rng.randint(0, 10 ** rng.randint(0, 17)))
    if k < 0.6:
        return rng.uniform(-1, 1) * 10 ** rng.randint(-12, 20)
    if k < 0.7:
        return rng.choice([0.0, -0.0, 1e-05, 0.0001, 1e16, 1e15, 9999999999999998.0, 5e-324, 1.7976931348623157e308])
    while True:                                 # any finite double
        f = struct.unpack("<d", struct.pack("<Q", rng.getrandbits(64)))[0]
        if f == f and abs(f) != float("inf"):
            return f


def rand_num(rng):
    k = rng.random()
    if k < 0.85:
        return rand_float(rng)
    if k < 0.95:
        return rng.randint(-10 ** 12, 10 ** 12)     # an int where a float is expected: written as a LONG
    return rng.choice([None, True, "3.5"])


SYMBOLS = ["BTCUSDT", "ETHUSDT", "XAUUSDT", "btc usdt", "A,B=C", "back\\\\slash", "new\nline", "tab\there", "ÄÖÜ€",
           "", 123, None, 1.5, True]


def rand_sym(rng):
    return rng.choice(SYMBOLS) if rng.random() < 0.3 else rng.choice(SYMBOLS[:3])


def rand_levels(rng):
    return [[rand_num(rng), rand_num(rng)] for _ in range(rng.choice([0, 1, 2, 5, 5, 5, 6]))]


def payload_for(rng, t):
    s = rand_sym(rng)
    if t == "binance.book_ticker":
        p = {"symbol": s, "update_id": rng.randint(0, 2 ** 53), "bid_px": rand_num(rng), "bid_qty": rand_num(rng),
             "ask_px": rand_num(rng), "ask_qty": rand_num(rng)}
    elif t == "binance.agg_trade":
        p = {"symbol": s, "agg_id": rng.randint(0, 2 ** 40), "price": rand_num(rng), "qty": rand_num(rng),
             "first_trade_id": rng.randint(0, 2 ** 40), "last_trade_id": rng.randint(0, 2 ** 40),
             "is_buyer_maker": rng.choice([True, False, True, False, 1, None])}
    elif t == "binance.mark_price":
        p = {"symbol": s, "mark_px": rand_num(rng), "index_px": rand_num(rng), "est_settle_px": rand_num(rng),
             "funding_rate": rand_num(rng), "next_funding_ts": rng.choice([1795190400000000, None, 1.5])}
    elif t == "binance.depth_snapshot":
        p = {"symbol": s, "snapshot_id": rng.randint(0, 2 ** 40), "bids": rand_levels(rng), "asks": rand_levels(rng)}
    elif t == "binance.book_l5":
        p = {"symbol": s, "final_update_id": rng.randint(0, 2 ** 50), "bids": rand_levels(rng), "asks": rand_levels(rng),
             "bid_qty_sum_5": rand_num(rng), "ask_qty_sum_5": rand_num(rng)}
        for k in ("mid", "microprice"):
            if rng.random() < 0.8:
                p[k] = rand_num(rng) if rng.random() < 0.9 else None
    else:
        p = {"symbol": s, "kind": rng.choice(["resync", "start", "a b", None, 7]),
             "detail": rng.choice(["pu=9 != previous u=8", "quote \" and \\\\back", "multi\nline\r\n", "", "üñ€", None, 5, 2.5])}
    if rng.random() < 0.05:                    # a missing column: BAD (Python KeyError)
        keys = [k for k in p if k != "symbol"]
        if keys:
            del p[rng.choice(keys)]
    if rng.random() < 0.05:
        p["extra_field"] = {"nested": [1, 2]}  # unknown keys are ignored
    return p


def envelope(rng, t, pseq):
    ts = 1_795_184_745_000_000 + rng.randint(0, 3_600_000_000)
    d = {"v": 1, "type": t, "sv": 1, "key": "K%d" % pseq, "src": "binance-collector@" + rng.choice(["BTCUSDT", "ETHUSDT"]),
         "run": rng.choice(["r1", "r2"]), "pseq": pseq,
         "ts_exch": None if t == "binance.collector_event" and rng.random() < 0.7 else ts,
         "ts_event": rng.choice([ts + 150, None]), "ts_recv": ts + 70_000, "ts_pub": ts + 70_150,
         "payload": payload_for(rng, t)}
    if rng.random() < 0.1:
        d["ts_exch_src"] = rng.choice(["exchange", "last_spot"])
    return d


def invalid_cases(base):
    """Each validation rule of Envelope.from_dict / validate once (REJECT)."""
    out = [b"not json", b"[1, 2]", b"{}", b"{\"v\": 1}", b"\"text\"", b"{\"v\": 1} trailing"]
    for k, v in [("v", 2), ("v", True), ("v", 1.0), ("type", "binance.nope"), ("sv", "1"), ("pseq", 1.0),
                 ("ts_recv", None), ("ts_pub", True), ("ts_exch", "1"), ("ts_event", 1.5), ("key", ""),
                 ("src", 5), ("run", None), ("payload", [1]), ("payload", None), ("ts_recv", 0), ("ts_exch", None),
                 ("ts_exch", 5), ("ts_exch", NOW_US + 2 * 86_400_000_000), ("ts_exch_src", "bogus"), ("ts_exch_src", 1)]:
        d = dict(base)
        d[k] = v
        out.append(json.dumps(d).encode())
    d = dict(base)
    d["payload"] = {k: v for k, v in base["payload"].items() if k != "symbol"}
    out.append(json.dumps(d).encode())
    for k in ("payload", "v", "ts_pub"):
        d = dict(base)
        del d[k]
        out.append(json.dumps(d).encode())
    return out


def cases(n=4000, seed=20261123):
    rng = random.Random(seed)
    out = []
    for name in sorted(os.listdir(GOLDEN)):
        # the six original types only: the bn-collector-only ones have their own cases (x_cases)
        if name.startswith("binance.") and name[:-len(".v1.json")] not in X_TYPES:
            with open(os.path.join(GOLDEN, name)) as f:
                text = f.read()
            out.append(Envelope.from_dict(json.loads(text)).to_bytes())
            out.append(text.encode())                           # the pretty-printed file itself
    for i in range(n):
        t = rng.choice(BN_TYPES + ("binance.book_ticker",) * 4 + ("binance.depth_update", "binance.book_l2"))
        d = envelope(rng, t, i)
        if rng.random() < 0.5:
            out.append(json.dumps(d, separators=(",", ":")).encode())
        else:
            out.append(json.dumps(d, ensure_ascii=False, indent=rng.choice([None, 1])).encode())
    base = envelope(random.Random(1), "binance.book_ticker", 1)
    base["payload"]["symbol"] = "BTCUSDT"
    out += invalid_cases(base)
    return out


# -- cTrader cases (WRITE_CTRADER=1: ct_depth / ct_spot) ---------------------------------------------
CT_STRS = ["acgmarkets", "icmarketssc", "a b", "A,B=C", "q\"uote", "back\\slash", "new\nline", "\u00e9\u20ac", "\U0001f600",
           "ctl\x01\x7f", "", 49208255, 136, None, 1.5, True]


def ct_sym(rng):
    return rng.choice(CT_STRS) if rng.random() < 0.3 else rng.choice(["49208255", "136", "acgmarkets"])


def ct_level_value(rng):
    k = rng.random()
    if k < 0.45:
        return rng.randint(0, 10 ** rng.randint(1, 12))       # the collector's raw integers (x 1e5 prices)
    if k < 0.85:
        return rand_float(rng)
    return rng.choice([None, True, False, "2630.15", "\u00e9\"\\", -5, [1, [2.5]], 0])


def ct_levels(rng):
    k = rng.random()
    if k < 0.9:
        return [[ct_level_value(rng), ct_level_value(rng)] for _ in range(rng.choice([0, 1, 2, 5, 10, 20]))]
    return rng.choice([None, "x", 5, 2.5, True, [], [1, 2, 3], [[1]], [["a", "b", "c"]]])


CT_AGG = ("total_bid", "total_ask", "best_bid", "best_ask", "imbalance", "imbalance_ratio", "vwap_bid",
          "vwap_ask", "vwap_spread", "rel_spread", "rel_vwap_spread")


def ct_payload(rng, t, i):
    if t == "ctrader.depth":
        seq = rng.choice([5021 + i] * 6 + [None, 1.5, 2 ** 62, "7", True])
        p = {"eventId": "49208255-136-%d" % i, "timestamp": "2026-11-20T10:00:01.234000+00:00", "eventSeq": seq,
             "eventDate": "2026-11-20"}
        for k in CT_AGG:
            p[k] = rand_num(rng)
        p.update(broker=ct_sym(rng), ctidTraderAccountId=ct_sym(rng), symbolId=ct_sym(rng),
                 valid=rng.choice([True, False, True, None, 1, "yes"]), bids=ct_levels(rng), asks=ct_levels(rng))
        if rng.random() < 0.1:
            p["ts_recv"] = "2026-11-20T10:00:01.500000+00:00"     # the collector's own field: not a column
    else:
        p = {"broker": ct_sym(rng), "account": ct_sym(rng), "symbol_id": ct_sym(rng),
             "seq": rng.choice([rng.randint(0, 2 ** 62), 77, None, 1.5]),
             "bid": rng.choice([rand_num(rng), None]), "ask": rng.choice([rand_num(rng), None])}
    if rng.random() < 0.05:                    # a missing column: BAD (Python KeyError)
        keys = [k for k in p if k not in ("broker", "ctidTraderAccountId", "symbolId", "account", "symbol_id",
                                         "eventId", "timestamp", "eventDate", "ts_recv")]
        del p[rng.choice(keys)]
    if rng.random() < 0.05:
        p["extra_field"] = {"nested": [1, 2]}
    return p


def ct_envelope(rng, t, pseq):
    ts = 1_795_184_745_000_000 + rng.randint(0, 3_600_000_000)
    d = {"v": 1, "type": t, "sv": 1, "key": "K%d" % pseq, "src": "ctrader-collector@" + rng.choice(["acgmarkets-136", "x"]),
         "run": rng.choice(["r1", "r2"]), "pseq": pseq, "ts_exch": ts, "ts_event": None,
         "ts_recv": ts + 70_000, "ts_pub": ts + 70_150, "payload": ct_payload(rng, t, pseq)}
    if t == "ctrader.depth" and rng.random() < 0.8:
        d["ts_exch_src"] = "last_spot"
    return d


def ct_cases(n=3000, seed=20261124):
    """Goldens (compact + as stored), the golden_cases / test_ct_writer adapter inputs, synthetic
    ct_depth / ct_spot envelopes with edge values (some binance ones mixed in), and the cTrader
    validation rules. No JSON object inside the levels: a known difference (README)."""
    from dataplane import adapters
    from dataplane.tests import golden_cases as g
    rng = random.Random(seed)
    out = []
    for name in sorted(os.listdir(GOLDEN)):
        if name.startswith("ctrader."):
            with open(os.path.join(GOLDEN, name)) as f:
                text = f.read()
            out.append(Envelope.from_dict(json.loads(text)).to_bytes())
            out.append(text.encode())
    raw_row = dict(g.CT_ROW, bids=[(263015000, 500), (263000000, 700)], asks=[(263045000, 400)],
                   best_bid=263015000.0, best_ask=263045000.0)
    evs = [adapters.ctrader_depth(raw_row, g.CT_TS_MS),
           adapters.ctrader_depth(dict(raw_row, best_bid=None, imbalance_ratio=None, bids=[]), g.CT_TS_MS),
           adapters.ctrader_depth(g.CT_ROW),                                   # ts_exch from the ISO timestamp
           adapters.ctrader_spot("icmarketssc", 48664595, 41, 1795184745700001, g.CT_TS_MS, 263015000, None),
           adapters.ctrader_spot("acgmarkets", 49208255, 136, 77, g.CT_TS_MS, 2630.15, 2630.45)]
    for i, ev in enumerate(evs):
        out.append(Envelope(type=ev.type, sv=1, key=ev.key, src="ctrader-collector@x", run=g.RUN, pseq=i + 1,
                            ts_exch=ev.ts_exch, ts_event=ev.ts_event, ts_recv=g.RECV_US, ts_pub=g.RECV_US + 5,
                            payload=ev.payload, ts_exch_src=ev.ts_exch_src).to_bytes())
    for i in range(n):
        r = rng.random()
        if r < 0.1:
            d = envelope(rng, rng.choice(BN_TYPES), i)
        else:
            d = ct_envelope(rng, "ctrader.depth" if r < 0.7 else "ctrader.spot", i)
        if rng.random() < 0.5:
            out.append(json.dumps(d, separators=(",", ":")).encode())
        else:
            out.append(json.dumps(d, ensure_ascii=False, indent=rng.choice([None, 1])).encode())
    base = ct_envelope(random.Random(2), "ctrader.depth", 1)
    for k, v in [("ts_exch", None), ("ts_exch", 5), ("ts_exch_src", "bogus"), ("type", "ctrader.nope")]:
        d = dict(base)
        d[k] = v
        out.append(json.dumps(d).encode())
    for t, key in [("ctrader.depth", "broker"), ("ctrader.depth", "symbolId"), ("ctrader.spot", "account"),
                   ("ctrader.spot", "symbol_id"), ("ctrader.spot", "broker")]:
        d = ct_envelope(random.Random(3), t, 1)
        d["payload"] = {k: v for k, v in d["payload"].items() if k != key}
        out.append(json.dumps(d).encode())
    d = ct_envelope(random.Random(4), "ctrader.depth", 1)        # no ctidTraderAccountId: spot instrument keys
    d["payload"] = {k: v for k, v in d["payload"].items() if k != "ctidTraderAccountId"}
    out.append(json.dumps(d).encode())
    d["payload"].update(account="1", symbol_id="2")
    out.append(json.dumps(d).encode())
    return out


# -- bn-collector-only types (2026-11-28) ------------------------------------------------------------
X_TYPES = ("binance.forceorder", "binance.trading_session", "binance.book_l20")
X_STRS = ["SELL", "BUY", "LIMIT", "IOC", "FILLED", "a b", "A,B=C", "q\"uote", "back\\slash", "new\nline", "é€",
          "", 7, None, 1.5, True]
MARKETS = ["EquityUpdate", "CommodityUpdate", "FXUpdate", "KR_EquityUpdate", "HK_EquityUpdate", "CN_EquityUpdate",
           "TW_EquityUpdate", "a b.c", "x*y>z"]
SESSIONS = ["PRE_MARKET", "REGULAR", "AFTER_MARKET", "OVERNIGHT", "NO_TRADING"]


def x_str(rng, good):
    return rng.choice(X_STRS) if rng.random() < 0.2 else rng.choice(good)


def x_ts(rng):
    return rng.choice([1_795_132_800_000_000 + rng.randint(0, 10 ** 11)] * 8 + [None, 1.5, True, "1", 0])


def x_payload(rng, t):
    if t == "binance.forceorder":
        p = {"symbol": rand_sym(rng), "side": x_str(rng, ["SELL", "BUY"]), "order_type": x_str(rng, ["LIMIT"]),
             "tif": x_str(rng, ["IOC"]), "qty": rand_num(rng), "price": rand_num(rng), "avg_price": rand_num(rng),
             "status": x_str(rng, ["FILLED", "PARTIALLY_FILLED"]), "last_filled_qty": rand_num(rng),
             "filled_qty": rand_num(rng)}
        req = [k for k in p if k != "symbol"]
    elif t == "binance.trading_session":
        p = {"market": x_str(rng, MARKETS), "session_type": x_str(rng, SESSIONS), "start_ts": x_ts(rng),
             "end_ts": x_ts(rng)}
        req = [k for k in p if k != "market"]
    else:
        n = rng.choice([0, 1, 5, 6, 10, 19, 20, 20, 20, 21])
        p = {"symbol": rand_sym(rng), "final_update_id": rng.randint(0, 2 ** 50),
             "bids": [[rand_num(rng), rand_num(rng)] for _ in range(n)],
             "asks": [[rand_num(rng), rand_num(rng)] for _ in range(rng.choice([n, 0, 3, 20]))]}
        req = [k for k in p if k != "symbol"]
    if rng.random() < 0.05:                    # a missing column: BAD
        del p[rng.choice(req)]
    if rng.random() < 0.05:
        p["extra_field"] = {"nested": [1, 2]}
    return p


def x_cases(n=3000, seed=20261128):
    """Goldens (compact + as stored), synthetic envelopes of the three types with edge values (some existing
    binance types mixed in) and their validation rules (trading_session needs "market")."""
    rng = random.Random(seed)
    out = []
    for name in X_TYPES:
        with open(os.path.join(GOLDEN, name + ".v1.json")) as f:
            text = f.read()
        out.append(Envelope.from_dict(json.loads(text)).to_bytes())
        out.append(text.encode())
    for i in range(n):
        if rng.random() < 0.1:
            d = envelope(rng, rng.choice(BN_TYPES), i)
        else:
            t = rng.choice(X_TYPES)
            d = envelope(rng, "binance.book_ticker", i)
            d["type"] = t
            d["payload"] = x_payload(rng, t)
        if rng.random() < 0.5:
            out.append(json.dumps(d, separators=(",", ":")).encode())
        else:
            out.append(json.dumps(d, ensure_ascii=False, indent=rng.choice([None, 1])).encode())
    for t, key in [("binance.trading_session", "market"), ("binance.forceorder", "symbol"), ("binance.book_l20", "symbol")]:
        d = envelope(random.Random(5), "binance.book_ticker", 1)
        d["type"] = t
        d["payload"] = {k: v for k, v in x_payload(random.Random(6), t).items() if k != key}
        out.append(json.dumps(d).encode())
    for t in X_TYPES:
        d = envelope(random.Random(7), "binance.book_ticker", 1)
        d["type"], d["ts_exch"] = t, None
        d["payload"] = x_payload(random.Random(8), t)
        out.append(json.dumps(d).encode())
    return out


# -- benchmark --------------------------------------------------------------------------------------
# Mix of the live MD_BINANCE flow, 2026-11-23 13:15-14:15 UTC (QuestDB row counts per table, read-only):
# book_ticker 9 639 709, agg_trade 735 496, book_l5 106 162, mark_price 12 468 (+ a few snapshots).
MIX = (("binance.book_ticker", 0.9180), ("binance.agg_trade", 0.0700), ("binance.book_l5", 0.0101),
       ("binance.mark_price", 0.0012), ("binance.depth_snapshot", 0.0007))
SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XAUUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT"]


def synth(n, seed=7, ts0=None):
    """Realistic envelopes (the shapes of the collector adapters) in the live mix; consecutive pseq per symbol."""
    rng = random.Random(seed)
    pseq = {s: 0 for s in SYMS}
    out = []
    ts = ts0 or 1_795_184_745_000_000
    for i in range(n):
        r, acc, t = rng.random(), 0.0, MIX[0][0]
        for t, w in MIX:
            acc += w
            if r < acc:
                break
        s = rng.choice(SYMS[:2]) if rng.random() < 0.8 else rng.choice(SYMS)
        ts += rng.randint(0, 400)
        px = round(rng.uniform(1000, 100000), 2)
        if t == "binance.book_ticker":
            p = {"symbol": s, "update_id": 12179792477312 + i, "bid_px": px, "bid_qty": round(rng.uniform(0, 50), 3),
                 "ask_px": round(px + 0.01, 2), "ask_qty": round(rng.uniform(0, 50), 3)}
        elif t == "binance.agg_trade":
            p = {"symbol": s, "agg_id": 109841043 + i, "price": px, "qty": round(rng.uniform(0, 5), 3),
                 "first_trade_id": 252111133 + i, "last_trade_id": 252111134 + i, "is_buyer_maker": rng.random() < 0.5}
        elif t == "binance.book_l5":
            bids = [[round(px - k * 0.1, 2), round(rng.uniform(0, 9), 3)] for k in range(5)]
            asks = [[round(px + 0.1 + k * 0.1, 2), round(rng.uniform(0, 9), 3)] for k in range(5)]
            q = max(1e-9, bids[0][1] + asks[0][1])
            p = {"symbol": s, "final_update_id": 15 + i, "bids": bids, "asks": asks,
                 "bid_qty_sum_5": round(sum(x for _, x in bids), 3), "ask_qty_sum_5": round(sum(x for _, x in asks), 3),
                 "mid": (bids[0][0] + asks[0][0]) / 2, "microprice": (asks[0][0] * bids[0][1] + bids[0][0] * asks[0][1]) / q}
        elif t == "binance.mark_price":
            p = {"symbol": s, "mark_px": px, "index_px": px - 1.5, "est_settle_px": px - 2.5, "funding_rate": 2.485e-05,
                 "next_funding_ts": 1795190400000000}
        else:
            p = {"symbol": s, "snapshot_id": 7 + i, "bids": [[px - k, 1.0] for k in range(5)],
                 "asks": [[px + k, 1.0] for k in range(5)]}
        pseq[s] += 1
        env = Envelope(type=t, sv=1, key="%s:%d" % (s, i), src="binance-collector@" + s,
                       run="0123456789abcdef0123456789abcdef", pseq=pseq[s], ts_exch=ts,
                       ts_event=None if t == "binance.depth_snapshot" else ts + 150,
                       ts_recv=ts + 60_000, ts_pub=ts + 60_150, payload=p)
        out.append(env.to_bytes())
    return out


def bench(path, repeat=3, batch=15_000):
    """The Python writer hot path without I/O: from_bytes + validate + gap tracking (Consumer._track)
    + QdbSink.write (qdb_rows, per-table sort, chunks, format_rows in the send); process CPU time."""
    with open(path) as f:
        raws = read_cases(f)
    cfg = env_config()
    best = None
    for _ in range(repeat):
        gaps = GapTracker()
        sink = QdbSink(cfg, send=lambda rows: (format_rows(rows), (204, ""))[1], query=lambda sql: {})
        loop = asyncio.new_event_loop()
        c0 = time.process_time()
        for i in range(0, len(raws), batch):
            envs = []
            for raw in raws[i:i + batch]:
                env = Envelope.from_bytes(raw)
                validate(env)
                gaps.observe(env.src, env.run, env.pseq)
                envs.append(env)
            loop.run_until_complete(sink.write(envs))
        cpu = time.process_time() - c0
        loop.close()
        best = cpu if best is None else min(best, cpu)
        print("run: %d msgs, cpu %.3f s" % (len(raws), cpu), file=sys.stderr)
    print(json.dumps({"msgs": len(raws), "cpu_s": best, "msgs_per_cpu_s": round(len(raws) / best)}))


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    out = sys.stdout
    if cmd == "cases":
        for raw in cases():
            write_case(out, raw)
    elif cmd == "ctcases":
        for raw in ct_cases():
            write_case(out, raw)
    elif cmd == "xcases":
        for raw in x_cases():
            write_case(out, raw)
    elif cmd == "synth":
        ts0 = int(argv[3]) if len(argv) > 3 else None
        for raw in synth(int(argv[2]), ts0=ts0):
            write_case(out, raw)
    elif cmd == "dump":
        cfg = env_config()
        for raw in read_cases(sys.stdin):
            for line in dump_one(raw, cfg):
                out.write(line + "\n")
    elif cmd == "batch":
        cfg = env_config()
        for table, n, body in batch_bodies(read_cases(sys.stdin), cfg):
            out.write("--- %s %d\n%s" % (table, n, body))
    elif cmd == "ddl":
        from dataplane.qdb_writer import ddl_statements
        print(json.dumps(ddl_statements(env_config())))
    elif cmd == "bench":
        bench(argv[2], int(argv[3]) if len(argv) > 3 else 3)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
