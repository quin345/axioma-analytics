"""Renders docs/data-model/PHYSICAL_CATALOG.md from the live catalogs: Fabric SQL (sys.* views), QuestDB (tables() and
table_columns()) and the SQLite record store (sqlite_master). Read-only: SELECTs and PRAGMA reads only.

    venv/bin/python -m tools.datamodel.gen_physical [--out docs/data-model/PHYSICAL_CATALOG.md]
        [--questdb http://127.0.0.1:9000] [--sqlite /root/axioma-analytics/webapp/data/axioma.db]

Row counts are the engines' approximate counts at generation time. Regenerate when a table is added or changed.
A source that is unreachable is reported in its section and the rest is still rendered.
"""
import argparse
import datetime as dt
import json
import sqlite3
import urllib.parse
import urllib.request

FABRIC_COLUMNS = """
SELECT s.name, t.name, c.column_id, c.name, ty.name, c.max_length, c.precision, c.scale, c.is_nullable
FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id
JOIN sys.columns c ON c.object_id = t.object_id
JOIN sys.types ty ON ty.user_type_id = c.user_type_id
ORDER BY s.name, t.name, c.column_id"""

FABRIC_TABLES = """
SELECT s.name, t.name,
       SUM(CASE WHEN p.index_id IN (0, 1) THEN p.rows ELSE 0 END),
       MAX(CASE WHEN p.index_id IN (0, 1) THEN p.data_compression_desc END)
FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id
LEFT JOIN sys.partitions p ON p.object_id = t.object_id
GROUP BY s.name, t.name ORDER BY s.name, t.name"""

FABRIC_KEYS = """
SELECT s.name, t.name, i.name, i.type_desc, i.is_primary_key, i.ignore_dup_key, ic.key_ordinal, c.name
FROM sys.indexes i JOIN sys.tables t ON t.object_id = i.object_id
JOIN sys.schemas s ON s.schema_id = t.schema_id
JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id AND ic.is_included_column = 0
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE i.index_id > 0
ORDER BY s.name, t.name, i.index_id, ic.key_ordinal"""


def sqltype(name, max_len, prec, scale):
    n = name.lower()
    if n in ("varchar", "char", "varbinary"):
        return f"{n}({'max' if max_len == -1 else max_len})"
    if n in ("nvarchar", "nchar"):
        return f"{n}({'max' if max_len == -1 else max_len // 2})"
    if n in ("decimal", "numeric"):
        return f"{n}({prec},{scale})"
    if n in ("datetime2", "time", "datetimeoffset"):
        return f"{n}({scale})"
    return n


def md_table(header, rows):
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for r in rows:
        out.append("| " + " | ".join(str(x).replace("|", "\\|") for x in r) + " |")
    return out


def fabric_section():
    from tools.fabric_sink.config import load_config
    from tools.fabric_sink.db import Fabric
    fab = Fabric(load_config())
    try:
        tables = fab.query(FABRIC_TABLES)
        cols = fab.query(FABRIC_COLUMNS)
        keys = fab.query(FABRIC_KEYS)
    finally:
        fab.close()
    colmap, keymap = {}, {}
    for s, t, _, c, ty, ml, pr, sc, nul in cols:
        colmap.setdefault((s, t), []).append((c, sqltype(ty, ml, pr, sc), "yes" if nul else "no"))
    for s, t, iname, itype, ispk, ignore, ordn, c in keys:
        k = keymap.setdefault((s, t), {}).setdefault(iname, {"type": itype, "pk": bool(ispk), "ignore": bool(ignore), "cols": []})
        k["cols"].append(c)
    out = ["## Fabric SQL database `axioma-research`", "",
           "Source: `sys.*` catalog views. Row counts are approximate (`sys.partitions`).", ""]
    schema = None
    for s, t, rows, comp in tables:
        if s != schema:
            schema = s
            out += [f"### Schema `{s}`", ""]
        out.append(f"#### `{s}.{t}`")
        out.append("")
        idx = keymap.get((s, t), {})
        pk = next((v for v in idx.values() if v["pk"]), None)
        out.append(f"- Rows (approx): {int(rows or 0):,}; compression: {comp or 'NONE'}")
        out.append("- Primary key: " + (f"`({', '.join(pk['cols'])})`, {pk['type'].lower()}"
                                        + (", IGNORE_DUP_KEY = ON" if pk["ignore"] else "") if pk else "none (heap or no PK)"))
        others = [(n, v) for n, v in idx.items() if not v["pk"]]
        for n, v in others:
            out.append(f"- Index `{n}` ({v['type'].lower()}): `({', '.join(v['cols'])})`")
        out.append("")
        out += md_table(["column", "type", "nullable"], colmap.get((s, t), []))
        out.append("")
    return out


def questdb_section(base):
    def q(sql):
        url = base.rstrip("/") + "/exec?" + urllib.parse.urlencode({"query": sql})
        with urllib.request.urlopen(url, timeout=60) as r:
            d = json.loads(r.read())
        names = [c["name"] for c in d["columns"]]
        return [dict(zip(names, row)) for row in d["dataset"]]
    out = ["## QuestDB (local, short retention)", "", "Source: `tables()` and `table_columns()`.", ""]
    try:
        tabs = q("select * from tables() order by table_name")
    except Exception as e:  # noqa: BLE001
        return out + [f"_QuestDB unreachable at generation time: {type(e).__name__}._", ""]
    for t in tabs:
        name = t["table_name"]
        extra = [f"designated timestamp `{t.get('designatedTimestamp')}`", f"partition by {t.get('partitionBy')}"]
        for k in ("ttlValue", "ttlUnit"):
            if t.get(k) not in (None, 0, ""):
                extra.append(f"{k} {t[k]}")
        out += [f"### `{name}`", "", "- " + "; ".join(extra), ""]
        cols = q(f"select * from table_columns('{name}')")
        out += md_table(["column", "type", "indexed", "symbol capacity"],
                        [(c["column"], c["type"], c.get("indexed", ""), c.get("symbolCapacity", "")) for c in cols])
        out.append("")
    return out


def sqlite_section(path, name, purpose):
    out = [f"## SQLite `{name}`", "", purpose, ""]
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except Exception as e:  # noqa: BLE001
        return out + [f"_SQLite file not readable at generation time: {type(e).__name__}._", ""]
    try:
        tabs = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name")]
        for t in tabs:
            n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            info = con.execute(f'pragma table_info("{t}")').fetchall()
            pk = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
            out += [f"### `{t}`", "", f"- Rows: {n:,}; primary key: " + (f"`({', '.join(pk)})`" if pk else "none"), ""]
            out += md_table(["column", "type", "not null"], [(r[1], r[2], "yes" if r[3] else "no") for r in info])
            for ix in con.execute(f'pragma index_list("{t}")').fetchall():
                cols = [r[2] for r in con.execute(f'pragma index_info("{ix[1]}")').fetchall()]
                out.append(f"- Index `{ix[1]}`{' (unique)' if ix[2] else ''}: `({', '.join(cols)})`")
            out.append("")
    finally:
        con.close()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="docs/data-model/PHYSICAL_CATALOG.md")
    ap.add_argument("--questdb", default="http://127.0.0.1:9000")
    ap.add_argument("--sqlite", default="/root/axioma-analytics/webapp/data/axioma.db")
    a = ap.parse_args(argv)
    lines = ["# Physical catalog (generated)", "",
             f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC by `tools/datamodel/gen_physical.py`. "
             "Do not edit by hand; regenerate. The reading guide and the storage design are in `PHYSICAL.md`.", ""]
    for fn in (fabric_section, lambda: questdb_section(a.questdb),
               lambda: sqlite_section(a.sqlite, "axioma.db", "Record store of the web app and the flat export (`webapp/data/axioma.db`).")):
        try:
            lines += fn()
        except Exception as e:  # noqa: BLE001
            lines += [f"_Section failed: {type(e).__name__}: {str(e)[:200]}_", ""]
    with open(a.out, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"wrote {a.out} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
