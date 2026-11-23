//! bn-collector: Binance USD-M futures collector publishing to NATS JetStream, a drop-in for the
//! Python binance_collector in SINK=bus mode (same subjects, envelopes, payloads, OPS events).

pub mod app;
pub mod book;
pub mod bus;
pub mod config;
pub mod core;
pub mod event;
pub mod log;
pub mod nats;
pub mod parse;
pub mod pyjson;
