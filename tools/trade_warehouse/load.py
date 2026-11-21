"""Load the warehouse tables as pandas frames, from QuestDB or straight from the journals.

The three paths (journals, QuestDB, Fabric) give the same shape: {journal table name: DataFrame} with the journal columns plus
`instance`, `timeframe`, `run_mode` (the run's mode: DEMO / DRY_RUN). Missing tables are empty frames.
"""
from __future__ import annotations

import pandas as pd

from . import journal_src as js
from .sync import SPECS, qname


def from_journals(instances: list[js.Instance]) -> dict[str, pd.DataFrame]:
    parts: dict[str, list[pd.DataFrame]] = {s.journal: [] for s in SPECS}
    for inst in instances:
        conn = js.connect_ro(inst.db_path)
        try:
            modes = {}
            if js.table_columns(conn, "runs"):
                modes = {r["run_id"]: str(r["mode"] or "").upper() for r in conn.execute("SELECT run_id, mode FROM runs")}
            for s in SPECS:
                cols = js.table_columns(conn, s.journal)
                if not cols:
                    continue
                rows = [r for b in js.read_batches(conn, s.journal, batch=5000) for r in b]
                df = pd.DataFrame(rows, columns=["_rowid"] + [c for c, _ in cols]).drop(columns="_rowid")
                df.columns = [qname(c) for c in df.columns]
                df["instance"], df["timeframe"] = inst.name, inst.timeframe
                df["run_mode"] = df["run_id"].map(modes) if "run_id" in df else None
                parts[s.journal].append(df)
        finally:
            conn.close()
    return {k: (pd.concat(v, ignore_index=True) if v else pd.DataFrame()) for k, v in parts.items()}


def from_questdb(db, prefix: str = "") -> dict[str, pd.DataFrame]:
    out = {}
    for s in SPECS:
        t = f"{prefix}{s.table}"
        if not db.columns(t):
            out[s.journal] = pd.DataFrame()
            continue
        d = db.exec(f"SELECT * FROM {t}")
        df = pd.DataFrame(d.get("dataset", []), columns=[c["name"] for c in d.get("columns", [])])
        out[s.journal] = df.drop(columns=[c for c in ("ts",) if c in df.columns])
    return out


def from_fabric(store, prefix: str = "") -> dict[str, pd.DataFrame]:
    """The same frames from the Fabric `trading.*` tables (store: fabric.FabricStore)."""
    out = {}
    for s in SPECS:
        t = f"{prefix}{s.table}"
        if not store.columns(t):
            out[s.journal] = pd.DataFrame()
            continue
        names, rows = store.read_table(t)
        df = pd.DataFrame(rows, columns=names)
        out[s.journal] = df.drop(columns=[c for c in ("ts",) if c in df.columns])
    return out
