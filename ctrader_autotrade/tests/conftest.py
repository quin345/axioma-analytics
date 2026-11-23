import sys
import tomllib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from shipped import SHIPPED_DIR  # noqa: E402

SECRET_VALUES = {"clientID": "cid-SECRET-111", "clientSecret": "csec-SECRET-222",
                 "access_token": "tok-SECRET-333", "refresh_token": "ref-SECRET-444"}


@pytest.fixture
def make_env(tmp_path):
    def _make(**kw):
        vals = {**SECRET_VALUES, "ctidTradeAccountId": "12345", **kw}
        p = tmp_path / ".env"
        p.write_text("# test\n" + "".join(f'{k}="{v}"\n' for k, v in vals.items() if v is not None))
        return p
    return _make


@pytest.fixture
def make_toml(tmp_path):
    def _make(text=""):
        p = tmp_path / "config.toml"
        p.write_text(text)
        return p
    return _make


class _ShippedTomlWithoutExecution:
    """config.tomllib for the tests: the shipped config*.toml files carry [execution] account = "48664595" (the live
    account store). The tests drive them with their own tmp .env and fake transports, so that table is dropped from
    the shipped files only (tmp tomls are untouched); test_shipped_execution.py checks the table itself."""
    loads = staticmethod(tomllib.loads)
    TOMLDecodeError = tomllib.TOMLDecodeError

    @staticmethod
    def load(fh):
        data = tomllib.load(fh)
        p = Path(getattr(fh, "name", "")).resolve()
        if p.parent == SHIPPED_DIR and p.name.startswith("config"):
            data.pop("execution", None)
        return data


@pytest.fixture(autouse=True)
def _shipped_configs_without_execution(monkeypatch):
    from autotrade import config
    monkeypatch.setattr(config, "tomllib", _ShippedTomlWithoutExecution)
