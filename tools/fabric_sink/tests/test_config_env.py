from tools.fabric_sink import config


def test_permission_error_falls_back_to_environ(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("x=1")
    p.chmod(0)
    monkeypatch.setattr(config.Path, "read_text", lambda self: (_ for _ in ()).throw(PermissionError()))
    monkeypatch.setenv("FABRIC_SERVER", "h.example")
    monkeypatch.setenv("FABRIC_DATABASE", "db1")
    monkeypatch.setenv("AZURE_CLIENT_ID", "cid")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "sec")
    monkeypatch.delenv(config.CONN_KEY, raising=False)
    c = config.load_config(p)
    assert (c.server, c.database, c.client_id) == ("h.example", "db1", "cid")
