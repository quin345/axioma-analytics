"""Type mapping (QuestDB / SQLite / Arrow -> T-SQL) and DDL generation. Pure functions, no I/O."""
from __future__ import annotations

import dataclasses
import re

import pyarrow as pa

SCHEMAS = ("market", "trading", "bars", "archive", "meta")

# QuestDB type -> (arrow type used when parsing the CSV export, T-SQL type)
QDB_TYPES = {
    "TIMESTAMP": (pa.timestamp("us", tz="UTC"), "datetime2(6)"),
    "LONG": (pa.int64(), "bigint"),
    "INT": (pa.int32(), "int"),
    "SHORT": (pa.int16(), "smallint"),
    "BYTE": (pa.int8(), "smallint"),
    "DOUBLE": (pa.float64(), "float"),
    "FLOAT": (pa.float32(), "real"),
    "BOOLEAN": (pa.bool_(), "bit"),
}
QDB_TEXT = ("SYMBOL", "STRING", "VARCHAR", "CHAR")


@dataclasses.dataclass(frozen=True)
class Col:
    name: str
    qtype: str                 # QuestDB type name (or a synthetic one: TIMESTAMP, DOUBLE, ...)
    max_len: int = 0           # observed max length (text columns)
    unicode: bool = False      # needs nvarchar
    nullable: bool = True

    @property
    def is_text(self) -> bool:
        return self.qtype in QDB_TEXT

    def sql_type(self) -> str:
        if self.is_text:
            # free-text/id columns (not SYMBOLs) get a 128-char floor: ids grow (a 70-char client_order_id
            # showed up after the first sizing), the tables that have them are small
            return text_type(self.max_len if self.qtype == "SYMBOL" else max(self.max_len, 128), self.unicode)
        return QDB_TYPES[self.qtype][1]

    def arrow_type(self):
        return pa.string() if self.is_text else QDB_TYPES[self.qtype][0]


def text_type(max_len: int, unicode: bool = False) -> str:
    """varchar(n) with headroom (>= 2x the observed max, at least 32) rounded up to a tidy size;
    varchar(max) beyond 4000 chars. nvarchar only when the data holds non-ASCII text."""
    base = "nvarchar" if unicode else "varchar"
    want = max(32, max_len * 2)
    for n in (32, 64, 128, 256, 512, 1024, 2048, 4000):
        if want <= n:
            return f"{base}({n})"
    return f"{base}(max)"


def qident(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def qname(schema: str, table: str) -> str:
    return f"{qident(schema)}.{qident(table)}"


_SAFE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_ident(name: str) -> str:
    if not _SAFE.match(name):
        raise ValueError(f"unsafe identifier {name!r}")
    return name


def create_table_sql(schema: str, table: str, cols: list[Col], pk: tuple | list | None = None,
                     pk_name: str | None = None) -> str:
    """CREATE TABLE guarded by IF OBJECT_ID (T-SQL has no IF NOT EXISTS for CREATE TABLE).

    Mirroring rule D3: Fabric mirrors rowstore tables with a PRIMARY KEY and heaps to OneLake, never
    clustered-columnstore tables. So: PK clustered rowstore (PAGE compression, IGNORE_DUP_KEY = ON so a
    replayed slice cannot fail on duplicates) when `pk` is given, else a PAGE-compressed heap."""
    check_ident(schema), check_ident(table)
    pk = list(pk or [])
    names = {c.name for c in cols}
    missing = [k for k in pk if k not in names]
    if missing:
        raise ValueError(f"pk columns not in table: {missing}")
    lines = [f"{qident(check_ident(c.name))} {c.sql_type()}{' NOT NULL' if (not c.nullable or c.name in pk) else ''}"
             for c in cols]
    if pk:
        cname = pk_name or f"pk_{table}"
        lines.append(f"CONSTRAINT {qident(check_ident(cname))} PRIMARY KEY CLUSTERED "
                     f"({', '.join(qident(k) for k in pk)}) WITH (IGNORE_DUP_KEY = ON)")
    body = ",\n  ".join(lines)
    return (f"IF OBJECT_ID(N'{schema}.{table}', N'U') IS NULL\n"
            f"CREATE TABLE {qname(schema, table)} (\n  {body}\n) WITH (DATA_COMPRESSION = PAGE)")


def create_schemas_sql() -> list[str]:
    return [f"IF SCHEMA_ID(N'{s}') IS NULL EXEC(N'CREATE SCHEMA {s} AUTHORIZATION dbo')" for s in SCHEMAS]


def arrow_schema(cols: list[Col]) -> pa.Schema:
    return pa.schema([(c.name, c.arrow_type()) for c in cols])
