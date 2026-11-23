"""List the cTrader accounts an access token authorizes (ProtoOAGetAccountListByAccessTokenReq).

The admin app is a synchronous Flask app, so this does not use the vendored Twisted client (its
reactor cannot be restarted inside a worker). It speaks the same wire protocol with a plain TLS
socket: each frame is a 4-byte big-endian length followed by a serialized ProtoMessage
(payloadType, payload). Message classes and host constants come from the vendored library in
ctrader_collector/collector.

Sequence: ProtoOAApplicationAuthReq -> ProtoOAApplicationAuthRes,
          ProtoOAGetAccountListByAccessTokenReq -> ProtoOAGetAccountListByAccessTokenRes.

OpenApiCtidClient adds the cTrader ID view (profile userId, per-account broker name, symbol list)
on the same framing (`_Conn`).

Callers inject a lister (anything with `list_accounts(host, creds, access_token)`); tests use a fake.
Errors never carry the token, the client secret or the server's free-text description.
"""
from __future__ import annotations

import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
from dataclasses import dataclass

HOSTS = ("demo", "live")
CONNECT_TIMEOUT_S = 8
TOTAL_TIMEOUT_S = 15  # below gunicorn's 30 s worker timeout
BUDGET_S = 30  # whole OpenApiCtidClient call; gunicorn's worker timeout is 90 s
MIN_ACCOUNT_STEP_S = 1.5  # do not start a per-account step with less than this left
MAX_FRAME = 4 * 1024 * 1024
_VENDORED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "ctrader_collector", "collector")


class AccountListError(Exception):
    """Generic failure; the message never contains secrets."""


def _vendored():
    """Import the vendored ctrader_open_api lazily (its package init pulls in Twisted)."""
    if _VENDORED not in sys.path:
        sys.path.append(_VENDORED)
    from ctrader_open_api.endpoints import EndPoints
    from ctrader_open_api.messages import OpenApiCommonMessages_pb2 as common
    from ctrader_open_api.messages import OpenApiMessages_pb2 as oa
    return EndPoints, common, oa


def host_address(host: str) -> tuple[str, int]:
    """"demo" or "live" -> (hostname, port), from the vendored EndPoints constants."""
    if host not in HOSTS:
        raise ValueError("host must be 'demo' or 'live'")
    EndPoints, _, _ = _vendored()
    name = EndPoints.PROTOBUF_LIVE_HOST if host == "live" else EndPoints.PROTOBUF_DEMO_HOST
    return name, EndPoints.PROTOBUF_PORT


def accounts_from_response(res) -> list[dict]:
    """ProtoOAGetAccountListByAccessTokenRes -> list of {account_id, is_live, broker, trader_login}.

    The vendored ProtoOACtidTraderAccount has no broker field (newer protos add brokerTitleShort);
    `broker` is filled when that field exists and is set, else None.
    """
    out = []
    for a in res.ctidTraderAccount:
        fields = a.DESCRIPTOR.fields_by_name
        broker = a.brokerTitleShort if "brokerTitleShort" in fields and a.HasField("brokerTitleShort") else None
        out.append({"account_id": int(a.ctidTraderAccountId), "is_live": bool(a.isLive), "broker": broker,
                    "trader_login": int(a.traderLogin) if a.HasField("traderLogin") else None})
    return out


def _safe_code(code) -> str:
    code = str(code or "")
    return code if re.fullmatch(r"[A-Za-z0-9_]{1,64}", code) else "UNKNOWN"


def broker_slug(name):
    """"IC Markets (SC)" -> "icmarketssc"; None when nothing usable (2..32 chars of [a-z0-9])."""
    if not isinstance(name, str):
        return None
    slug = re.sub(r"[^a-z0-9]", "", name.lower())
    return slug if 2 <= len(slug) <= 32 else None


class _ApiError(AccountListError):
    """The server answered with an error message; `code` is already sanitised."""

    def __init__(self, code: str):
        super().__init__(f"cTrader error {code}")
        self.code = code


def _tls_connect(addr, timeout):
    raw = socket.create_connection(addr, timeout=timeout)
    try:
        return ssl.create_default_context().wrap_socket(raw, server_hostname=addr[0])
    except BaseException:
        raw.close()
        raise


def _close(sock) -> None:
    try:
        sock.close()
    except Exception:
        pass


class _Conn:
    """Framing over an already connected socket: send(msg), request(msg, res_cls, deadline)."""

    def __init__(self, sock, common, oa, clock=time.monotonic):
        self.sock, self.common, self.oa, self.clock = sock, common, oa, clock

    def send(self, msg) -> None:
        data = self.common.ProtoMessage(payloadType=msg.payloadType,
                                        payload=msg.SerializeToString()).SerializeToString()
        self.sock.sendall(struct.pack(">I", len(data)) + data)

    def _read_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise AccountListError("connection closed")
            buf += chunk
        return buf

    def request(self, msg, res_cls, deadline: float):
        """Send msg, return the first res_cls frame; error frames raise _ApiError, others are skipped."""
        self.send(msg)
        return self._await(res_cls, deadline)

    def _await(self, want_cls, deadline: float):
        common, oa = self.common, self.oa
        want = want_cls().payloadType
        err_types = {oa.ProtoOAErrorRes().payloadType: oa.ProtoOAErrorRes,
                     common.ProtoErrorRes().payloadType: common.ProtoErrorRes}
        while True:
            left = deadline - self.clock()
            if left <= 0:
                raise AccountListError("timeout")
            self.sock.settimeout(left)
            (n,) = struct.unpack(">I", self._read_exact(4))
            if n > MAX_FRAME:
                raise AccountListError("frame too large")
            pm = common.ProtoMessage()
            pm.ParseFromString(self._read_exact(n))
            if pm.payloadType == want:
                res = want_cls()
                res.ParseFromString(pm.payload)
                return res
            if pm.payloadType in err_types:
                err = err_types[pm.payloadType]()
                err.ParseFromString(pm.payload)
                raise _ApiError(_safe_code(err.errorCode))
            # heartbeats and unrelated events are ignored


class OpenApiAccountLister:
    """Real lister: one short-lived TLS connection per call."""

    def __init__(self, connect_timeout: float = CONNECT_TIMEOUT_S, total_timeout: float = TOTAL_TIMEOUT_S,
                 connect=None):
        self.connect_timeout, self.total_timeout = connect_timeout, total_timeout
        self._connect = connect or _tls_connect

    def list_accounts(self, host: str, creds: dict, access_token: str) -> list[dict]:
        _, common, oa = _vendored()
        addr = host_address(host)
        deadline = time.monotonic() + self.total_timeout
        try:
            sock = self._connect(addr, self.connect_timeout)
        except Exception as e:
            raise AccountListError(f"connect failed: {type(e).__name__}") from None
        try:
            conn = _Conn(sock, common, oa)
            conn.request(oa.ProtoOAApplicationAuthReq(
                clientId=creds["client_id"], clientSecret=creds["client_secret"]),
                oa.ProtoOAApplicationAuthRes, deadline)
            res = conn.request(oa.ProtoOAGetAccountListByAccessTokenReq(accessToken=access_token),
                               oa.ProtoOAGetAccountListByAccessTokenRes, deadline)
            return accounts_from_response(res)
        except AccountListError:
            raise
        except Exception as e:  # class name only: exception text could echo request bytes
            raise AccountListError(f"account list failed: {type(e).__name__}") from None
        finally:
            _close(sock)


@dataclass(frozen=True)
class CtidSnapshot:
    user_id: int
    accounts: list  # [{"account_id","is_live","trader_login","broker","broker_name","details_error"}]
    host_errors: dict  # {"demo"|"live": safe class/code}


def _err_text(e: BaseException) -> str:
    """Safe description of a failure: server code / our own fixed messages / class name."""
    if isinstance(e, _ApiError):
        return e.code
    if isinstance(e, AccountListError):
        return str(e)
    return type(e).__name__


def _no_details(error: str) -> dict:
    return {"broker": None, "broker_name": None, "details_error": error}


class OpenApiCtidClient:
    """cTrader ID view over the Open API: profile, account list, broker names, symbols."""

    def __init__(self, connect=None, connect_timeout: float = CONNECT_TIMEOUT_S, budget_s: float = BUDGET_S,
                 clock=time.monotonic):
        self.connect_timeout, self.budget_s, self.clock = connect_timeout, budget_s, clock
        self._connect = connect or _tls_connect

    # -- plumbing --
    def _open(self, host, creds, deadline):
        """Connect and application-auth; returns (conn, sock). The caller closes sock."""
        _, common, oa = _vendored()
        try:
            sock = self._connect(host_address(host), self.connect_timeout)
        except Exception as e:
            raise AccountListError(f"connect failed: {type(e).__name__}") from None
        try:
            conn = _Conn(sock, common, oa, self.clock)
            conn.request(oa.ProtoOAApplicationAuthReq(
                clientId=creds["client_id"], clientSecret=creds["client_secret"]),
                oa.ProtoOAApplicationAuthRes, deadline)
        except BaseException:
            _close(sock)
            raise
        return conn, sock

    @staticmethod
    def _detail_step(conn, access_token, account_id, deadline) -> dict:
        """AccountAuth -> Trader for one account. API errors become details_error; others propagate."""
        oa = conn.oa
        try:
            conn.request(oa.ProtoOAAccountAuthReq(ctidTraderAccountId=account_id, accessToken=access_token),
                         oa.ProtoOAAccountAuthRes, deadline)
            res = conn.request(oa.ProtoOATraderReq(ctidTraderAccountId=account_id),
                               oa.ProtoOATraderRes, deadline)
        except _ApiError as e:
            return _no_details(e.code)
        name = (res.trader.brokerName if res.trader.HasField("brokerName") else None) or None
        return {"broker": broker_slug(name), "broker_name": name, "details_error": None}

    def _details_on_host(self, conn, access_token, ids, deadline) -> dict:
        out = {}
        for n, aid in enumerate(ids):
            if deadline - self.clock() < MIN_ACCOUNT_STEP_S:
                out.update({rest: _no_details("budget") for rest in ids[n:]})
                break
            try:
                out[aid] = self._detail_step(conn, access_token, aid, deadline)
            except AccountListError as e:  # timeout / closed: the connection is unusable, stop this host
                out.update({rest: _no_details(_err_text(e)) for rest in ids[n:]})
                break
        return out

    def _host_snapshot(self, host, creds, access_token, deadline) -> dict:
        _, _, oa = _vendored()
        conn, sock = self._open(host, creds, deadline)
        try:
            prof = conn.request(oa.ProtoOAGetCtidProfileByTokenReq(accessToken=access_token),
                                oa.ProtoOAGetCtidProfileByTokenRes, deadline)
            user_id = int(prof.profile.userId)
            res = conn.request(oa.ProtoOAGetAccountListByAccessTokenReq(accessToken=access_token),
                               oa.ProtoOAGetAccountListByAccessTokenRes, deadline)
            accounts = accounts_from_response(res)
            mine = [a["account_id"] for a in accounts if a["is_live"] == (host == "live")]
            return {"user_id": user_id, "accounts": accounts,
                    "details": self._details_on_host(conn, access_token, mine, deadline)}
        except AccountListError:
            raise
        except Exception as e:
            raise AccountListError(f"snapshot failed: {type(e).__name__}") from None
        finally:
            _close(sock)

    @staticmethod
    def _run_hosts(fn) -> tuple[dict, dict]:
        """Run fn(host) for demo and live in two threads -> (results, errors by host)."""
        results, errors = {}, {}

        def work(host):
            try:
                results[host] = fn(host)
            except Exception as e:
                errors[host] = _err_text(e)
        threads = [threading.Thread(target=work, args=(h,), daemon=True) for h in HOSTS]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results, errors

    # -- public --
    def snapshot(self, creds: dict, access_token: str) -> CtidSnapshot:
        deadline = self.clock() + self.budget_s
        results, errors = self._run_hosts(lambda h: self._host_snapshot(h, creds, access_token, deadline))
        if not results:
            raise AccountListError("snapshot failed: " + ", ".join(f"{h} {errors[h]}" for h in HOSTS if h in errors))
        user_ids = {r["user_id"] for r in results.values()}
        if len(user_ids) != 1:
            raise AccountListError("profile mismatch")
        merged: dict[int, dict] = {}
        for host in HOSTS:
            r = results.get(host)
            if not r:
                continue
            for a in r["accounts"]:
                row = merged.setdefault(a["account_id"], {
                    "account_id": a["account_id"], "is_live": a["is_live"], "trader_login": a["trader_login"],
                    "broker": a["broker"], "broker_name": None, "details_error": None})
                d = r["details"].get(a["account_id"])
                if d is not None:
                    row["broker"] = d["broker"] or row["broker"]
                    row["broker_name"], row["details_error"] = d["broker_name"], d["details_error"]
        if not merged:
            raise AccountListError("no accounts listed")
        return CtidSnapshot(user_id=user_ids.pop(), accounts=[merged[i] for i in sorted(merged)],
                            host_errors=dict(errors))

    def account_details(self, creds: dict, access_token: str, accounts: list) -> dict:
        """{id: {"broker","broker_name","details_error"}} for accounts [{"account_id","is_live"}]."""
        deadline = self.clock() + self.budget_s
        by_host = {h: [int(a["account_id"]) for a in accounts if bool(a["is_live"]) == (h == "live")]
                   for h in HOSTS}

        def one(host):
            if not by_host[host]:
                return {}
            conn, sock = self._open(host, creds, deadline)
            try:
                return self._details_on_host(conn, access_token, by_host[host], deadline)
            finally:
                _close(sock)
        results, errors = self._run_hosts(one)
        out = {}
        for h in HOSTS:
            if h in results:
                out.update(results[h])
            else:
                out.update({aid: _no_details(errors.get(h, "UNKNOWN")) for aid in by_host[h]})
        return out

    def list_symbols(self, host: str, creds: dict, access_token: str, account_id: int) -> list:
        """[{"symbol_id","name","enabled"}] via AccountAuth + ProtoOASymbolsListReq (no archived)."""
        _, _, oa = _vendored()
        deadline = self.clock() + self.budget_s
        conn, sock = self._open(host, creds, deadline)
        try:
            conn.request(oa.ProtoOAAccountAuthReq(ctidTraderAccountId=int(account_id), accessToken=access_token),
                         oa.ProtoOAAccountAuthRes, deadline)
            res = conn.request(oa.ProtoOASymbolsListReq(ctidTraderAccountId=int(account_id),
                                                        includeArchivedSymbols=False),
                               oa.ProtoOASymbolsListRes, deadline)
            return [{"symbol_id": int(s.symbolId), "name": s.symbolName if s.HasField("symbolName") else "",
                     "enabled": bool(s.enabled) if s.HasField("enabled") else True} for s in res.symbol]
        except AccountListError:
            raise
        except Exception as e:
            raise AccountListError(f"symbol list failed: {type(e).__name__}") from None
        finally:
            _close(sock)
