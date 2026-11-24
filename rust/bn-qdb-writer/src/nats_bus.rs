//! `Bus` over async-nats: a durable pull consumer on the stream (created on first start with the
//! configured start policy; an existing durable keeps its cursor).

use crate::bus::{ack_meta, Acks, Bus, BusMsg, ConsumerState};
use crate::config::{Config, Deliver};
use crate::log;
use async_nats::jetstream::{self, consumer::pull, consumer::AckPolicy, consumer::DeliverPolicy};
use async_nats::{HeaderMap, Subject};
use futures_util::StreamExt;
use std::time::Duration;

pub struct NatsBus {
    pub client: async_nats::Client,
    js: jetstream::Context,
    stream: jetstream::stream::Stream,
    consumer: jetstream::consumer::PullConsumer,
    msgs: Option<pull::Stream>,
    cfg: Config,
    ack_all: bool,
    reject_subject: String,
}

fn consumer_config(cfg: &Config, deliver: DeliverPolicy) -> pull::Config {
    pull::Config {
        durable_name: Some(cfg.durable.clone()),
        name: Some(cfg.durable.clone()),
        description: Some(format!("bn-qdb-writer: {} -> QuestDB (rust/bn-qdb-writer)", cfg.stream)),
        deliver_policy: deliver,
        ack_policy: if cfg.ack_all { AckPolicy::All } else { AckPolicy::Explicit },
        ack_wait: Duration::from_secs_f64(cfg.ack_wait_s),
        max_deliver: -1,
        max_ack_pending: cfg.max_ack_pending,
        ..Default::default()
    }
}

impl NatsBus {
    /// Connect, find the stream and get or create the durable. Err = fatal (exit 2).
    pub async fn connect(cfg: &Config) -> Result<NatsBus, String> {
        let client = async_nats::ConnectOptions::new()
            .name(cfg.client_name())
            .connection_timeout(Duration::from_secs(3))
            .max_reconnects(None)
            .retry_on_initial_connect()
            .event_callback(|ev| async move {
                match ev {
                    async_nats::Event::Disconnected => log::warn("NATS disconnected"),
                    async_nats::Event::Connected => log::info("NATS connected"),
                    _ => {}
                }
            })
            .connect(cfg.nats_url.as_str())
            .await
            .map_err(|e| format!("cannot connect to NATS: {}", e))?;
        let js = jetstream::new(client.clone());
        let mut stream = loop {
            match js.get_stream(&cfg.stream).await {
                Ok(s) => break s,
                Err(e) if e.to_string().contains("not found") => {
                    return Err(format!("stream {} does not exist: run `python -m dataplane provision`", cfg.stream))
                }
                Err(e) => {
                    log::warn(&format!("cannot read stream {} ({}), retrying", cfg.stream, e));
                    tokio::time::sleep(Duration::from_secs(2)).await;
                }
            }
        };
        let _ = stream.info().await;
        let consumer = Self::get_or_create(&stream, cfg).await?;
        let ack_all = consumer.cached_info().config.ack_policy == AckPolicy::All;
        if ack_all != cfg.ack_all {
            log::warn(&format!(
                "durable {}/{} exists with ack_policy {:?}; using it (BN_ACK_POLICY only applies on creation)",
                cfg.stream,
                cfg.durable,
                consumer.cached_info().config.ack_policy
            ));
        }
        Ok(NatsBus {
            client,
            js,
            stream,
            consumer,
            msgs: None,
            cfg: cfg.clone(),
            ack_all,
            reject_subject: cfg.reject_subject(),
        })
    }

    async fn get_or_create(stream: &jetstream::stream::Stream, cfg: &Config) -> Result<jetstream::consumer::PullConsumer, String> {
        match stream.get_consumer::<pull::Config>(&cfg.durable).await {
            Ok(c) => {
                log::info(&format!("durable {}/{} exists: resuming from its cursor", cfg.stream, cfg.durable));
                return Ok(c);
            }
            Err(e) if e.to_string().contains("not found") => {}
            Err(e) => return Err(format!("cannot read durable {}/{}: {}", cfg.stream, cfg.durable, e)),
        }
        let deliver = match cfg.deliver {
            Deliver::New => DeliverPolicy::New,
            Deliver::All => DeliverPolicy::All,
            Deliver::Last => DeliverPolicy::Last,
        };
        log::info(&format!("creating durable {}/{} (deliver {:?})", cfg.stream, cfg.durable, cfg.deliver));
        stream
            .create_consumer(consumer_config(cfg, deliver))
            .await
            .map_err(|e| format!("cannot create durable {}/{}: {}", cfg.stream, cfg.durable, e))
    }

    async fn messages(&mut self) -> Result<&mut pull::Stream, String> {
        if self.msgs.is_none() {
            let s = self
                .consumer
                .stream()
                .max_messages_per_batch(self.cfg.fetch_batch)
                .expires(Duration::from_secs(5))
                .heartbeat(Duration::from_secs(2))
                .messages()
                .await
                .map_err(|e| format!("cannot start the pull: {}", e))?;
            self.msgs = Some(s);
        }
        Ok(self.msgs.as_mut().unwrap())
    }
}

impl Bus for NatsBus {
    async fn recv(&mut self, timeout: Duration) -> Result<Option<BusMsg>, String> {
        let s = self.messages().await?;
        match tokio::time::timeout(timeout, s.next()).await {
            Err(_) => Ok(None),
            Ok(None) => {
                self.msgs = None; // the pull ended: start a new one next time
                Err("pull stream ended".into())
            }
            Ok(Some(Err(e))) => {
                let text = e.to_string();
                if matches!(e.kind(), pull::MessagesErrorKind::ConsumerDeleted) {
                    self.msgs = None;
                    self.consumer = Self::get_or_create(&self.stream, &self.cfg).await?;
                }
                Err(text)
            }
            Ok(Some(Ok(m))) => {
                let m = m.message;
                let meta = m.reply.as_ref().and_then(|r| ack_meta(r)).unwrap_or_default();
                Ok(Some(BusMsg { data: m.payload, subject: m.subject, reply: m.reply, meta }))
            }
        }
    }

    async fn ack(&mut self, acks: Acks) -> Result<(), String> {
        match acks {
            Acks::Last(None) => Ok(()),
            Acks::Last(Some(reply)) => {
                // double ack: the server confirms, so the ack floor has moved when this returns
                match tokio::time::timeout(Duration::from_secs(5), self.client.request(reply, "+ACK".into())).await {
                    Ok(Ok(_)) => Ok(()),
                    Ok(Err(e)) => Err(format!("ack failed: {}", e)),
                    Err(_) => Err("ack not confirmed within 5 s".into()),
                }
            }
            Acks::Each(v) => {
                for reply in v {
                    self.client.publish(reply, "+ACK".into()).await.map_err(|e| format!("ack failed: {}", e))?;
                }
                self.client.flush().await.map_err(|e| format!("ack flush failed: {}", e))
            }
        }
    }

    async fn reject(&mut self, msg: &BusMsg, reason: &str) -> Result<(), String> {
        let mut h = HeaderMap::new();
        let reason: String = reason.chars().take(200).collect();
        h.insert("Reject-Reason", reason.as_str());
        h.insert("Reject-Subject", msg.subject.as_str());
        let subject: Subject = self.reject_subject.clone().into();
        let ack = self
            .js
            .publish_with_headers(subject, h, msg.data.clone())
            .await
            .map_err(|e| format!("cannot publish reject: {}", e))?;
        ack.await.map_err(|e| format!("reject not acknowledged: {}", e))?;
        Ok(())
    }

    async fn state(&mut self) -> Result<ConsumerState, String> {
        let info = self.consumer.info().await.map_err(|e| e.to_string())?;
        let age = info.ack_floor.last_active.map(|t| {
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64();
            let at = t.unix_timestamp_nanos() as f64 / 1e9;
            crate::metrics::round(now - at, 1)
        });
        Ok(ConsumerState {
            num_pending: info.num_pending,
            num_ack_pending: info.num_ack_pending as u64,
            num_redelivered: info.num_redelivered as u64,
            ack_floor_age_s: age,
        })
    }

    async fn skip_to_end(&mut self) -> Result<Option<(u64, u64)>, String> {
        self.msgs = None; // unsubscribe: whatever was prefetched is part of the skipped range
        let floor = self.consumer.info().await.map_err(|e| format!("consumer info: {}", e))?.ack_floor.stream_sequence;
        let last = self.stream.info().await.map_err(|e| format!("stream info: {}", e))?.state.last_sequence;
        self.stream
            .delete_consumer(&self.cfg.durable)
            .await
            .map_err(|e| format!("cannot delete durable {}: {}", self.cfg.durable, e))?;
        let mut cfg = self.cfg.clone();
        cfg.ack_all = self.ack_all; // keep the policy in use
        // a few attempts; if all fail, recv() sees "consumer deleted" and get_or_create() makes a
        // fresh durable with the configured start policy (default new), which also skips the backlog
        let mut delay = 1.0;
        let mut attempt = 0;
        self.consumer = loop {
            attempt += 1;
            match self
                .stream
                .create_consumer(consumer_config(&cfg, DeliverPolicy::ByStartSequence { start_sequence: last + 1 }))
                .await
            {
                Ok(c) => break c,
                Err(e) if attempt >= 6 => return Err(format!("cannot re-create durable {} after the skip: {}", cfg.durable, e)),
                Err(e) => {
                    log::error(&format!("cannot re-create durable {} after the skip ({}), retrying", cfg.durable, e));
                    tokio::time::sleep(Duration::from_secs_f64(delay)).await;
                    delay = f64::min(delay * 2.0, 8.0);
                }
            }
        };
        Ok(if last > floor { Some((floor + 1, last)) } else { None })
    }

    fn ack_all(&self) -> bool {
        self.ack_all
    }

    async fn close(&mut self) {
        self.msgs = None;
        let _ = tokio::time::timeout(Duration::from_secs(2), self.client.flush()).await;
    }
}
