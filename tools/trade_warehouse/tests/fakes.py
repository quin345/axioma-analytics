"""Test doubles: an in-memory QuestDB that understands the statements the Syncer issues, a synthetic
journal built with the real autotrade schema, and a quote feed from a DataFrame."""
from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[3]


def journal_schema() -> str:
    """The live journal DDL (ctrader_autotrade/autotrade/journal.py SCHEMA)."""
    src = (REPO / "ctrader_autotrade" / "autotrade" / "journal.py").read_text()
    m = re.search(r'SCHEMA = """(.*?)"""', src, re.S)
    return m.group(1)


def make_journal(path: Path, instance="axT", timeframe="1m", mode="DEMO") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(journal_schema())
    conn.execute("INSERT INTO runs (mode, config_json, account_id, started_ms) VALUES (?,?,?,?)",
                 (mode, f'{{"instance_name": "{instance}", "instance_timeframe": "{timeframe}", "entry_z": 1.0}}',
                  1234, 1_795_000_000_000))
    conn.commit()
    return conn


def add_trade(conn, i: int, t0: int = 1_795_000_060_000, slot: int = 60_000, sid: int = 41):
    """One time-exit trade: signal at t0, entry 2 s later, exit one slot later."""
    sig = f"{sid}-{(t0 + i * 10 * slot) // 1000}"
    ts = t0 + i * 10 * slot
    conn.execute("INSERT INTO signals (signal_id, run_id, ts_ms, symbol_id, slot_end_ms, z_poc, spread, decision, "
                 "reason, taker_entry) VALUES (?,?,?,?,?,?,?,?,?,?)", (sig, 1, ts + 2000, sid, ts, 1.5, 0.1, "enter", "enter", 100.05))
    conn.execute("INSERT INTO orders (client_order_id, run_id, ts_ms, symbol_id, side, volume, kind, signal_id, status) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (f"E{i}", 1, ts + 2000, sid, "BUY", 100, "ENTRY", sig, "ORDER_FILLED"))
    conn.execute("INSERT INTO fills (run_id, ts_ms, symbol_id, client_order_id, price, volume) VALUES (?,?,?,?,?,?)",
                 (1, ts + 2500, sid, f"E{i}", 100.05, 100))
    conn.execute("INSERT INTO trades (run_id, symbol_id, side, volume, signal_id, client_order_id, entry_ms, exit_ms, "
                 "entry_price, exit_price, reason, pnl_net, gross, commission, swap) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (1, sid, "BUY", 100, sig, f"E{i}", ts + 2500, ts + slot + 2500, 100.05, 100.10, "time", 0.04, 0.05, -0.01, 0.0))
    conn.execute("INSERT INTO transitions (run_id, ts_ms, symbol_id, from_state, to_state) VALUES (?,?,?,?,?)",
                 (1, ts + 2000, sid, "IDLE", "PENDING_NEW"))
    conn.execute("INSERT INTO risk_events (run_id, ts_ms, symbol_id, kind, detail) VALUES (?,?,?,?,?)",
                 (1, ts + 2000, sid, "entry_blocked", "spread_guard"))
    conn.execute("INSERT OR REPLACE INTO bars (symbol_id, slot_end_ms, has_data, mid_close) VALUES (?,?,?,?)",
                 (sid, ts, 1, 100.0))
    conn.commit()
    return sig


# ---- in-memory QuestDB ----

def _split_unescaped(s: str, sep: str) -> list[str]:
    out, cur, i, inq = [], "", 0, False
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            cur += s[i:i + 2]
            i += 2
            continue
        if c == '"':
            inq = not inq
        if c == sep and not inq:
            out.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    out.append(cur)
    return out


def _unesc(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m.group(1), m.group(1)), s)


def parse_ilp(line: str):
    head, fields, ts = _split_unescaped(line, " ")
    parts = _split_unescaped(head, ",")
    table, tags = _unesc(parts[0]), {}
    for p in parts[1:]:
        k, v = p.split("=", 1)
        tags[_unesc(k)] = _unesc(v)
    vals = {}
    for f in _split_unescaped(fields, ","):
        k, v = f.split("=", 1)
        if v.startswith('"'):
            vals[_unesc(k)] = _unesc(v[1:-1])
        elif v.endswith("i"):
            vals[_unesc(k)] = int(v[:-1])
        elif v.endswith("t") and v[:-1].lstrip("-").isdigit():
            vals[_unesc(k)] = int(v[:-1])
        elif v in ("t", "f"):
            vals[_unesc(k)] = v == "t"
        else:
            vals[_unesc(k)] = float(v)
    return table, tags, vals, int(ts)


class FakeQuestDB:
    def __init__(self):
        self.tables: dict[str, dict] = {}   # name -> {"cols": {name: TYPE}, "keys": [...], "rows": {key: row}}
        self.writes = 0

    def ping(self):
        return True

    def exec(self, sql: str) -> dict:
        s = " ".join(sql.split())
        m = re.match(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*)\) TIMESTAMP\(ts\).*DEDUP UPSERT KEYS\((.*)\)", s)
        if m:
            name, body, keys = m.groups()
            if name not in self.tables:
                cols = {}
                for c in body.split(","):
                    n, t = c.strip().split()
                    cols[n.lower()] = t.upper()
                self.tables[name] = {"cols": cols, "keys": [k.strip() for k in keys.split(",")], "rows": {}}
            return {"ddl": "OK"}
        m = re.match(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+) (\w+)", s)
        if m:
            t, c, ty = m.groups()
            self.tables[t]["cols"].setdefault(c.lower(), ty.upper())
            return {"ddl": "OK"}
        m = re.match(r"SHOW COLUMNS FROM (\w+)", s)
        if m:
            t = self.tables.get(m.group(1))
            if t is None:
                from tools.trade_warehouse.questdb import QuestDBError
                raise QuestDBError("table does not exist")
            return {"columns": [{"name": "column"}, {"name": "type"}], "dataset": [[c, ty] for c, ty in t["cols"].items()]}
        m = re.match(r"SELECT (max\(\w+\)) FROM (\w+) WHERE instance = '(.*)'", s)
        if m:
            expr, t, inst = m.groups()
            col = expr[4:-1]
            rows = [r for r in self.tables[t]["rows"].values() if r.get("instance") == inst and r.get(col) is not None]
            v = max((r[col] for r in rows), default=None)
            return {"columns": [{"name": "max"}], "dataset": [[v]]}
        m = re.match(r"SELECT \* FROM (\w+)$", s)
        if m:
            t = self.tables[m.group(1)]
            cols = list(t["cols"])
            return {"columns": [{"name": c} for c in cols], "dataset": [[r.get(c) for c in cols] for r in t["rows"].values()]}
        raise AssertionError(f"FakeQuestDB: unsupported SQL {s}")

    def scalar(self, sql):
        d = self.exec(sql)
        return d["dataset"][0][0] if d.get("dataset") else None

    def columns(self, table):
        t = self.tables.get(table)
        return dict(t["cols"]) if t else {}

    def write(self, lines, chunk=2000):
        n = 0
        for ln in lines:
            if not ln:
                continue
            table, tags, vals, ts = parse_ilp(ln)
            t = self.tables[table]
            row = {"ts": ts, **tags, **vals}
            for c in list(tags) + list(vals):          # ILP auto-creates unknown columns
                t["cols"].setdefault(c.lower(), "VARCHAR" if isinstance(row[c], str) else "DOUBLE")
            key = tuple(row.get(k) for k in t["keys"])
            t["rows"][key] = row                       # DEDUP UPSERT: last write wins
            n += 1
        self.writes += n
        return n


class FrameQuotes:
    """asof() over a fixed DataFrame of (ms, b, a) per symbol."""

    def __init__(self, frames: dict):
        self.frames = frames
        self.failed = None

    def asof(self, account, symbol_id, ts_ms, max_age_ms=30_000):
        q = self.frames[int(symbol_id)]
        ts = np.asarray(ts_ms, dtype="float64")
        idx = np.searchsorted(q["ms"].to_numpy(), ts, side="right") - 1
        ok = idx >= 0
        b = np.where(ok, q["b"].to_numpy()[np.clip(idx, 0, None)], np.nan)
        a = np.where(ok, q["a"].to_numpy()[np.clip(idx, 0, None)], np.nan)
        return pd.DataFrame({"t": ts, "bid": b, "ask": a, "age_ms": 0.0, "mid": (a + b) / 2})
