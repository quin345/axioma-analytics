"""XAUUSD CFD quotes from Kusto `agg_dom`, cached as one parquet file per (broker, symbol, UTC day).

Columns returned (one row per depth event):
    t_us   int64  broker spot-event time stamp (ms precision), the PRIMARY event clock
    it_us  int64  Kusto ingestion_time(): an independent, coarse (batched) second clock
    seq    int64  eventSeq
    bid, ask float  best bid / ask in price units (agg_dom stores them x1e5)

About the clock. `timestamp` is the broker's spot-event time (`ProtoOASpotEvent.timestamp`)
stamped onto every depth event, so a depth event that arrives between two spot events
carries the previous spot time: stamps can repeat while the price changes. ingestion_time()
is assigned by Kusto when the batch lands: its lag behind `timestamp` is ~0.75 s median,
~2 s p99, with hour-long outliers (backlogs/replays). It is too coarse to time sub-second
lead-lag but it bounds clock offsets and flags frozen stamps; see prep.py.

Today's partial day is never cached (it is re-pulled on each run).

Source switch (`source="questdb" | "fabric" | "auto"`, default env AXIOMA_RESEARCH_SOURCE or auto):
Fabric holds the parquet days of this cache as `archive.kusto_agg_dom_<broker>_<symbolId>` (ts ->
t_us, ingest_ts -> it_us, seq, bid, ask). auto = the local parquet cache first (unchanged), then
Fabric for a day that ended more than 20 h ago and has rows there, then Kusto (the live
Eventhouse stays the source for days Fabric does not hold). "fabric" reads only Fabric (no
local cache, nothing written); "questdb" is accepted as the legacy path (cache, then Kusto): the
quotes never lived in QuestDB, the name only keeps the switch shared with the other loaders.
"""
import datetime as dt
import os

import pandas as pd

from common import fabric as F

from .paths import CACHE_DIR, read_env

STREAMS = {"acgmarkets": "136", "icmarketssc": "41"}   # XAUUSD symbolId per broker

_QUERY = """
set notruncation;
agg_dom
| where broker == '{broker}' and symbolId == '{symbol}'
| where timestamp >= datetime({t0}) and timestamp < datetime({t1})
| project t_us = datetime_diff('microsecond', timestamp, datetime(1970-01-01)),
          it_us = datetime_diff('microsecond', ingestion_time(), datetime(1970-01-01)),
          seq = eventSeq, bid = best_bid / 1e5, ask = best_ask / 1e5
"""

_client = None


def client():
    """A KustoClient authenticated with the service principal in .env (DefaultAzureCredential)."""
    global _client
    if _client is None:
        env = read_env()
        for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
            if env.get(k) and not os.environ.get(k):
                os.environ[k] = env[k]
        from azure.identity import DefaultAzureCredential
        from azure.kusto.data import KustoClient, KustoConnectionStringBuilder
        kcsb = KustoConnectionStringBuilder.with_azure_token_credential(
            env["KUSTO_CLUSTER_URI"], DefaultAzureCredential())
        _client = (KustoClient(kcsb), env["KUSTO_DATABASE"])
    return _client


def query(kql, attempts=4):
    """Run a query; transient service errors (5xx, dropped connections) are retried with backoff."""
    import time
    from azure.kusto.data.helpers import dataframe_from_result_table
    c, db = client()
    for i in range(attempts):
        try:
            return dataframe_from_result_table(c.execute(db, kql).primary_results[0])
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(5 * 2 ** i)


def _pull(broker, symbol, t0, t1, chunk_hours=6):
    parts = []
    t = t0
    while t < t1:
        u = min(t + dt.timedelta(hours=chunk_hours), t1)
        df = query(_QUERY.format(broker=broker, symbol=symbol,
                                 t0=t.strftime("%Y-%m-%dT%H:%M:%S"), t1=u.strftime("%Y-%m-%dT%H:%M:%S")))
        if len(df):
            parts.append(df)
        t = u
    if not parts:
        return pd.DataFrame({"t_us": pd.Series(dtype="int64"), "it_us": pd.Series(dtype="int64"),
                             "seq": pd.Series(dtype="int64"), "bid": pd.Series(dtype="float64"),
                             "ask": pd.Series(dtype="float64")})
    df = pd.concat(parts, ignore_index=True)
    for c in ("t_us", "it_us", "seq"):
        df[c] = df[c].astype("int64")
    for c in ("bid", "ask"):
        df[c] = df[c].astype("float64")
    return df.sort_values(["t_us", "seq"], kind="stable").reset_index(drop=True)


def _fabric_day(broker, symbol, t0, t1):
    """One day from Fabric archive.kusto_agg_dom_*; None if there is no such table or no rows."""
    table = F.ident(f"archive.kusto_agg_dom_{broker}_{symbol}")
    if not F.table_exists(table):
        return None
    sql = (f"SELECT {F.us('ts')} t_us, {F.us('ingest_ts')} it_us, seq, bid, ask FROM {table} "
           f"WHERE ts >= {F.ts_literal(t0)} AND ts < {F.ts_literal(t1)} ORDER BY ts, seq, ingest_ts")
    df = F.read_chunk(sql, t1=t1)
    if not len(df):
        return None
    for c in ("t_us", "it_us", "seq"):
        df[c] = df[c].astype("int64")
    for c in ("bid", "ask"):
        df[c] = df[c].astype("float64")
    return df


def load_cfd_day(broker, day, symbol=None, refresh=False, source=None):
    """One UTC day of quotes for `broker` (str date or date)."""
    source = F.check_source(source)
    symbol = symbol or STREAMS[broker]
    day = pd.Timestamp(day).date()
    t0 = dt.datetime.combine(day, dt.time())
    t1 = t0 + dt.timedelta(days=1)
    today = dt.datetime.now(dt.timezone.utc).date()
    path = CACHE_DIR / "kusto" / f"{broker}_{symbol}_{day.isoformat()}.parquet"
    if source == "fabric":
        df = _fabric_day(broker, symbol, t0, t1)
        return df if df is not None else _pull(broker, symbol, t0, t0)     # typed empty frame
    if path.exists() and not refresh and day < today:
        return pd.read_parquet(path)
    if source == "auto" and F.route(source, t0) == "fabric" and day < today:
        try:
            df = _fabric_day(broker, symbol, t0, t1)
        except Exception:       # Fabric unreachable: fall through to Kusto
            df = None
        if df is not None:
            return df
    df = _pull(broker, symbol, t0, t1)
    if day < today:
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(path, index=False)
    return df


def load_cfd(broker, start, end, symbol=None, source=None):
    """Days start..end inclusive, concatenated; rows stamped before 2000 (1970 junk) dropped."""
    days = pd.date_range(start, end, freq="D")
    df = pd.concat([load_cfd_day(broker, d, symbol, source=source) for d in days], ignore_index=True)
    return df[df["t_us"] > 946684800_000000].reset_index(drop=True)
