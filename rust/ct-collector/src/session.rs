//! ctrader_session.py + the vendored ctrader_open_api client, as a synchronous state machine: frames in,
//! actions out. The async driver (app.rs) owns the socket, the 5 msg/s send queue, heartbeats and
//! request timeouts; this file decides what to send and what is fatal, with the Python messages.

use std::collections::HashMap;

use prost::Message;

use crate::core::Core;
use crate::log;
use crate::proto::*;
use crate::token::{py_repr_str, TOKEN_ERROR_CODES};

pub const HEARTBEAT: u32 = 51;
pub const ERROR_RES: u32 = 50;
/// TcpProtocol.MAX_LENGTH
pub const MAX_LENGTH: usize = 15_000_000;
/// Client.send responseTimeoutInSeconds
pub const RESPONSE_TIMEOUT_S: f64 = 5.0;
/// ctrader_session.HEARTBEAT_SECONDS
pub const HEARTBEAT_SECONDS: f64 = 10.0;
/// Client numberOfMessagesToSendPerSecond (TcpProtocol sends the queue once a second)
pub const MESSAGES_PER_SECOND: usize = 5;
/// TcpProtocol: an instant heartbeat when nothing was sent for this long
pub const IDLE_HEARTBEAT_S: f64 = 20.0;

fn pt(t: ProtoOaPayloadType) -> u32 {
    t as i32 as u32
}

/// Payload types the vendored client can decode (Protobuf.populate: every Proto* class of
/// OpenApiCommonMessages and OpenApiMessages; ProtoMessage itself has payloadType 0 there). Any other
/// type makes Protobuf.get raise IndexError, which is fatal in Python.
pub fn known_payload_type(t: u32) -> bool {
    t == 0 || t == ERROR_RES || t == HEARTBEAT || (2100..=2188).contains(&t)
}

/// One request to put on the wire (through the rate-limited queue).
#[derive(Debug, Clone, PartialEq)]
pub struct Request {
    /// the Python class name (timeout messages, the equivalence harness)
    pub name: &'static str,
    pub payload_type: u32,
    pub payload: Vec<u8>,
    /// no reply within RESPONSE_TIMEOUT_S: fatal (auth, symbol list) or only logged (subscriptions)
    pub fatal_on_timeout: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Action {
    Send(Request),
    /// on_fatal(reason): exit 1
    Fatal(String),
    /// on_token_error(reason): explain what the restart will use, then exit 1
    TokenError(String),
}

/// A complete frame: 4-byte big-endian length + ProtoMessage.
pub fn frame(payload_type: u32, payload: Vec<u8>, client_msg_id: Option<String>) -> Vec<u8> {
    let m = ProtoMessage { payload_type, payload: Some(payload), client_msg_id };
    let body = m.encode_to_vec();
    let mut out = Vec::with_capacity(body.len() + 4);
    out.extend_from_slice(&(body.len() as u32).to_be_bytes());
    out.extend_from_slice(&body);
    out
}

/// ProtoHeartbeatEvent() serialises to nothing (payloadType is a default, not set).
pub fn heartbeat_frame() -> Vec<u8> {
    frame(HEARTBEAT, Vec::new(), None)
}

pub struct Session {
    account: i64,
    client_id: String,
    client_secret: String,
    access_token: String,
    token_fp: String,
    symbols: Vec<String>,
    /// name -> id, config order (a Python dict)
    symbol_ids: Vec<(String, i64)>,
    symbol_names: HashMap<i64, String>,
}

impl Session {
    pub fn new(account: i64, client_id: &str, client_secret: &str, access_token: &str, token_fp: &str, symbols: &[String]) -> Self {
        Session {
            account,
            client_id: client_id.into(),
            client_secret: client_secret.into(),
            access_token: access_token.into(),
            token_fp: token_fp.into(),
            symbols: symbols.to_vec(),
            symbol_ids: Vec::new(),
            symbol_names: HashMap::new(),
        }
    }

    /// _on_connected: application auth (the heartbeat timer is the driver's).
    pub fn on_connected(&mut self) -> Vec<Action> {
        log::info("Connected to cTrader, sending application auth", &[]);
        let req = ProtoOaApplicationAuthReq { payload_type: None, client_id: self.client_id.clone(), client_secret: self.client_secret.clone() };
        vec![send("ProtoOAApplicationAuthReq", pt(ProtoOaPayloadType::ProtoOaApplicationAuthReq), req.encode_to_vec(), true)]
    }

    /// _on_message for one ProtoMessage (already unframed): decode the payload and handle it.
    pub fn on_message(&mut self, payload_type: u32, payload: &[u8], core: &mut Core) -> Vec<Action> {
        if !known_payload_type(payload_type) {
            return vec![Action::Fatal(format!("IndexError: Invalid payload: {}", payload_type))];
        }
        match self.handle(payload_type, payload, core) {
            Ok(a) => a,
            Err(e) => {
                log::error("Error handling cTrader message", &[("err", log::V::Str(e.clone()))]);
                vec![Action::Fatal(e)]
            }
        }
    }

    fn handle(&mut self, t: u32, p: &[u8], core: &mut Core) -> Result<Vec<Action>, String> {
        use ProtoOaPayloadType as T;
        let mut out = Vec::new();
        if t == pt(T::ProtoOaApplicationAuthRes) {
            decode::<ProtoOaApplicationAuthRes>(p, "ProtoOAApplicationAuthRes")?;
            log::info("Application authorized, sending account auth", &[]);
            let req = ProtoOaAccountAuthReq { payload_type: None, ctid_trader_account_id: self.account, access_token: self.access_token.clone() };
            out.push(send("ProtoOAAccountAuthReq", pt(T::ProtoOaAccountAuthReq), req.encode_to_vec(), true));
        } else if t == pt(T::ProtoOaAccountAuthRes) {
            decode::<ProtoOaAccountAuthRes>(p, "ProtoOAAccountAuthRes")?;
            log::info("Account authorized, loading symbol list", &[]);
            let req = ProtoOaSymbolsListReq { payload_type: None, ctid_trader_account_id: self.account, include_archived_symbols: None };
            out.push(send("ProtoOASymbolsListReq", pt(T::ProtoOaSymbolsListReq), req.encode_to_vec(), true));
        } else if t == pt(T::ProtoOaSymbolsListRes) {
            let res = decode::<ProtoOaSymbolsListRes>(p, "ProtoOASymbolsListRes")?;
            self.resolve_symbols(&res)?;
            out.extend(self.subscribe());
        } else if t == pt(T::ProtoOaDepthEvent) {
            let ev = decode::<ProtoOaDepthEvent>(p, "ProtoOADepthEvent")?;
            match i64::try_from(ev.symbol_id).ok().and_then(|id| self.symbol_names.get(&id)) {
                None => log::warn(&format!("Depth event for unknown symbol id {}", ev.symbol_id), &[]),
                Some(name) => core.on_depth(&ev, name)?,
            }
        } else if t == pt(T::ProtoOaSpotEvent) {
            let ev = decode::<ProtoOaSpotEvent>(p, "ProtoOASpotEvent")?;
            if let Some(name) = self.symbol_names.get(&ev.symbol_id) {
                core.on_spot(&ev, name);
            }
        } else if t == pt(T::ProtoOaErrorRes) || t == ERROR_RES {
            let (code, desc) = if t == ERROR_RES {
                let e = decode::<ProtoErrorRes>(p, "ProtoErrorRes")?;
                (e.error_code, e.description.unwrap_or_default())
            } else {
                let e = decode::<ProtoOaErrorRes>(p, "ProtoOAErrorRes")?;
                (e.error_code, e.description.unwrap_or_default())
            };
            let reason = format!("cTrader error {}: {}", code, desc);
            if TOKEN_ERROR_CODES.contains(&code.as_str()) {
                out.push(Action::TokenError(format!("access token {} rejected, {}", self.token_fp, reason)));
            } else {
                out.push(Action::Fatal(reason));
            }
        } else if t == pt(T::ProtoOaAccountsTokenInvalidatedEvent) {
            let ev = decode::<ProtoOaAccountsTokenInvalidatedEvent>(p, "ProtoOAAccountsTokenInvalidatedEvent")?;
            let ids = &ev.ctid_trader_account_ids;
            if ids.is_empty() || ids.contains(&self.account) {
                let reason = ev.reason.filter(|r| !r.is_empty()).unwrap_or_else(|| "none given".into());
                out.push(Action::TokenError(format!("access token {} invalidated by cTrader (reason: {})", self.token_fp, reason)));
            } else {
                let shown: Vec<String> = ids.iter().map(|i| i.to_string()).collect();
                log::info(&format!("Token invalidated for other accounts [{}], not ours", shown.join(", ")), &[]);
            }
        } else if t == pt(T::ProtoOaAccountDisconnectEvent) {
            let ev = decode::<ProtoOaAccountDisconnectEvent>(p, "ProtoOAAccountDisconnectEvent")?;
            if ev.ctid_trader_account_id == self.account {
                out.push(Action::TokenError("cTrader dropped the account session (ProtoOAAccountDisconnectEvent)".into()));
            }
        } else if t == pt(T::ProtoOaClientDisconnectEvent) {
            let ev = decode::<ProtoOaClientDisconnectEvent>(p, "ProtoOAClientDisconnectEvent")?;
            let reason = ev.reason.filter(|r| !r.is_empty()).unwrap_or_else(|| "no reason given".into());
            out.push(Action::Fatal(format!("cTrader is closing the connection: {}", reason)));
        }
        // every other known type (heartbeats, subscribe responses, ...) is ignored, as in Python
        Ok(out)
    }

    /// _resolve_symbols: map the configured names to symbol ids (last duplicate name wins, a dict).
    fn resolve_symbols(&mut self, res: &ProtoOaSymbolsListRes) -> Result<(), String> {
        let mut available: HashMap<&str, i64> = HashMap::new();
        for s in &res.symbol {
            available.insert(s.symbol_name.as_deref().unwrap_or(""), s.symbol_id);
        }
        for name in &self.symbols {
            let Some(&id) = available.get(name.as_str()) else {
                return Err(format!("RuntimeError: Symbol {} not found on this account", py_repr_str(name)));
            };
            match self.symbol_ids.iter_mut().find(|(n, _)| n == name) {
                Some(e) => e.1 = id,
                None => self.symbol_ids.push((name.clone(), id)),
            }
            self.symbol_names.insert(id, name.clone());
        }
        // Python logs the dict repr, e.g. {'XAUUSD': 41}
        let shown: Vec<String> = self.symbol_ids.iter().map(|(n, i)| format!("{}: {}", py_repr_str(n), i)).collect();
        log::info(&format!("Resolved symbols: {}{}{}", LBRACE, shown.join(", "), RBRACE), &[]);
        Ok(())
    }

    /// _subscribe_depth: depth quotes, then spots with timestamps.
    fn subscribe(&self) -> Vec<Action> {
        let ids: Vec<i64> = self.symbol_ids.iter().map(|(_, i)| *i).collect();
        let depth = ProtoOaSubscribeDepthQuotesReq { payload_type: None, ctid_trader_account_id: self.account, symbol_id: ids.clone() };
        let spots = ProtoOaSubscribeSpotsReq {
            payload_type: None,
            ctid_trader_account_id: self.account,
            symbol_id: ids,
            subscribe_to_spot_timestamp: Some(true),
        };
        let names: Vec<String> = self.symbol_ids.iter().map(|(n, _)| py_repr_str(n)).collect();
        log::info(&format!("Subscribed to depth and spots for [{}]", names.join(", ")), &[]);
        vec![
            send("ProtoOASubscribeDepthQuotesReq", pt(ProtoOaPayloadType::ProtoOaSubscribeDepthQuotesReq), depth.encode_to_vec(), false),
            send("ProtoOASubscribeSpotsReq", pt(ProtoOaPayloadType::ProtoOaSubscribeSpotsReq), spots.encode_to_vec(), false),
        ]
    }

    pub fn symbol_names(&self) -> &HashMap<i64, String> {
        &self.symbol_names
    }
}

const LBRACE: char = '\u{7b}';
const RBRACE: char = '\u{7d}';

fn send(name: &'static str, payload_type: u32, payload: Vec<u8>, fatal_on_timeout: bool) -> Action {
    Action::Send(Request { name, payload_type, payload, fatal_on_timeout })
}

fn decode<M: Message + Default>(p: &[u8], name: &str) -> Result<M, String> {
    M::decode(p).map_err(|_| format!("DecodeError: Error parsing message with type {}: Wire format was corrupt", py_repr_str(name)))
}

/// Split one complete frame off the front of `buf`: Ok(Some(body)), Ok(None) if incomplete,
/// Err(reason) for a frame longer than MAX_LENGTH (Twisted drops the connection).
pub fn take_frame(buf: &mut bytes::BytesMut) -> Result<Option<bytes::Bytes>, String> {
    if buf.len() < 4 {
        return Ok(None);
    }
    let n = u32::from_be_bytes([buf[0], buf[1], buf[2], buf[3]]) as usize;
    if n > MAX_LENGTH {
        return Err(format!("frame of {} bytes exceeds MAX_LENGTH {}", n, MAX_LENGTH));
    }
    if buf.len() < 4 + n {
        buf.reserve(4 + n - buf.len());
        return Ok(None);
    }
    let _ = buf.split_to(4);
    Ok(Some(buf.split_to(n).freeze()))
}

/// Decode the outer ProtoMessage of a frame body.
pub fn unwrap_message(body: &[u8]) -> Result<ProtoMessage, String> {
    ProtoMessage::decode(body).map_err(|_| format!("Error parsing message with type {}", py_repr_str("ProtoMessage")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn payload_type_table_matches_the_schema() {
        for t in 2100..=2188u32 {
            assert!(ProtoOaPayloadType::try_from(t as i32).is_ok(), "{}", t);
        }
        assert!(ProtoOaPayloadType::try_from(2189).is_err());
        assert!(known_payload_type(51) && known_payload_type(50) && known_payload_type(0));
        assert!(!known_payload_type(5) && !known_payload_type(2189) && !known_payload_type(2099));
    }

    #[test]
    fn heartbeat_frame_is_the_python_bytes() {
        // ProtoMessage(payload=b"", payloadType=51).SerializeToString() is 08 33 12 00
        assert_eq!(heartbeat_frame(), vec![0, 0, 0, 4, 0x08, 0x33, 0x12, 0x00]);
    }
}
