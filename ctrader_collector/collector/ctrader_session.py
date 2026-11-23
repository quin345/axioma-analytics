import logging

from twisted.internet import reactor
from twisted.internet.task import LoopingCall

from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoErrorRes, ProtoHeartbeatEvent
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq,
    ProtoOAAccountAuthRes,
    ProtoOAAccountDisconnectEvent,
    ProtoOAAccountsTokenInvalidatedEvent,
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOAClientDisconnectEvent,
    ProtoOADepthEvent,
    ProtoOAErrorRes,
    ProtoOASpotEvent,
    ProtoOASubscribeDepthQuotesReq,
    ProtoOASubscribeSpotsReq,
    ProtoOASymbolsListReq,
    ProtoOASymbolsListRes,
)

from token_source import TOKEN_ERROR_CODES

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 10


class CTraderSession:
    def __init__(self, config, on_depth, on_spot, on_fatal, on_token_error=None):
        """
        config:   a Config object from config.py
        on_depth: function(event, symbol_name) called for every depth event
        on_spot:  function(event, symbol_name) called for every spot event
        on_fatal: function(reason) called once something unrecoverable happens
                  (disconnect, error response, bad symbol, callback exception)
        on_token_error: function(reason) for a rejected or invalidated access token (defaults to
                  on_fatal): the process must exit so the restart reads the token again
        """
        self._cfg = config
        self._on_depth = on_depth
        self._on_spot = on_spot
        self._on_fatal = on_fatal
        self._on_token_error = on_token_error or on_fatal
        self._heartbeat = None
        self._symbol_ids = {}
        self._symbol_names = {}

        if config.ctrader_host == "live":
            host = EndPoints.PROTOBUF_LIVE_HOST
        else:
            host = EndPoints.PROTOBUF_DEMO_HOST

        self._client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
        self._client.setConnectedCallback(self._on_connected)
        self._client.setDisconnectedCallback(self._on_disconnected)
        self._client.setMessageReceivedCallback(self._on_message)

    def start(self):
        """Open the connection and run the Twisted event loop (blocks)."""
        self._client.startService()
        reactor.run()

    # ---- connection events ----

    def _on_connected(self, client):
        log.info("Connected to cTrader, sending application auth")
        req = ProtoOAApplicationAuthReq()
        req.clientId = self._cfg.ctrader_client_id
        req.clientSecret = self._cfg.ctrader_client_secret
        self._send(req, fatal_on_timeout=True)

        # cTrader closes idle connections, so send a heartbeat regularly
        self._heartbeat = LoopingCall(self._send_heartbeat)
        self._heartbeat.start(HEARTBEAT_SECONDS)

    def _on_disconnected(self, client, reason):
        # No automatic reconnect. Exit non-zero and let systemd restart us.
        if self._heartbeat and self._heartbeat.running:
            self._heartbeat.stop()
        self._on_fatal(f"Disconnected from cTrader: {reason}")

    def _send_heartbeat(self):
        self._send(ProtoHeartbeatEvent())

    # ---- incoming messages ----

    def _on_message(self, client, message):
        # An exception must not vanish inside a Twisted callback: make it fatal.
        try:
            self._handle(Protobuf.extract(message))
        except Exception as exc:
            log.exception("Error handling cTrader message")
            self._on_fatal(f"{type(exc).__name__}: {exc}")

    def _handle(self, payload):
        if isinstance(payload, ProtoOAApplicationAuthRes):
            log.info("Application authorized, sending account auth")
            self._send_account_auth()

        elif isinstance(payload, ProtoOAAccountAuthRes):
            log.info("Account authorized, loading symbol list")
            self._send_symbol_list_request()

        elif isinstance(payload, ProtoOASymbolsListRes):
            self._resolve_symbols(payload)
            self._subscribe_depth()

        elif isinstance(payload, ProtoOADepthEvent):
            name = self._symbol_names.get(payload.symbolId)
            if name is None:
                log.warning("Depth event for unknown symbol id %s", payload.symbolId)
                return
            self._on_depth(payload, name)

        elif isinstance(payload, ProtoOASpotEvent):
            name = self._symbol_names.get(payload.symbolId)
            if name is None:
                return
            self._on_spot(payload, name)

        elif isinstance(payload, (ProtoOAErrorRes, ProtoErrorRes)):
            reason = f"cTrader error {payload.errorCode}: {payload.description}"
            if payload.errorCode in TOKEN_ERROR_CODES:
                self._on_token_error(f"access token {self._cfg.token_fp} rejected, {reason}")
            else:
                self._on_fatal(reason)

        elif isinstance(payload, ProtoOAAccountsTokenInvalidatedEvent):
            # Sent when the token is refreshed or revoked elsewhere (e.g. by the daily account refresh).
            ids = list(payload.ctidTraderAccountIds)
            if not ids or self._cfg.ctid_trader_account_id in ids:
                self._on_token_error(f"access token {self._cfg.token_fp} invalidated by cTrader "
                                     f"(reason: {payload.reason or 'none given'})")
            else:
                log.info("Token invalidated for other accounts %s, not ours", ids)

        elif isinstance(payload, ProtoOAAccountDisconnectEvent):
            # The account session was dropped server side; it needs a new account auth (a restart).
            if payload.ctidTraderAccountId == self._cfg.ctid_trader_account_id:
                self._on_token_error("cTrader dropped the account session (ProtoOAAccountDisconnectEvent)")

        elif isinstance(payload, ProtoOAClientDisconnectEvent):
            self._on_fatal(f"cTrader is closing the connection: {payload.reason or 'no reason given'}")

    # ---- request steps ----

    def _send_account_auth(self):
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = self._cfg.ctid_trader_account_id
        req.accessToken = self._cfg.access_token
        self._send(req, fatal_on_timeout=True)

    def _send_symbol_list_request(self):
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = self._cfg.ctid_trader_account_id
        self._send(req, fatal_on_timeout=True)

    def _resolve_symbols(self, payload):
        """Map the symbol names from our config to cTrader symbol IDs."""
        available = {s.symbolName: s.symbolId for s in payload.symbol}

        for name in self._cfg.symbols:
            if name not in available:
                raise RuntimeError(f"Symbol {name!r} not found on this account")
            self._symbol_ids[name] = available[name]
            self._symbol_names[available[name]] = name

        log.info("Resolved symbols: %s", self._symbol_ids)

    def _subscribe_depth(self):
        symbol_ids = list(self._symbol_ids.values())

        depth = ProtoOASubscribeDepthQuotesReq()
        depth.ctidTraderAccountId = self._cfg.ctid_trader_account_id
        depth.symbolId.extend(symbol_ids)
        self._send(depth)

        spots = ProtoOASubscribeSpotsReq()
        spots.ctidTraderAccountId = self._cfg.ctid_trader_account_id
        spots.symbolId.extend(symbol_ids)
        spots.subscribeToSpotTimestamp = True
        self._send(spots)

        log.info("Subscribed to depth and spots for %s", list(self._symbol_ids))

    def _send(self, message, fatal_on_timeout=False):
        """Send a request. If no reply arrives in time, log which request it was."""
        name = type(message).__name__
        d = self._client.send(message)

        def no_reply(failure):
            if fatal_on_timeout:
                self._on_fatal(f"No reply to {name} within timeout")
            else:
                log.info("No reply to %s within timeout", name)

        d.addErrback(no_reply)