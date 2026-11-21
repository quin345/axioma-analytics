"""Read-only Kusto (Eventhouse dom_ctrader) access for the P5 tools (check_p5, the agg_dom history loader).

Settings come from the repo .env, parsed in-process and never exported or logged (section 7):
KUSTO_CLUSTER_URI, KUSTO_DATABASE, KUSTO_TABLE (default agg_dom), AZURE_TENANT_ID / AZURE_CLIENT_ID /
AZURE_CLIENT_SECRET (service principal; DefaultAzureCredential otherwise). Variables already in the
process environment win over the file (tests, one-off overrides).
"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ENV = Path("/root/axioma-analytics/.env")


def parse_env(text):
    out = dict()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


def settings(env_path=REPO_ENV):
    p = Path(env_path)
    env = parse_env(p.read_text()) if p.is_file() else dict()
    env.update((k, v) for k, v in os.environ.items() if k.startswith(("KUSTO_", "AZURE_")))
    missing = [k for k in ("KUSTO_CLUSTER_URI", "KUSTO_DATABASE") if not env.get(k)]
    if missing:
        raise RuntimeError("missing Kusto settings: " + ", ".join(missing))
    env.setdefault("KUSTO_TABLE", "agg_dom")
    return env


def kdt(us):
    """Microseconds since the epoch -> a KQL datetime literal (UTC)."""
    d = datetime.fromtimestamp(us // 1_000_000, tz=timezone.utc).replace(microsecond=us % 1_000_000)
    return "datetime(" + d.strftime("%Y-%m-%dT%H:%M:%S.%fZ") + ")"


class Kql:
    """Thin client: query(kql) -> list of dicts (column name -> value). `table` is KUSTO_TABLE."""

    def __init__(self, env_path=REPO_ENV, runner=None):
        self._runner = runner
        self.table = "agg_dom"
        if runner is None:
            env = settings(env_path)
            self.table, self.database = env["KUSTO_TABLE"], env["KUSTO_DATABASE"]
            from azure.kusto.data import ClientRequestProperties, KustoClient, KustoConnectionStringBuilder
            if all(env.get(k) for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")):
                from azure.identity import ClientSecretCredential
                cred = ClientSecretCredential(env["AZURE_TENANT_ID"], env["AZURE_CLIENT_ID"],
                                              env["AZURE_CLIENT_SECRET"])
            else:
                from azure.identity import DefaultAzureCredential
                cred = DefaultAzureCredential()
            self._client = KustoClient(KustoConnectionStringBuilder.with_azure_token_credential(
                env["KUSTO_CLUSTER_URI"], cred))
            self._props = ClientRequestProperties
        if not self.table.replace("_", "").isalnum():
            raise RuntimeError("KUSTO_TABLE must be a plain identifier")

    def query(self, kql, timeout_s=None):
        q = kql.replace("{TABLE}", self.table)
        if self._runner is not None:
            return self._runner(q)
        props = None
        if timeout_s:
            props = self._props()
            props.set_option("servertimeout", timedelta(seconds=timeout_s))
        res = self._client.execute(self.database, q, props).primary_results[0]
        cols = [c.column_name for c in res.columns]
        return [dict(zip(cols, row)) for row in res]
