"""Connection settings from the repo .env, parsed here (never exported to the process environment).

Secrets never appear in repr/str/logs: `FabricConfig.secret` is hidden from repr and `redacted()` is
the only string form that is ever printed.
"""
from __future__ import annotations

import dataclasses
import os
import re
from pathlib import Path

REPO_ENV = Path("/root/axioma-analytics/.env")
CONN_KEY = "ADONET-connection-string"


class ConfigError(RuntimeError):
    pass


def parse_env(text: str) -> dict:
    """KEY=VALUE lines (optional `export `, optional single/double quotes); # comments and blanks skipped.
    Only the first '=' splits, so values may contain '=' (ADO.NET strings do)."""
    out = {}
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


def parse_adonet(s: str) -> dict:
    """`Key=Value;Key=Value` -> dict with lower-cased keys (ADO.NET keys are case-insensitive)."""
    out = {}
    for part in s.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def server_host(data_source: str) -> str:
    """`tcp:host,1433` / `host,1433` -> host (the port is added back by the ODBC string)."""
    ds = re.sub(r"^(tcp:)", "", data_source.strip(), flags=re.I)
    return ds.split(",")[0].strip()


@dataclasses.dataclass(frozen=True)
class FabricConfig:
    server: str
    database: str
    client_id: str
    secret: str = dataclasses.field(repr=False)
    tenant_id: str = ""

    def connection_string(self) -> str:
        """ODBC string for mssql-python. Contains the secret: pass it to the driver, never log it."""
        return (f"Server={self.server},1433;Database={self.database};Encrypt=yes;TrustServerCertificate=no;"
                f"Authentication=ActiveDirectoryServicePrincipal;UID={self.client_id};PWD={self.secret}")

    def token_connection_string(self) -> str:
        """ODBC string for an access-token sign-in: no Authentication, UID or PWD, so no secret in it."""
        return f"Server={self.server},1433;Database={self.database};Encrypt=yes;TrustServerCertificate=no"

    def redacted(self) -> str:
        return f"{self.server} / {self.database} (service principal {self.client_id[:8]}..., secret hidden)"

    __str__ = redacted


def load_config(env_path: Path | str = REPO_ENV) -> FabricConfig:
    try:
        env = parse_env(Path(env_path).read_text())
    except (PermissionError, FileNotFoundError):
        # unprivileged runs (e.g. export_flat as user axioma): cron exports .env into the process
        # environment, but the hyphenated ADONET key cannot be exported -> FABRIC_SERVER / FABRIC_DATABASE.
        # No .env at all (the Vercel deployment): the same environment variables, set in the Vercel project.
        env = dict(os.environ)
    raw = env.get(CONN_KEY) or os.environ.get(CONN_KEY, "")
    if raw:
        cs = parse_adonet(raw)
        server = server_host(cs.get("data source", ""))
        db = cs.get("initial catalog") or cs.get("database", "")
    else:
        server, db = env.get("FABRIC_SERVER", ""), env.get("FABRIC_DATABASE", "")
        if not server and not db:
            raise ConfigError(f"{CONN_KEY} missing from {env_path} (and no FABRIC_SERVER/FABRIC_DATABASE)")
    if not server or not db:
        raise ConfigError("connection string has no Data Source / Initial Catalog")
    missing = [k for k in ("AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET") if not env.get(k)]
    if missing:
        raise ConfigError(f"missing in .env: {', '.join(missing)}")
    return FabricConfig(server=server, database=db, client_id=env["AZURE_CLIENT_ID"],
                        secret=env["AZURE_CLIENT_SECRET"], tenant_id=env.get("AZURE_TENANT_ID", ""))


def connect(conf: FabricConfig, **kwargs):
    """One mssql-python connection to Fabric SQL.

    With a tenant id the Entra token comes from azure-identity (pure Python) and reaches the driver as an
    access token, so the ODBC driver never runs its own sign-in (on Vercel that would need system libraries
    the runtime may lack). Without one the driver signs in itself (ActiveDirectoryServicePrincipal)."""
    import mssql_python
    if conf.tenant_id:
        from azure.identity import ClientSecretCredential
        credential = ClientSecretCredential(conf.tenant_id, conf.client_id, conf.secret)
        return mssql_python.connect(conf.token_connection_string(), token_provider=credential, **kwargs)
    return mssql_python.connect(conf.connection_string(), **kwargs)
