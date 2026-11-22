"""[execution] account: account id and tokens from the per-account token store (account_store.py)."""
import json
import os
import stat

import pytest

from autotrade import config
from autotrade.account_store import AccountStore
from autotrade.clock import TestClock
from autotrade.config import ConfigError, load
from autotrade.session import Session
from ctrader_open_api.messages import OpenApiMessages_pb2 as oa
from fake_transport import FakeTransport, error_res, install_happy

ACCT = 12345      # = fake_transport.ACCOUNT_ID (the handshake fakes list this account)
FILE_A, FILE_R = "file-acc-SECRET-555", "file-ref-SECRET-666"


def write_account(token_dir, account=ACCT, is_live=False, access=FILE_A, refresh=FILE_R):
    d = token_dir / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{account}.json"
    rec = {"accessToken": access, "refreshToken": refresh, "expiresIn": 2628000, "obtained_at_epoch": 1_700_000_000,
           "account_id": account, "is_live": is_live, "broker": "Demo Broker", "trader_login": 1}
    p.write_text(json.dumps(rec))
    os.chmod(p, 0o600)
    return p


def exec_toml(make_toml, token_dir, account=ACCT):
    return make_toml(f'[execution]\naccount = "{account}"\ntoken_dir = "{token_dir}"\n')


# ---- config ----

def test_default_without_execution_is_unchanged(make_env, make_toml):
    st = load(make_env(), make_toml())
    assert st.execution_account is None and st.account_store() is None
    assert st.secrets.account_id == 12345 and st.secrets.access_token == "tok-SECRET-333"


def test_execution_account_read_from_the_account_file(make_env, make_toml, tmp_path):
    write_account(tmp_path / "tok", account=777)
    # the .env account is ignored (even absent); clientID/clientSecret still come from .env
    st = load(make_env(ctidTradeAccountId=None, access_token=None, refresh_token=None),
              exec_toml(make_toml, tmp_path / "tok", account=777))
    assert st.execution_account == "777" and st.secrets.account_id == 777
    assert st.secrets.access_token == FILE_A and st.secrets.refresh_token == FILE_R
    assert st.secrets.client_id == "cid-SECRET-111" and st.host == config.DEMO_HOST
    assert FILE_A not in repr(st) and FILE_R not in repr(st)


def test_execution_live_account_refused(make_env, make_toml, tmp_path):
    write_account(tmp_path / "tok", is_live=True)
    with pytest.raises(ConfigError, match="LIVE account: live trading is not supported"):
        load(make_env(), exec_toml(make_toml, tmp_path / "tok"))


@pytest.mark.parametrize("toml,msg", [
    ('[execution]\naccount = "12a"\n', "digits"),
    ('[execution]\naccount = "12345"\ntoken_dir = "rel/dir"\n', "absolute"),
    ('[execution]\naccount = "12345"\nfoo = 1\n', "unknown \\[execution\\] keys: foo"),
    ('[execution]\ntoken_dir = "/x"\n', "needs account"),
])
def test_execution_bad_keys(make_env, make_toml, toml, msg):
    with pytest.raises(ConfigError, match=msg):
        load(make_env(), make_toml(toml))


def test_execution_missing_file_refused(make_env, make_toml, tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load(make_env(), exec_toml(make_toml, tmp_path / "none"))


def test_execution_file_for_another_account_refused(make_env, make_toml, tmp_path):
    p = write_account(tmp_path / "tok")
    rec = json.loads(p.read_text())
    rec["account_id"] = 999
    p.write_text(json.dumps(rec))
    with pytest.raises(ConfigError, match="another account id"):
        load(make_env(), exec_toml(make_toml, tmp_path / "tok"))


def test_execution_needs_app_credentials_in_env(make_env, make_toml, tmp_path):
    write_account(tmp_path / "tok")
    with pytest.raises(ConfigError, match="clientSecret"):
        load(make_env(clientSecret=None), exec_toml(make_toml, tmp_path / "tok"))


def test_check_command_validates_without_connecting(make_env, make_toml, tmp_path, capsys):
    from autotrade.__main__ import main
    write_account(tmp_path / "tok")
    cfg = exec_toml(make_toml, tmp_path / "tok")
    with pytest.raises(SystemExit) as e:
        main(["--env", str(make_env()), "--config", str(cfg), "check"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "execution:      account 12345" in out
    assert FILE_A not in out and "SECRET" not in out


# ---- session ----

@pytest.fixture
def sess(tmp_path, make_env, make_toml):
    def build():
        tok = tmp_path / "tok"
        path = tok / "accounts" / f"{ACCT}.json"
        if not path.exists():
            write_account(tok)
        st = load(make_env(), exec_toml(make_toml, tok), overrides={"state_dir": str(tmp_path / "state")})
        clock = TestClock(1_700_000_000_000)
        fake = FakeTransport()
        install_happy(fake)
        return Session(st, fake, clock), fake, clock, path
    return build


def _expire_first(fake, seen, n=1):
    def acct(m):
        seen.append(m.accessToken)
        if len(seen) <= n:
            return error_res("OA_AUTH_TOKEN_EXPIRED")
        r = oa.ProtoOAGetAccountListByAccessTokenRes()
        r.ctidTraderAccount.add(ctidTraderAccountId=ACCT, isLive=False)
        return r
    fake.respond(oa.ProtoOAGetAccountListByAccessTokenReq, acct)


def test_session_uses_the_account_file_pair(sess, tmp_path):
    s, fake, clock, path = sess()
    fake.connect()
    assert s.ready and s.verified_demo
    assert fake.sent_of(oa.ProtoOAGetAccountListByAccessTokenReq)[0].accessToken == FILE_A
    assert fake.sent_of(oa.ProtoOAAccountAuthReq)[0].accessToken == FILE_A
    assert not (tmp_path / "state" / "token.json").exists()


def test_reconnect_rereads_the_file(sess):
    s, fake, clock, path = sess()
    fake.connect()
    write_account(path.parent.parent, access="TIMER-A", refresh="TIMER-R")     # the daily timer refreshed it
    fake.reconnect()
    assert fake.sent_of(oa.ProtoOAAccountAuthReq)[-1].accessToken == "TIMER-A"
    assert not fake.sent_of(oa.ProtoOARefreshTokenReq)


def test_rejected_token_with_newer_file_pair_uses_it_without_a_refresh_call(sess):
    s, fake, clock, path = sess()
    seen = []

    def acct(m):
        seen.append(m.accessToken)
        if len(seen) == 1:
            # the daily timer rotates the pair while the bot's handshake is in flight
            write_account(path.parent.parent, access="TIMER-A", refresh="TIMER-R")
            return error_res("CH_ACCESS_TOKEN_INVALID")
        r = oa.ProtoOAGetAccountListByAccessTokenRes()
        r.ctidTraderAccount.add(ctidTraderAccountId=ACCT, isLive=False)
        return r
    fake.respond(oa.ProtoOAGetAccountListByAccessTokenReq, acct)
    fake.connect()
    assert s.ready and not s.safe
    assert seen == [FILE_A, "TIMER-A"]
    assert not fake.sent_of(oa.ProtoOARefreshTokenReq)           # no network refresh
    assert not path.with_name(path.name + ".prev").exists()      # the bot wrote nothing


def test_rejected_token_same_pair_refreshes_and_writes_back(sess):
    s, fake, clock, path = sess()
    root = os.geteuid() == 0
    if root:
        os.chown(path, 65534, 65534)       # the account file belongs to "axioma" (here: nobody)
    seen = []
    _expire_first(fake, seen)
    fake.respond(oa.ProtoOARefreshTokenReq,
                 oa.ProtoOARefreshTokenRes(accessToken="NEW-A", refreshToken="NEW-R", expiresIn=2628000))
    fake.connect()
    assert s.ready and not s.safe and seen == [FILE_A, "NEW-A"]
    assert fake.sent_of(oa.ProtoOARefreshTokenReq)[0].refreshToken == FILE_R
    rec = json.loads(path.read_text())
    assert (rec["accessToken"], rec["refreshToken"], rec["expiresIn"]) == ("NEW-A", "NEW-R", 2628000)
    assert rec["obtained_at_epoch"] == 1_700_000_000 and rec["account_id"] == ACCT and rec["is_live"] is False
    assert rec["broker"] == "Demo Broker"                          # other fields kept
    prev = json.loads(path.with_name(path.name + ".prev").read_text())
    assert (prev["accessToken"], prev["refreshToken"]) == (FILE_A, FILE_R)
    for p in (path, path.with_name(path.name + ".prev")):
        st = os.stat(p)
        assert stat.S_IMODE(st.st_mode) == 0o600
        if root:
            assert (st.st_uid, st.st_gid) == (65534, 65534)
    if root:
        lk = os.stat(path.with_name(path.name + ".lock"))          # created by the bot: owner kept for the timer
        assert (lk.st_uid, lk.st_gid) == (65534, 65534)
    assert not [f for f in os.listdir(path.parent) if f.startswith(".tmp-")]
    # a reconnect keeps the refreshed pair (the file now holds it)
    fake.reconnect()
    assert fake.sent_of(oa.ProtoOAAccountAuthReq)[-1].accessToken == "NEW-A"
    assert len(fake.sent_of(oa.ProtoOARefreshTokenReq)) == 1


def test_refresh_never_writes_env_or_another_account(sess, tmp_path):
    s, fake, clock, path = sess()
    other = write_account(tmp_path / "tok", account=999, access="O-A", refresh="O-R")
    before_other = other.read_text()
    env_before = (tmp_path / ".env").read_text()
    _expire_first(fake, [])
    fake.respond(oa.ProtoOARefreshTokenReq,
                 oa.ProtoOARefreshTokenRes(accessToken="NEW-A", refreshToken="NEW-R", expiresIn=1))
    fake.connect()
    assert s.ready
    assert other.read_text() == before_other and (tmp_path / ".env").read_text() == env_before
    assert not (tmp_path / "state" / "token.json").exists()


def test_shared_pair_is_not_refreshed_by_the_bot(sess, tmp_path):
    s, fake, clock, path = sess()
    write_account(tmp_path / "tok", account=999)             # same pair: one OAuth login, two accounts
    _expire_first(fake, [])
    fake.connect()
    assert s.safe and "shares its token pair with account(s) 999" in s.safe_reason
    assert not fake.sent_of(oa.ProtoOARefreshTokenReq)


def test_refresh_waits_for_the_lock_held_by_the_timer(sess):
    s, fake, clock, path = sess()
    store = AccountStore(str(path.parent.parent), str(ACCT))
    fd = store.acquire()                                     # the daily timer holds the lock
    seen = []
    _expire_first(fake, seen)
    fake.respond(oa.ProtoOARefreshTokenReq,
                 oa.ProtoOARefreshTokenRes(accessToken="NEW-A", refreshToken="NEW-R", expiresIn=1))
    fake.connect()
    assert not s.ready and not fake.sent_of(oa.ProtoOARefreshTokenReq)
    clock.advance(2)
    assert not s.ready
    write_account(path.parent.parent, access="TIMER-A", refresh="TIMER-R")    # the timer's write ...
    store.release(fd)                                                         # ... then its unlock
    clock.advance(1)
    assert s.ready and seen[-1] == "TIMER-A" and not fake.sent_of(oa.ProtoOARefreshTokenReq)


def test_refresh_failure_enters_safe(sess):
    s, fake, clock, path = sess()
    _expire_first(fake, [])
    fake.respond(oa.ProtoOARefreshTokenReq, error_res("ACCESS_DENIED"))
    fake.connect()
    assert s.safe and "token refresh failed" in s.safe_reason
    assert json.loads(path.read_text())["accessToken"] == FILE_A
