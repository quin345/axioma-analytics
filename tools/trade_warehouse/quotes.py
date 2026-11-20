"""Reference quotes for the decomposition legs that need a quote at an arbitrary time.

KustoQuotes reads the order-book feed (Fabric KQL table agg_dom, one row per depth event; prices are
integers x 1e5) for the account / symbol a trade ran on, and answers "best bid / ask as of t" (the last
event at or before t). Whole UTC days are cached as parquet once complete, so a re-run costs nothing.

Note (verified 2026-11-20): the icmarketssc agg_dom rows for account 48664595 are written by the
ctrader-collector@ units with CTRADER_HOST="demo", i.e. the SAME demo account the bots trade on, not a
live account. The "feed basis" component therefore measures depth feed vs the bot's spot feed (and
clock / timing differences), not demo vs live pricing.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

log = logging.getLogger("trade_warehouse.quotes")
DAY_MS = 86_400_000
PRICE_SCALE = 1e5
ENV_FILE = Path("/root/axioma-analytics/.env")


def _kdt(ms: int) -> str:
    d = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return f"datetime({d.strftime('%Y-%m-%dT%H:%M:%S')}.{ms % 1000:03d}Z)"


def _env(path: Path) -> dict:
    vals = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip("\"'")
    vals.update({k: v for k, v in os.environ.items() if k.startswith(("KUSTO_", "AZURE_"))})
    return vals


class KustoQuotes:
    def __init__(self, cache_dir: Optional[Path] = None, env_file: Path = ENV_FILE, reader=None):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.env_file = env_file
        self._reader = reader          # callable(query) -> list of (ms, bid, ask); tests inject a fake
        self._mem: dict = {}
        self.failed: Optional[str] = None

    # ---- raw fetch ----
    def _client(self):
        if self._reader is not None:
            return self._reader
        env = _env(self.env_file)
        from azure.kusto.data import KustoClient, KustoConnectionStringBuilder
        if all(env.get(k) for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")):
            from azure.identity import ClientSecretCredential
            cred = ClientSecretCredential(env["AZURE_TENANT_ID"], env["AZURE_CLIENT_ID"], env["AZURE_CLIENT_SECRET"])
        else:
            from azure.identity import DefaultAzureCredential
            cred = DefaultAzureCredential()
        client = KustoClient(KustoConnectionStringBuilder.with_azure_token_credential(env["KUSTO_CLUSTER_URI"], cred))
        db, table = env["KUSTO_DATABASE"], env.get("KUSTO_TABLE") or "agg_dom"

        def run(query: str):
            q = query.replace("{TABLE}", table)
            res = client.execute(db, q).primary_results[0]
            return [tuple(r) for r in res]
        self._reader = run
        return run

    def _fetch(self, account: str, symbol_id: int, t0: int, t1: int) -> pd.DataFrame:
        q = (f"{{TABLE}} | where ctidTraderAccountId == '{int(account)}' and symbolId == '{int(symbol_id)}' "
             f"and timestamp >= {_kdt(t0)} and timestamp < {_kdt(t1)} "
             f"| project ms = datetime_diff('millisecond', timestamp, datetime(1970-01-01)), "
             f"seq = coalesce(eventSeq, 0), b = best_bid, a = best_ask | order by ms asc, seq asc")
        rows = self._client()(q)
        df = pd.DataFrame(rows, columns=["ms", "seq", "b", "a"])
        if df.empty:
            return pd.DataFrame({"ms": np.array([], dtype="int64"), "b": [], "a": []})
        df = df.dropna(subset=["b", "a"])
        df = df[(df["b"] > 0) & (df["a"] > 0)]
        return pd.DataFrame({"ms": df["ms"].astype("int64").to_numpy(), "b": df["b"].astype(float).to_numpy() / PRICE_SCALE,
                             "a": df["a"].astype(float).to_numpy() / PRICE_SCALE})

    def _day(self, account: str, symbol_id: int, day0: int) -> pd.DataFrame:
        key = (str(account), int(symbol_id), day0)
        if key in self._mem:
            return self._mem[key]
        complete = day0 + DAY_MS < time.time() * 1000 - 15 * 60_000
        path = None
        if self.cache_dir:
            path = self.cache_dir / f"aggdom_{account}_{symbol_id}_{datetime.fromtimestamp(day0 / 1000, timezone.utc):%Y%m%d}.parquet"
            if complete and path.is_file():
                df = pd.read_parquet(path)
                self._mem[key] = df
                return df
        # start 2 min early so the first timestamps of the day have a prior quote
        df = self._fetch(account, symbol_id, day0 - 120_000, day0 + DAY_MS)
        if path is not None and complete:
            path.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(path, index=False)
        self._mem[key] = df
        return df

    # ---- lookup ----
    def asof(self, account, symbol_id: int, ts_ms, max_age_ms: int = 30_000) -> pd.DataFrame:
        """For each t: bid, ask, mid, quote age (ms) as of t (last event at or before t); NaN when none
        within max_age_ms or the feed is unavailable."""
        ts = np.asarray(pd.Series(ts_ms, dtype="float64"))
        out = pd.DataFrame({"t": ts, "bid": np.nan, "ask": np.nan, "age_ms": np.nan})
        ok = np.isfinite(ts)
        if account is None or not ok.any() or self.failed:
            out["mid"] = np.nan
            return out
        days = sorted({int(t // DAY_MS * DAY_MS) for t in ts[ok]})
        try:
            frames = [self._day(str(int(account)), symbol_id, d) for d in days]
        except Exception as exc:                       # no credentials / network: journal-only legs
            self.failed = f"{type(exc).__name__}"
            log.warning("agg_dom quotes unavailable (%s); delay legs fall back to journal bars", self.failed)
            out["mid"] = np.nan
            return out
        q = pd.concat(frames, ignore_index=True).sort_values("ms", kind="stable") if frames else None
        if q is None or q.empty:
            out["mid"] = np.nan
            return out
        ms = q["ms"].to_numpy()
        idx = np.searchsorted(ms, ts[ok], side="right") - 1
        good = idx >= 0
        b = np.full(ok.sum(), np.nan)
        a = np.full(ok.sum(), np.nan)
        age = np.full(ok.sum(), np.nan)
        b[good] = q["b"].to_numpy()[idx[good]]
        a[good] = q["a"].to_numpy()[idx[good]]
        age[good] = ts[ok][good] - ms[idx[good]]
        stale = age > max_age_ms
        b[stale] = a[stale] = np.nan
        out.loc[ok, "bid"], out.loc[ok, "ask"], out.loc[ok, "age_ms"] = b, a, age
        out["mid"] = (out["bid"] + out["ask"]) / 2
        return out


class NoQuotes:
    """Journal-only mode: no reference feed."""
    failed = "disabled"

    def asof(self, account, symbol_id, ts_ms, max_age_ms: int = 30_000) -> pd.DataFrame:
        ts = np.asarray(pd.Series(ts_ms, dtype="float64"))
        return pd.DataFrame({"t": ts, "bid": np.nan, "ask": np.nan, "age_ms": np.nan, "mid": np.nan})


def path(quotes, account, symbol_id: int, t0: int, t1: int) -> pd.DataFrame:
    """All reference quotes (ms, b, a) in [t0, t1] (KustoQuotes only; empty otherwise)."""
    if not isinstance(quotes, KustoQuotes) or quotes.failed or account is None:
        return pd.DataFrame(columns=["ms", "b", "a"])
    days = range(int(t0 // DAY_MS * DAY_MS), int(t1 // DAY_MS * DAY_MS) + 1, DAY_MS)
    try:
        q = pd.concat([quotes._day(str(int(account)), symbol_id, d) for d in days], ignore_index=True)
    except Exception:
        return pd.DataFrame(columns=["ms", "b", "a"])
    return q[(q["ms"] >= t0) & (q["ms"] <= t1)]
