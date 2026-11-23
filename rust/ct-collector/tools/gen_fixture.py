"""Synthetic cTrader session for the equivalence harness: serialized ProtoMessage frames built with the
vendored pb2 classes (the bytes the collector reads from the socket), plus clock changes and stall checks.
Prints ops.jsonl (format: src/bin/ct-replay.rs).

Covers: the auth / symbol-list handshake, depth events (bid, ask, both, neither, overwrites, deletions of
known and unknown ids, zero and huge sizes, other / unknown symbols, depth before the first spot), spot
events (no timestamp, timestamp 0, missing sides, other / unknown symbols), heartbeats, ignored known types,
every fatal and token-error message, an unknown payload type, corrupt payloads and stall checks.

    venv/bin/python rust/ct-collector/tools/gen_fixture.py --seed 1 --steps 20000 --symbols XAUUSD,EURUSD
"""
import argparse
import json
import os
import random
import sys

sys.dont_write_bytecode = True
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ctrader_collector", "collector"))

from ctrader_open_api.messages import OpenApiCommonMessages_pb2 as CM  # noqa: E402
from ctrader_open_api.messages import OpenApiMessages_pb2 as M  # noqa: E402

ACCOUNT = 48449283
# name -> (id, base price x 1e5)
UNIVERSE = {"XAUUSD": (41, 263015000), "EURUSD": (1, 115234), "GBPUSD": (2, 131020), "BTCUSD": (101, 9876543210000),
            "US500": (77, 590012)}
UNKNOWN_ID = 777


def frame(msg, client_msg_id=None, payload=None):
    pm = CM.ProtoMessage(payloadType=msg.payloadType if msg is not None else 0)
    pm.payload = msg.SerializePartialToString() if payload is None else payload
    if client_msg_id is not None:
        pm.clientMsgId = client_msg_id
    return pm.SerializeToString().hex()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("--symbols", default="XAUUSD,EURUSD")
    ap.add_argument("--missing-symbol", action="store_true", help="the symbol list lacks one configured symbol")
    a = ap.parse_args()
    r = random.Random(a.seed)
    symbols = a.symbols.split(",")
    out = sys.stdout
    clock = {"wall_us": 1_795_184_745_000_000 + r.randrange(10**6), "mono": 1000.0}
    ts_ms = {"v": 1_795_184_745_000}

    def op(kind, **kw):
        out.write(json.dumps(dict(op=kind, **kw), separators=(",", ":")) + "\n")

    def tick():
        clock["wall_us"] += r.choice([1, 1000, 50_000, 400_000, 2_000_000, r.randrange(1, 5_000_000)])
        clock["mono"] += r.choice([0.0, 0.001, 0.25, 1.5, r.uniform(0, 30), r.uniform(0, 700)]) if r.random() < 0.3 else 0.01
        return dict(wall_us=clock["wall_us"], mono=round(clock["mono"], 6))

    def send(msg, cid=None, payload=None):
        op("frame", hex=frame(msg, cid, payload), **tick())

    op("config", broker="icmarketssc", account=ACCOUNT, symbols=symbols, client_id="app-client-id",
       client_secret="app-secret", access_token="test-token-not-real", token_fp="0123456789abcdef")
    op("connected")
    send(M.ProtoOAApplicationAuthRes(), "1")
    send(M.ProtoOAAccountAuthRes(ctidTraderAccountId=ACCOUNT), "2")
    res = M.ProtoOASymbolsListRes(ctidTraderAccountId=ACCOUNT)
    for name, (sid, _) in UNIVERSE.items():
        if a.missing_symbol and name == symbols[-1]:
            continue
        res.symbol.add(symbolId=sid, symbolName=name)
    res.symbol.add(symbolId=555)                       # no name
    res.symbol.add(symbolId=556, symbolName="XAUUSD.x")
    send(res, "3")

    ids = [UNIVERSE[s][0] for s in symbols if s in UNIVERSE] + [UNIVERSE["GBPUSD"][0], UNKNOWN_ID]
    base = {UNIVERSE[n][0]: UNIVERSE[n][1] for n in UNIVERSE}
    base[UNKNOWN_ID] = 1000
    sizes = [0, 1, 100, 10_000, 1_000_000, 100_000_000, 10_000_000_000]

    def size():
        x = r.random()
        if x < 0.02:
            return r.randrange(2**40, 2**63)
        if x < 0.1:
            return r.randrange(1, 2**36)
        return r.choice(sizes)

    def price(sid):
        b = base[sid]
        return max(0, b + r.randrange(-50, 51) * max(1, b // 100000))

    for _ in range(a.steps):
        x = r.random()
        sid = r.choices(ids, weights=[10] * (len(ids) - 2) + [1, 1])[0]
        if x < 0.38:
            ev = M.ProtoOASpotEvent(ctidTraderAccountId=ACCOUNT, symbolId=sid)
            if r.random() < 0.85:
                ev.bid = price(sid)
            if r.random() < 0.85:
                ev.ask = price(sid) + r.randrange(0, 30)
            y = r.random()
            if y < 0.95:
                ts_ms["v"] += r.randrange(0, 700)
                ev.timestamp = ts_ms["v"]
            elif y < 0.97:
                ev.timestamp = 0
            send(ev)
        elif x < 0.395:
            # wipe the book, optionally leaving one side or zero sizes (empty / one-sided books, null fields)
            ev = M.ProtoOADepthEvent(ctidTraderAccountId=ACCOUNT, symbolId=sid)
            ev.deletedQuotes.extend(range(1, 70))
            y = r.random()
            for i in range(r.choice([0, 1, 3])):
                q = ev.newQuotes.add(id=i + 1, size=0 if y < 0.3 else size())
                if y < 0.65:
                    q.bid = price(sid)
                else:
                    q.ask = price(sid)
            send(ev)
        elif x < 0.85:
            ev = M.ProtoOADepthEvent(ctidTraderAccountId=ACCOUNT, symbolId=sid)
            for _ in range(r.choice([0, 1, 1, 2, 3, 6, 12])):
                q = ev.newQuotes.add(id=r.randrange(1, 60), size=size())
                y = r.random()
                if y < 0.46:
                    q.bid = price(sid)
                elif y < 0.92:
                    q.ask = price(sid) + 10
                elif y < 0.96:
                    q.bid, q.ask = price(sid), price(sid)
            ev.deletedQuotes.extend(r.randrange(1, 70) for _ in range(r.choice([0, 0, 1, 2, 4])))
            send(ev)
        elif x < 0.88:
            send(CM.ProtoHeartbeatEvent())
        elif x < 0.90:
            send(r.choice([M.ProtoOASubscribeDepthQuotesRes(ctidTraderAccountId=ACCOUNT),
                           M.ProtoOASubscribeSpotsRes(ctidTraderAccountId=ACCOUNT)]), str(r.randrange(10)))
        elif x < 0.93:
            op("stall", stall_seconds=r.choice([0, 1, 10, 300]), **tick())
        elif x < 0.935:
            send(M.ProtoOAAccountsTokenInvalidatedEvent(ctidTraderAccountIds=[1, 2], reason="refresh"))
        elif x < 0.94:
            send(M.ProtoOAAccountDisconnectEvent(ctidTraderAccountId=12345))
        else:
            # terminal conditions: Python and Rust both report them; the replay keeps going
            k = r.randrange(12)
            if k == 0:
                send(M.ProtoOAErrorRes(errorCode="INVALID_REQUEST", description="bad thing"))
            elif k == 1:
                send(M.ProtoOAErrorRes(errorCode="CH_ACCESS_TOKEN_INVALID"))
            elif k == 2:
                send(CM.ProtoErrorRes(errorCode="OA_AUTH_TOKEN_EXPIRED", description="expired é"))
            elif k == 3:
                send(CM.ProtoErrorRes(errorCode="SERVER_ERROR"))
            elif k == 4:
                send(M.ProtoOAAccountsTokenInvalidatedEvent(ctidTraderAccountIds=r.choice([[], [ACCOUNT], [1, ACCOUNT]]),
                                                            reason=r.choice(["", "refreshed"])))
            elif k == 5:
                send(M.ProtoOAAccountDisconnectEvent(ctidTraderAccountId=ACCOUNT))
            elif k == 6:
                ev = M.ProtoOAClientDisconnectEvent()
                if r.random() < 0.5:
                    ev.reason = "maintenance"
                send(ev)
            elif k == 7:
                pm = CM.ProtoMessage(payloadType=9999, payload=b"")
                op("frame", hex=pm.SerializeToString().hex(), **tick())
            elif k == 8:
                send(M.ProtoOADepthEvent(), payload=b"\xff\xff")
            elif k == 9:
                send(M.ProtoOASpotEvent(), payload=b"\x08")
            elif k == 10:
                pm = CM.ProtoMessage(payloadType=2155)      # no payload field at all
                op("frame", hex=pm.SerializeToString().hex(), **tick())
            else:
                send(M.ProtoOAErrorRes(errorCode="CH_CLIENT_AUTH_FAILURE", description="x"), "1")


if __name__ == "__main__":
    main()
