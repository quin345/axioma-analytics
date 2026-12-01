"""Send whitelist: ONLY read-only messages may ever leave this process.

This is a production trading account; any order/position/amend/close/subscribe payload
must be impossible to send from this tool.
"""
from . import _vendor  # noqa: F401
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq, ProtoOAApplicationAuthReq, ProtoOAGetTickDataReq,
    ProtoOAGetTrendbarsReq, ProtoOASymbolByIdReq, ProtoOASymbolsListReq, ProtoOAVersionReq)

ALLOWED = (ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq, ProtoOASymbolsListReq,
           ProtoOASymbolByIdReq, ProtoOAGetTickDataReq, ProtoOAGetTrendbarsReq, ProtoOAVersionReq,
           ProtoHeartbeatEvent)


class ForbiddenMessage(RuntimeError):
    pass


def check_sendable(message):
    # exact type match (not isinstance) so a subclass can't sneak through
    if type(message) not in ALLOWED:
        raise ForbiddenMessage(f"refusing to send {type(message).__name__}: not in the read-only whitelist")
    return message


class GuardedClient:
    """Wraps the vendored Client; every send goes through check_sendable()."""

    def __init__(self, client):
        self._client = client

    def send(self, message, **kw):
        check_sendable(message)
        return self._client.send(message, **kw)
