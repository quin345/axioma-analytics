import pytest

from tools.fabric_sink.config import ConfigError, load_config, parse_adonet, parse_env, server_host

ENV = """# comment
AZURE_CLIENT_ID=11111111-2222-3333-4444-555555555555
AZURE_CLIENT_SECRET='s3cr3t~value=with=equals'
AZURE_TENANT_ID="tenant-guid"
export OTHER=1
ADONET-connection-string=Data Source=srv123.database.fabric.microsoft.com,1433;Initial Catalog=axioma-research-65ad;Authentication=Active Directory Interactive;Encrypt=True
EMPTY=
"""


def write(tmp_path, text=ENV):
    p = tmp_path / ".env"
    p.write_text(text)
    return p


def test_parse_env_quotes_and_equals():
    e = parse_env(ENV)
    assert e["AZURE_CLIENT_SECRET"] == "s3cr3t~value=with=equals"
    assert e["AZURE_TENANT_ID"] == "tenant-guid"
    assert e["OTHER"] == "1"
    assert e["ADONET-connection-string"].startswith("Data Source=srv123")
    assert e["EMPTY"] == ""


def test_parse_adonet_case_insensitive():
    c = parse_adonet("Data Source=tcp:h.example,1433; Initial Catalog = db1 ;AUTHENTICATION=x")
    assert c["data source"] == "tcp:h.example,1433" and c["initial catalog"] == "db1"
    assert server_host(c["data source"]) == "h.example"
    assert server_host("h2.example") == "h2.example"


def test_load_config(tmp_path):
    cfg = load_config(write(tmp_path))
    assert cfg.server == "srv123.database.fabric.microsoft.com"
    assert cfg.database == "axioma-research-65ad"
    assert cfg.client_id.startswith("11111111")
    cs = cfg.connection_string()
    assert "Authentication=ActiveDirectoryServicePrincipal" in cs and "Encrypt=yes" in cs
    assert "Server=srv123.database.fabric.microsoft.com,1433" in cs


def test_secret_never_in_repr_or_str(tmp_path):
    cfg = load_config(write(tmp_path))
    for text in (repr(cfg), str(cfg), cfg.redacted(), f"{cfg}", f"{cfg!r}", str(cfg.__dict__.keys())):
        assert "s3cr3t" not in text
    assert "11111111-2222" not in cfg.redacted()          # only a client-id prefix is shown


def test_missing_pieces(tmp_path):
    with pytest.raises(ConfigError, match="connection-string"):
        load_config(write(tmp_path, "AZURE_CLIENT_ID=a\nAZURE_CLIENT_SECRET=b\n"))
    with pytest.raises(ConfigError, match="AZURE_CLIENT_SECRET"):
        load_config(write(tmp_path, ENV.replace("AZURE_CLIENT_SECRET='s3cr3t~value=with=equals'", "")))
    with pytest.raises(ConfigError, match="Initial Catalog"):
        load_config(write(tmp_path, ENV.replace("Initial Catalog=axioma-research-65ad;", "")))


def test_error_messages_carry_no_secret(tmp_path):
    try:
        load_config(write(tmp_path, ENV.replace("Initial Catalog=axioma-research-65ad;", "")))
    except ConfigError as e:
        assert "s3cr3t" not in str(e)


def test_token_connection_string_has_no_secret(tmp_path):
    cfg = load_config(write(tmp_path))
    cs = cfg.token_connection_string()
    assert cs.startswith("Server=srv123.database.fabric.microsoft.com,1433;Database=axioma-research-65ad;")
    assert "Encrypt=yes" in cs
    for word in ("Authentication", "UID", "PWD", "s3cr3t"):
        assert word not in cs


def test_connect_uses_token_with_tenant(tmp_path, monkeypatch):
    import sys
    import types

    from tools.fabric_sink import config as fabric_config

    calls = []
    fake_sql = types.SimpleNamespace(connect=lambda cs, **kw: calls.append((cs, kw)) or "conn")
    made = []

    class FakeCredential:
        def __init__(self, tenant, client, secret):
            made.append((tenant, client, secret))

    monkeypatch.setitem(sys.modules, "mssql_python", fake_sql)
    monkeypatch.setitem(sys.modules, "azure.identity", types.SimpleNamespace(ClientSecretCredential=FakeCredential))
    cfg = load_config(write(tmp_path))
    assert fabric_config.connect(cfg, autocommit=True) == "conn"
    cs, kw = calls[0]
    assert "PWD" not in cs and isinstance(kw["token_provider"], FakeCredential) and kw["autocommit"] is True
    assert made == [("tenant-guid", "11111111-2222-3333-4444-555555555555", "s3cr3t~value=with=equals")]

    calls.clear()
    no_tenant = load_config(write(tmp_path, ENV.replace('AZURE_TENANT_ID="tenant-guid"\n', "")))
    fabric_config.connect(no_tenant, autocommit=True)
    cs, kw = calls[0]
    assert "Authentication=ActiveDirectoryServicePrincipal" in cs and "token_provider" not in kw
