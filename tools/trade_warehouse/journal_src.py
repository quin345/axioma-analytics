"""Read side: discover instance journals and read them READ-ONLY (they are live SQLite WAL files).

An instance journal is any `<state root>/**/autotrade.db`. Its instance name and timeframe come from
the newest run's config_json (instance_name / instance_timeframe), else INSTANCE.json next to the
database, else the directory name. Nothing here ever writes to a journal: connections are opened
with `file:...?mode=ro` and `PRAGMA query_only=1`.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

DEFAULT_STATE_ROOT = Path(__file__).resolve().parents[2] / "ctrader_autotrade" / "state"
# The live checkout, used when this package runs from a git worktree without its own state.
LIVE_STATE_ROOT = Path("/root/axioma-analytics/ctrader_autotrade/state")

# Journal tables mirrored to QuestDB (buckets are a pruned warm-up cache and are not mirrored).
TABLES = ("runs", "signals", "orders", "fills", "trades", "risk_events", "transitions", "bars", "schema_version")


@dataclass(frozen=True)
class Instance:
    name: str
    timeframe: str
    db_path: Path


def connect_ro(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.execute("PRAGMA query_only=1")
    conn.row_factory = sqlite3.Row
    return conn


def _instance_meta(conn: sqlite3.Connection, db_path: Path) -> tuple[str, str]:
    name = tf = None
    try:   # schema v2: runs.instance (NULL on runs older than the migration)
        if any(c == "instance" for c, _ in table_columns(conn, "runs")):
            row = conn.execute("SELECT instance FROM runs WHERE instance IS NOT NULL ORDER BY run_id DESC LIMIT 1").fetchone()
            name = row[0] if row else None
    except sqlite3.Error:
        pass
    try:
        for (cfg,) in conn.execute("SELECT config_json FROM runs ORDER BY run_id DESC"):
            try:
                d = json.loads(cfg or "{}")
            except ValueError:
                continue
            name = name or d.get("instance_name")
            tf = tf or d.get("instance_timeframe")
            if name and tf:
                break
    except sqlite3.Error:
        pass
    meta = db_path.parent / "INSTANCE.json"
    if (not name or not tf) and meta.is_file():
        try:
            d = json.loads(meta.read_text())
            name, tf = name or d.get("name"), tf or d.get("timeframe")
        except (OSError, ValueError):
            pass
    return str(name or db_path.parent.name), str(tf or "unknown")


def discover(state_root: Optional[Path] = None) -> list[Instance]:
    """Every instance journal under state_root (default: the repo's ctrader_autotrade/state)."""
    root = Path(state_root) if state_root else DEFAULT_STATE_ROOT
    if state_root is None and not any(root.glob("**/autotrade.db")) and LIVE_STATE_ROOT.is_dir():
        root = LIVE_STATE_ROOT
    out: list[Instance] = []
    for p in sorted(root.glob("**/autotrade.db")):
        conn = connect_ro(p)
        try:
            name, tf = _instance_meta(conn, p)
        finally:
            conn.close()
        out.append(Instance(name, tf, p))
    names = [i.name for i in out]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise ValueError(f"two journals claim the same instance name: {sorted(dup)}")
    return out


def table_columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str]]:
    """[(column, declared type)] in table order; [] when the table does not exist."""
    return [(r[1], (r[2] or "").upper()) for r in conn.execute(f'PRAGMA table_info("{table}")')]


def has_rowid(conn: sqlite3.Connection, table: str) -> bool:
    try:
        conn.execute(f'SELECT rowid FROM "{table}" LIMIT 1').fetchall()
        return True
    except sqlite3.OperationalError:
        return False


def read_batches(conn: sqlite3.Connection, table: str, where: str = "", args: tuple = (),
                 batch: int = 2000) -> Iterator[list[dict]]:
    """Rows as dicts (plus `_rowid`) in rowid order, `batch` at a time (keeps memory and lock time small)."""
    last = -(2 ** 63)
    cond = f"({where}) AND " if where else ""
    while True:
        rows = conn.execute(f'SELECT rowid AS _rowid, * FROM "{table}" WHERE {cond}rowid > ? '
                            f'ORDER BY rowid LIMIT ?', (*args, last, batch)).fetchall()
        if not rows:
            return
        yield [dict(r) for r in rows]
        last = rows[-1]["_rowid"]
        if len(rows) < batch:
            return
