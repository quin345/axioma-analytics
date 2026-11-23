"""Deterministic synthetic collector inputs for the Rust/Python equivalence test and the benchmarks.

Simulates Binance: a true order book, a depthUpdate chain (U/u/pu) with REST snapshots that are
consistent with it, bookTicker/aggTrade/markPrice traffic, plus the awkward cases: stale and good
snapshots, pu gaps (resync), public reconnects, thin books, unknown/other-symbol/bad messages,
number formats (exponents, trailing zeros, huge ids).

    python3 gen_fixture.py --seed 1 --steps 20000 --symbols XAUUSDT --levels 5 > ops.jsonl
    python3 gen_fixture.py --bench --rate-mix > bench.jsonl   (traffic only, for benchmarks)
"""
import argparse
import json
import random

T0_MS = 1795184745000


class Sim:
    def __init__(self, rnd, sym, mid, tick, qty_dec):
        self.r, self.sym, self.tick, self.qd = rnd, sym, tick, qty_dec
        self.bids, self.asks = {}, {}
        self.mid = mid
        self.u = 1000
        self.agg = 5_000_000
        self.trade = 9_000_000
        self.bt = 12179792477312
        for i in range(1, 40):
            self.bids[round(mid - i * tick, 8)] = self.qty()
            self.asks[round(mid + i * tick, 8)] = self.qty()

    def qty(self):
        return round(self.r.choice([0.001, 0.01, 0.1, 1, 5]) * self.r.randint(1, 900), self.qd)

    def px(self, p):
        # Binance sends fixed decimals with trailing zeros
        return f"{p:.{max(2, len(str(self.tick).split(chr(46))[-1]))}f}"

    def q(self, x):
        return f"{x:.{self.qd}f}"

    def depth(self, t_ms, skip=0, changes=None):
        """One depthUpdate; mutates the true book. skip > 0 leaves a hole in the u chain (gap)."""
        r = self.r
        U = self.u + 1 + skip
        u = U + r.randint(0, 6)
        pu = self.u + skip if skip else self.u
        bids, asks = [], []
        for _ in range(r.randint(0, 6) if changes is None else changes):
            side, book = (bids, self.bids) if r.random() < 0.5 else (asks, self.asks)
            sign = -1 if side is bids else 1
            lvl = r.choice([0, 0, 1, 2, 3, 4, 5, 8, 15, 30]) if changes is None else r.randint(0, 60)
            p = round(self.mid + sign * (lvl + 1) * self.tick, 8)
            c = r.random()
            if c < 0.25:
                qty = 0.0                       # delete (maybe a level that does not exist)
            elif c < 0.4 and p in book:
                qty = book[p]                   # re-send the same quantity
            else:
                qty = self.qty()
            if qty == 0:
                book.pop(p, None)
            else:
                book[p] = qty
            side.append([self.px(p), self.q(qty)])
        if r.random() < 0.05:                   # the mid drifts
            self.mid = round(self.mid + r.choice([-1, 1]) * self.tick, 8)
        self.u = u
        d = {"e": "depthUpdate", "E": t_ms + 2, "T": t_ms, "s": self.sym, "U": U, "u": u, "pu": pu,
             "b": bids, "a": asks}
        return {"stream": self.sym.lower() + "@depth@100ms", "data": d}

    def snapshot(self, L, t_ms, thin=False, with_t=True):
        bids = [] if thin else [[self.px(p), self.q(q)] for p, q in sorted(self.bids.items(), reverse=True)]
        asks = [[self.px(p), self.q(q)] for p, q in sorted(self.asks.items())]
        self.r.shuffle(bids)                    # the collector must sort them
        s = {"lastUpdateId": L, "bids": bids, "asks": asks}
        if with_t:
            s.update(E=t_ms + 1, T=t_ms)
        return s

    def book_ticker(self, t_ms):
        self.bt += self.r.randint(1, 50)
        bb = max(self.bids) if self.bids else self.mid - self.tick
        ba = min(self.asks) if self.asks else self.mid + self.tick
        d = {"e": "bookTicker", "u": self.bt, "s": self.sym, "b": self.px(bb), "B": self.q(self.qty()),
             "a": self.px(ba), "A": self.q(self.qty()), "T": t_ms, "E": t_ms + 1}
        if self.r.random() < 0.02:
            d.pop("E")
        return {"stream": self.sym.lower() + "@bookTicker", "data": d}

    def agg_trade(self, t_ms, wrapped=True):
        self.agg += 1
        f = self.trade + 1
        self.trade += self.r.randint(1, 4)
        d = {"e": "aggTrade", "E": t_ms + 3, "a": self.agg, "s": self.sym, "p": self.px(self.mid),
             "q": self.q(self.qty()), "nq": "1", "f": f, "l": self.trade, "T": t_ms,
             "m": self.r.random() < 0.5, "st": 1}
        return {"stream": self.sym.lower() + "@aggTrade", "data": d} if wrapped else d

    def mark(self, t_ms):
        rate = self.r.choice(["0.00002485", "-0.00010000", "0.00000100", "0.00010000", "0.00000000", "0.01"])
        d = {"e": "markPriceUpdate", "E": t_ms, "s": self.sym, "p": self.px(self.mid) + "1",
             "P": self.px(self.mid), "i": self.px(self.mid - self.tick), "r": rate, "T": t_ms + 3_600_000}
        return {"stream": self.sym.lower() + "@markPrice@1s", "data": d}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("--symbols", default="XAUUSDT")
    ap.add_argument("--levels", type=int, default=5)
    ap.add_argument("--bench", action="store_true", help="traffic only, no edge cases")
    a = ap.parse_args()
    r = random.Random(a.seed)
    syms = a.symbols.split(",")
    params = {"XAUUSDT": (3581.95, 0.01, 3), "BTCUSDT": (98765.4, 0.1, 3), "ETHUSDT": (3456.78, 0.01, 3),
              "SOLUSDT": (187.123, 0.001, 2)}
    sims = {s: Sim(r, s, *params.get(s, (100.0, 0.01, 2))) for s in syms}
    out = []
    wall = T0_MS * 1000 + 700123
    mono = 1000.0
    t = T0_MS

    def op(op_name, **kw):
        nonlocal wall, mono
        wall += r.randint(50, 3000)
        mono += r.random() * (0.02 if a.bench else 0.3)
        d = {"op": op_name, "wall_us": wall, "mono": round(mono, 6)}
        d.update(kw)
        out.append(d)

    def ws(kind, msg):
        raw = msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":") if r.random() < 0.5 else (", ", ": "))
        op(kind, raw=raw, recv_ns=wall * 1000 + r.randint(0, 999) + 3000)

    def snap(s, thin=False, stale=False, with_t=True):
        sim = sims[s]
        L = sim.u - (10_000 if stale else 0)
        body = json.dumps(sim.snapshot(L, t, thin=thin, with_t=with_t))
        op("snapshot", symbol=s, body=body, recv_us=wall + 1500)

    out.append({"op": "config", "symbols": syms, "levels": a.levels})
    joined = ",".join(syms)
    op("event", symbol=joined, kind="start", detail="sink=bus levels=%d snapshot_interval_s=900.0" % a.levels)
    op("event", symbol=joined, kind="connect", detail="public")
    op("event", symbol=joined, kind="connect", detail="market")
    for s in syms:   # buffer a few diffs, a stale snapshot (rejected), then a good one
        for _ in range(3):
            t += 100
            ws("public", sims[s].depth(t))
        if not a.bench:
            snap(s, stale=True)
        snap(s, with_t=r.random() < 0.8)
    for i in range(a.steps):
        t += r.randint(1, 30)
        s = r.choice(syms)
        sim = sims[s]
        c = r.random()
        if c < 0.12:
            ws("public", sim.depth(t))
        elif c < 0.55:
            ws("public", sim.book_ticker(t))
        elif c < 0.93:
            ws("market", sim.agg_trade(t, wrapped=r.random() < 0.9))
        elif c < 0.95:
            ws("market", sim.mark(t))
        elif a.bench:
            ws("public", sim.book_ticker(t))
        else:
            k = r.randrange(9)
            if k == 0:      # pu gap -> resync, then a fresh snapshot
                ws("public", sim.depth(t, skip=r.randint(1, 5)))
                ws("public", sim.depth(t + 1))
                snap(s)
            elif k == 1:    # public reconnect: books reset, diffs buffer, snapshot
                op("event", symbol=joined, kind="disconnect", detail="public: ConnectionClosed")
                op("disconnect_public")
                op("event", symbol=joined, kind="connect", detail="public")
                for x in syms:
                    ws("public", sims[x].depth(t))
                    snap(x, thin=r.random() < 0.2)
            elif k == 2:
                ws(r.choice(["public", "market"]), "{\"result\":null,\"id\":1}")
            elif k == 3:
                other = sim.book_ticker(t)
                other["data"]["s"] = "DOGEUSDT"
                ws("public", other)
            elif k == 4:
                ws(r.choice(["public", "market"]), r.choice(["not json", "{\"e\":\"aggTrade\",\"s\":\"%s\"}" % s, "{\"e\": \"bookTicker\", \"s\": \"%s\", \"u\": 1}" % s]))
            elif k == 5:    # unusual but valid number formats
                m = sim.agg_trade(t)
                m["data"]["p"] = r.choice(["123456789012345678", "0.00000001", "1e-7", "65000.10", "7"])
                m["data"]["q"] = r.choice([0.5, 2, "3.000"])
                ws("market", m)
            elif k == 6:
                d = {"e": "depthUpdate", "E": t, "T": t, "s": s, "U": 1, "u": 2, "pu": 0, "b": [], "a": []}
                ws("market", d)                 # depth on the market connection: nothing published
            elif k == 7:
                op("event", symbol=s, kind="drift", detail="ok top20 match at u=%d (snapshot %d)" % (sim.u, sim.u))
            else:
                mono += 11.0                     # lets the next bad message be reported again
    for d in out:
        print(json.dumps(d, separators=(",", ":")))


if __name__ == "__main__":
    main()
