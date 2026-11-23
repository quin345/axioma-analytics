"""Every shipped config*.toml takes its token pair from the account store (DEMO account 48664595)."""
import json
import tomllib
from pathlib import Path

import pytest

from autotrade import config
from autotrade.config import load
from shipped import SHIPPED_DIR

SHIPPED = sorted(SHIPPED_DIR.glob("config*.toml"))


def test_shipped_configs_found():
    assert len(SHIPPED) >= 7


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.name)
def test_shipped_config_has_the_execution_account(path, make_env, tmp_path):
    with open(path, "rb") as fh:
        assert tomllib.load(fh)["execution"] == {"account": "48664595"}
    d = tmp_path / "tok" / "accounts"
    d.mkdir(parents=True)
    (d / "48664595.json").write_text(json.dumps({
        "accessToken": "file-acc", "refreshToken": "file-ref", "expiresIn": 1, "obtained_at_epoch": 1,
        "account_id": "48664595", "is_live": False}))
    copy = tmp_path / path.name                      # tmp copy: the autouse shim only strips the shipped fixtures
    copy.write_text(path.read_text())
    # the .env carries no tokens or account: the pair and the account come from the store
    s = load(make_env(access_token=None, refresh_token=None, ctidTradeAccountId=None), copy,
             overrides={"execution": {"token_dir": str(tmp_path / "tok")}})
    assert s.secrets.account_id == 48664595 and s.secrets.access_token == "file-acc"
