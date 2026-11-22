"""Read helper for the Fabric SQL database `axioma-research` (data-platform P7c).

Research loaders (leadlag.questdb, leadlag.kusto, binance_wide.ctick, binance_wide.live,
binance1m) read the local QuestDB for the last hours and Fabric for everything older. QuestDB
becomes a 48 h buffer in P9 (TTL 47 h), so `source="auto"` sends any window that starts more than
AUTO_FABRIC_AGE (44 h) ago to Fabric.

    source = "questdb" | "fabric" | "auto"      (default: env AXIOMA_RESEARCH_SOURCE, else "auto")

`read_window(sql_template, start, end, chunk="1D")` runs the template once per chunk with the
literals {t0} / {t1} (UTC, datetime2(6) text) filled in, returns one pandas DataFrame, retries
transient errors (tools.fabric_sink.db.retry), and caches every chunk that lies entirely older
than CACHE_MIN_AGE as a parquet file keyed by sha256(query text). Fresh chunks are never cached
(late rows still land there). Read-only: only SELECTs are issued. Connection settings come from
tools.fabric_sink.config (the repo .env, never printed). One shared connection, guarded by a lock,
so a research process holds at most one Fabric connection.
"""
import hashlib
import os
import pathlib
import re
import sys
import threading

import pandas as pd

RESEARCH_DIR = pathlib.Path(__file__).resolve().parents[1]
REPO_DIR = RESEARCH_DIR.parent
CACHE_DIR = pathlib.Path(os.environ.get("FABRIC_CACHE", "").strip() or RESEARCH_DIR / "output" / "fabric_cache")

# older than this: Fabric first. QuestDB keeps 48 h (dataplane.p9.QDB_RETENTION_HOURS, TTL 47 h); research does not
# import dataplane, so this is a copy with 3 h of slack (a partition may be dropped while a chunk is read);
# dataplane/tests/test_p9.py and check_p9 (readers) keep it <= p9.KEEP_H.
AUTO_FABRIC_AGE = pd.Timedelta(hours=44)
CACHE_MIN_AGE = pd.Timedelta(hours=48)       # only chunks that ended this long ago are cached
SOURCES = ("questdb", "fabric", "auto")
EPOCH_SQL = "'1970-01-01'"

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
_SYMBOL = re.compile(r"^[A-Za-z0-9_.-]+$")

_lock = threading.RLock()
_db = None
_exists = {}
stats = {"fabric_chunks": 0, "cache_hits": 0, "questdb_chunks": 0, "fallbacks": 0}


# --- source switch ----------------------------------------------------------------------------

def default_source():
    s = os.environ.get("AXIOMA_RESEARCH_SOURCE", "").strip().lower() or "auto"
    if s not in SOURCES:
        raise ValueError(f"AXIOMA_RESEARCH_SOURCE={s!r}: expected one of {SOURCES}")
    return s


def check_source(source):
    source = source or default_source()
    if source not in SOURCES:
        raise ValueError(f"source={source!r}: expected one of {SOURCES}")
    return source


def _utc_now():
    return pd.Timestamp.now(tz="UTC").tz_localize(None)


def route(source, start, now=None):
    """'fabric' or 'questdb' for a window starting at `start` (naive UTC)."""
    source = check_source(source)
    if source != "auto":
        return source
    now = now if now is not None else _utc_now()
    return "fabric" if pd.Timestamp(start) < now - AUTO_FABRIC_AGE else "questdb"


def other(src):
    return "questdb" if src == "fabric" else "fabric"


# --- SQL literal helpers ------------------------------------------------------------------------

def ts_literal(t):
    """UTC timestamp -> `CAST('YYYY-MM-DD HH:MM:SS.ffffff' AS datetime2(6))`."""
    t = pd.Timestamp(t)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return f"CAST('{t.strftime('%Y-%m-%d %H:%M:%S.%f')}' AS datetime2(6))"


def us(col):
    """int64 microseconds since the epoch of a datetime2 column (QuestDB `cast(ts as long)`)."""
    return f"DATEDIFF_BIG(microsecond, {EPOCH_SQL}, {col})"


def ident(name):
    if not _IDENT.match(name):
        raise ValueError(f"unsafe SQL identifier {name!r}")
    return name


def symbol_literal(sym):
    if not _SYMBOL.match(str(sym)):
        raise ValueError(f"unsafe symbol {sym!r}")
    return f"'{sym}'"


# --- connection + reading ---------------------------------------------------------------------

def _root():
    if str(REPO_DIR) not in sys.path:
        sys.path.insert(0, str(REPO_DIR))


def connection():
    """The shared Fabric connection (tools.fabric_sink.db.Fabric), opened on first use."""
    global _db
    with _lock:
        if _db is None:
            _root()
            from tools.fabric_sink.config import load_config
            from tools.fabric_sink.db import Fabric
            _db = Fabric(load_config(), log=lambda *a: print(*a, file=sys.stderr))
        return _db


def close():
    global _db
    with _lock:
        if _db is not None:
            _db.close()
            _db = None


def query_arrow(sql):
    """Run one SELECT and return a pyarrow Table (retried on transient errors, reconnects)."""
    _root()
    from tools.fabric_sink.db import retry

    def go():
        db = connection()
        cur = db.conn.cursor()
        try:
            cur.execute(sql)
            return cur.arrow()
        except Exception:
            try:
                db.conn.execute("SELECT 1")
            except Exception:           # noqa: BLE001
                db.connect()
            raise
        finally:
            try:
                cur.close()
            except Exception:           # noqa: BLE001
                pass
    with _lock:
        return retry(go, what=sql[:60].replace("\n", " "), log=lambda *a: print(*a, file=sys.stderr))


def query(sql):
    """Run one SELECT and return a pandas DataFrame."""
    return query_arrow(sql).to_pandas()


def table_exists(qualified):
    """True if schema.table exists in Fabric (cached per process)."""
    if qualified not in _exists:
        sch, _, name = qualified.partition(".")
        r = query_arrow("SELECT COUNT(*) n FROM INFORMATION_SCHEMA.TABLES "
                        f"WHERE TABLE_SCHEMA = '{ident(sch)}' AND TABLE_NAME = '{ident(name)}'")
        _exists[qualified] = bool(r.column(0)[0].as_py())
    return _exists[qualified]


def cache_path(sql):
    return CACHE_DIR / (hashlib.sha256(sql.encode()).hexdigest()[:40] + ".parquet")


def read_chunk(sql, t1=None, cache=True, now=None):
    """One query -> DataFrame, through the parquet cache when the chunk (ending at t1) is old."""
    now = now if now is not None else _utc_now()
    cacheable = cache and t1 is not None and pd.Timestamp(t1) <= now - CACHE_MIN_AGE
    p = cache_path(sql)
    if cacheable and p.exists():
        stats["cache_hits"] += 1
        return pd.read_parquet(p)
    stats["fabric_chunks"] += 1
    df = query(sql)
    if cacheable:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".tmp{os.getpid()}")
        df.to_parquet(tmp, index=False)
        tmp.replace(p)
    return df


def read_window(template, start, end, chunk="1D", cache=True):
    """Run `template` per `chunk` between start and end (end exclusive, UTC); concatenate.

    The template holds the literals {t0} and {t1} (ts_literal() output). Result rows keep the
    template's ORDER BY within a chunk; chunks are consecutive so the concatenation is ordered too.
    """
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    parts = []
    for a in pd.date_range(start, end, freq=chunk, inclusive="left"):
        b = min(a + pd.Timedelta(chunk), end)
        d = read_chunk(template.format(t0=ts_literal(a), t1=ts_literal(b)), t1=b, cache=cache)
        if len(d):
            parts.append(d)
    if not parts:
        return query(template.format(t0=ts_literal(start), t1=ts_literal(start)))   # typed empty frame
    return pd.concat(parts, ignore_index=True)


def iso_us(t):
    """datetime -> QuestDB-style ISO text with microseconds and Z."""
    if t is None or pd.isna(t):
        return None
    return pd.Timestamp(t).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sorted_equal(a, b, keys=None):
    """(ok, detail): exact equality of two DataFrames after a stable sort on `keys` (default all
    columns, in order). dtypes must match; NaN equals NaN."""
    if list(a.columns) != list(b.columns):
        return False, f"columns differ: {list(a.columns)} vs {list(b.columns)}"
    if len(a) != len(b):
        return False, f"row counts differ: {len(a)} vs {len(b)}"
    keys = keys or list(a.columns)
    x = a.sort_values(keys, kind="stable").reset_index(drop=True)
    y = b.sort_values(keys, kind="stable").reset_index(drop=True)
    for c in a.columns:
        if x[c].dtype != y[c].dtype:
            return False, f"dtype of {c}: {x[c].dtype} vs {y[c].dtype}"
        eq = (x[c] == y[c]) | (x[c].isna() & y[c].isna())
        if not bool(eq.all()):
            i = int(eq.to_numpy().argmin())
            return False, f"column {c} differs at sorted row {i}: {x[c].iloc[i]!r} vs {y[c].iloc[i]!r}"
    return True, f"{len(a)} rows identical"
