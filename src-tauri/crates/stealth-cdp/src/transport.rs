//! Async WebSocket JSON-RPC multiplexer for Chrome DevTools Protocol (CDP).
//!
//! Deliberately never sends `Runtime.enable` or `Console.enable` to avoid
//! V8 inspector side-effects detected by anti-bot suites (`rebrowser-bot-detector`,
//! Cloudflare Turnstile, DataDome, etc.).

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::sync::{broadcast, mpsc, oneshot, Mutex};
use tokio_tungstenite::tungstenite::Message;

#[derive(Debug, Clone)]
pub struct CdpEvent {
    pub session_id: Option<String>,
    pub method: String,
    pub params: Value,
}

type PendingMap = Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>>;

#[derive(Clone)]
pub struct CdpTransport {
    next_id: Arc<AtomicU64>,
    tx: mpsc::UnboundedSender<String>,
    pending: PendingMap,
    events: broadcast::Sender<CdpEvent>,
}

pub fn is_blocked_stealth_method(method: &str) -> bool {
    matches!(method, "Runtime.enable" | "Console.enable")
}

impl CdpTransport {
    pub async fn connect(ws_url: &str) -> Result<Self, String> {
        let (ws_stream, _) = tokio_tungstenite::connect_async(ws_url)
            .await
            .map_err(|e| format!("CDP WebSocket connect failed ({ws_url}): {e}"))?;

        let (mut write, mut read) = ws_stream.split();
        let (tx, mut rx) = mpsc::unbounded_channel::<String>();
        let pending: PendingMap = Arc::new(Mutex::new(HashMap::new()));
        let (events, _) = broadcast::channel::<CdpEvent>(1024);

        // Writer task
        tokio::spawn(async move {
            while let Some(msg) = rx.recv().await {
                if write.send(Message::Text(msg.into())).await.is_err() {
                    break;
                }
            }
        });

        // Reader task
        let pending_reader = Arc::clone(&pending);
        let events_reader = events.clone();
        tokio::spawn(async move {
            while let Some(frame) = read.next().await {
                let text = match frame {
                    Ok(Message::Text(t)) => t,
                    Ok(Message::Close(_)) | Err(_) => break,
                    _ => continue,
                };
                let Ok(val) = serde_json::from_str::<Value>(&text) else {
                    continue;
                };
                if let Some(id) = val.get("id").and_then(|v| v.as_u64()) {
                    let waiter = { pending_reader.lock().await.remove(&id) };
                    if let Some(reply_tx) = waiter {
                        if let Some(err) = val.get("error") {
                            let _ = reply_tx.send(Err(err.to_string()));
                        } else {
                            let result = val.get("result").cloned().unwrap_or(Value::Null);
                            let _ = reply_tx.send(Ok(result));
                        }
                    }
                } else if let Some(method) = val.get("method").and_then(|v| v.as_str()) {
                    let evt = CdpEvent {
                        session_id: val
                            .get("sessionId")
                            .and_then(|v| v.as_str())
                            .map(ToOwned::to_owned),
                        method: method.to_owned(),
                        params: val.get("params").cloned().unwrap_or(Value::Null),
                    };
                    let _ = events_reader.send(evt);
                }
            }
            // Fail all remaining waiters on disconnect
            let mut map = pending_reader.lock().await;
            for (_, waiter) in map.drain() {
                let _ = waiter.send(Err("CDP WebSocket disconnected".to_owned()));
            }
        });

        Ok(Self {
            next_id: Arc::new(AtomicU64::new(1)),
            tx,
            pending,
            events,
        })
    }

    pub fn subscribe(&self) -> broadcast::Receiver<CdpEvent> {
        self.events.subscribe()
    }

    pub async fn send(
        &self,
        method: &str,
        params: Value,
        session_id: Option<&str>,
    ) -> Result<Value, String> {
        // Hard stealth guardrail: never allow global Runtime.enable or Console.enable
        if is_blocked_stealth_method(method) {
            return Err(format!(
                "Stealth guardrail blocked {method} (causes V8 inspector anti-bot leaks)"
            ));
        }

        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let mut payload = json!({
            "id": id,
            "method": method,
            "params": params,
        });
        if let Some(sid) = session_id {
            payload["sessionId"] = Value::String(sid.to_owned());
        }

        let (reply_tx, reply_rx) = oneshot::channel();
        {
            self.pending.lock().await.insert(id, reply_tx);
        }

        let serialized = payload.to_string();
        if self.tx.send(serialized).is_err() {
            self.pending.lock().await.remove(&id);
            return Err("CDP transport closed".to_owned());
        }

        reply_rx
            .await
            .map_err(|_| "CDP reply channel dropped".to_owned())?
    }
}
