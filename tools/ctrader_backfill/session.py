"""Single read-only cTrader connection driven with Twisted inlineCallbacks.

Flow (copied from data-mining-project/collector/ctrader_session.py): connect ->
ProtoOAApplicationAuthReq -> ProtoOAAccountAuthReq -> ProtoOASymbolsListReq, then
ProtoOAGetTickDataReq requests, at most MAX_RPS per second. Any error other than a
rate-limit answer aborts the run; there is no reconnect and no token refresh.
"""
import logging
import time

from . import _vendor  # noqa: F401
from twisted.internet import defer, reactor, task
from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq, ProtoOAAccountAuthRes, ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes, ProtoOAErrorRes, ProtoOAGetTickDataReq,
    ProtoOAGetTickDataRes, ProtoOASymbolsListReq, ProtoOASymbolsListRes)

from .guard import GuardedClient

log = logging.getLogger(__name__)

MAX_RPS = 2.0
RATE_LIMIT_CODES = ("REQUEST_FREQUENCY_EXCEEDED",)
BACKOFF_S = (5, 20, 60)  # then give up
BID, ASK = 1, 2


class CTraderError(RuntimeError):
    pass


class ReadOnlySession:
    def __init__(self, creds, min_interval=1.0 / MAX_RPS):
        self.creds = creds
        self.min_interval = min_interval
        self._last_send = 0.0
        host = EndPoints.PROTOBUF_LIVE_HOST if creds.host == "live" else EndPoints.PROTOBUF_DEMO_HOST
        raw = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol, numberOfMessagesToSendPerSecond=2)
        self._raw = raw
        self._client = GuardedClient(raw)
        self._connected = defer.Deferred()
        self._dropped = None
        self._closing = False
        raw.setConnectedCallback(lambda c: self._connected.callback(None) if not self._connected.called else None)
        raw.setDisconnectedCallback(self._on_disconnected)

    def _on_disconnected(self, client, reason):
        if self._closing:
            return
        self._dropped = f"disconnected: {reason}"
        log.error(self._dropped)

    @defer.inlineCallbacks
    def _request(self, req, timeout=30):
        """Send one request (rate limited) and return the extracted response payload."""
        if self._dropped:
            raise CTraderError(self._dropped)
        wait = self._last_send + self.min_interval - time.monotonic()
        if wait > 0:
            yield task.deferLater(reactor, wait, lambda: None)
        self._last_send = time.monotonic()
        try:
            msg = yield self._client.send(req, responseTimeoutInSeconds=timeout)
        except defer.TimeoutError:
            raise CTraderError(f"no reply to {type(req).__name__} within {timeout}s")
        payload = Protobuf.extract(msg)
        if isinstance(payload, ProtoOAErrorRes):
            raise CTraderError(f"{payload.errorCode}: {payload.description}")
        return payload

    @defer.inlineCallbacks
    def open(self, symbol_name):
        """Connect + auth + resolve symbol; returns (symbol_id, symbol_name)."""
        self._raw.startService()
        yield self._connected
        c = self.creds
        r = yield self._request(ProtoOAApplicationAuthReq(clientId=c.client_id, clientSecret=c.client_secret))
        assert isinstance(r, ProtoOAApplicationAuthRes)
        r = yield self._request(ProtoOAAccountAuthReq(ctidTraderAccountId=c.account_id, accessToken=c.access_token))
        assert isinstance(r, ProtoOAAccountAuthRes)
        r = yield self._request(ProtoOASymbolsListReq(ctidTraderAccountId=c.account_id))
        assert isinstance(r, ProtoOASymbolsListRes)
        by_name = {s.symbolName: s.symbolId for s in r.symbol}
        if symbol_name not in by_name:
            raise CTraderError(f"symbol {symbol_name!r} not found on account {c.account_id}")
        return by_name[symbol_name]

    @defer.inlineCallbacks
    def get_ticks(self, symbol_id, side, frm_ms, to_ms):
        """One page. Returns (raw tickData list, hasMore). Backs off on rate-limit answers."""
        req = ProtoOAGetTickDataReq(ctidTraderAccountId=self.creds.account_id, symbolId=symbol_id,
                                    type=BID if side == "bid" else ASK,
                                    fromTimestamp=frm_ms, toTimestamp=to_ms)
        attempt = 0
        while True:
            try:
                res = yield self._request(req)
                break
            except CTraderError as e:
                if any(code in str(e) for code in RATE_LIMIT_CODES) and attempt < len(BACKOFF_S):
                    log.warning("rate limited, backing off %ss", BACKOFF_S[attempt])
                    yield task.deferLater(reactor, BACKOFF_S[attempt], lambda: None)
                    attempt += 1
                    continue
                raise
        assert isinstance(res, ProtoOAGetTickDataRes)
        return list(res.tickData), res.hasMore

    def close(self):
        self._closing = True
        try:
            self._raw.stopService()
        except Exception:
            pass
