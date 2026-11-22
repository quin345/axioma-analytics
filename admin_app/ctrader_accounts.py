"""List the cTrader accounts an access token authorizes (ProtoOAGetAccountListByAccessTokenReq).

The admin app is a synchronous Flask app, so this does not use the vendored Twisted client (its
reactor cannot be restarted inside a worker). It speaks the same wire protocol with a plain TLS
socket: each frame is a 4-byte big-endian length followed by a serialized ProtoMessage
(payloadType, payload). Message classes and host constants come from the vendored library in
ctrader_collector/collector.

Sequence: ProtoOAApplicationAuthReq -> ProtoOAApplicationAuthRes,
          ProtoOAGetAccountListByAccessTokenReq -> ProtoOAGetAccountListByAccessTokenRes.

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
import time

HOSTS = ("demo", "live")
CONNECT_TIMEOUT_S = 8
TOTAL_TIMEOUT_S = 15  # below gunicorn's 30 s worker timeout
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


class OpenApiAccountLister:
    """Real lister: one short-lived TLS connection per call."""

    def __init__(self, connect_timeout: float = CONNECT_TIMEOUT_S, total_timeout: float = TOTAL_TIMEOUT_S,
                 connect=None):
        self.connect_timeout, self.total_timeout = connect_timeout, total_timeout
        self._connect = connect or self._tls_connect

    @staticmethod
    def _tls_connect(addr, timeout):
        raw = socket.create_connection(addr, timeout=timeout)
        try:
            return ssl.create_default_context().wrap_socket(raw, server_hostname=addr[0])
        except BaseException:
            raw.close()
            raise

    @staticmethod
    def _send(sock, common, msg) -> None:
        data = common.ProtoMessage(payloadType=msg.payloadType, payload=msg.SerializeToString()).SerializeToString()
        sock.sendall(struct.pack(">I", len(data)) + data)

    @staticmethod
    def _read_exact(sock, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise AccountListError("connection closed")
            buf += chunk
        return buf

    def _await(self, sock, common, oa, want_cls, deadline: float):
        want = want_cls().payloadType
        err_types = {oa.ProtoOAErrorRes().payloadType: oa.ProtoOAErrorRes,
                     common.ProtoErrorRes().payloadType: common.ProtoErrorRes}
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AccountListError("timeout")
            sock.settimeout(left)
            (n,) = struct.unpack(">I", self._read_exact(sock, 4))
            if n > MAX_FRAME:
                raise AccountListError("frame too large")
            pm = common.ProtoMessage()
            pm.ParseFromString(self._read_exact(sock, n))
            if pm.payloadType == want:
                res = want_cls()
                res.ParseFromString(pm.payload)
                return res
            if pm.payloadType in err_types:
                err = err_types[pm.payloadType]()
                err.ParseFromString(pm.payload)
                raise AccountListError(f"cTrader error {_safe_code(err.errorCode)}")
            # heartbeats and unrelated events are ignored

    def list_accounts(self, host: str, creds: dict, access_token: str) -> list[dict]:
        _, common, oa = _vendored()
        addr = host_address(host)
        deadline = time.monotonic() + self.total_timeout
        try:
            sock = self._connect(addr, self.connect_timeout)
        except Exception as e:
            raise AccountListError(f"connect failed: {type(e).__name__}") from None
        try:
            self._send(sock, common, oa.ProtoOAApplicationAuthReq(
                clientId=creds["client_id"], clientSecret=creds["client_secret"]))
            self._await(sock, common, oa, oa.ProtoOAApplicationAuthRes, deadline)
            self._send(sock, common, oa.ProtoOAGetAccountListByAccessTokenReq(accessToken=access_token))
            res = self._await(sock, common, oa, oa.ProtoOAGetAccountListByAccessTokenRes, deadline)
            return accounts_from_response(res)
        except AccountListError:
            raise
        except Exception as e:  # class name only: exception text could echo request bytes
            raise AccountListError(f"account list failed: {type(e).__name__}") from None
        finally:
            try:
                sock.close()
            except Exception:
                pass
