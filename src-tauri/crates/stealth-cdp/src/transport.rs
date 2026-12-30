//! Async WebSocket JSON-RPC multiplexer for Chrome DevTools Protocol (CDP).
//!
//! Deliberately never sends `Runtime.enable` or `Console.enable` to avoid
//! V8 inspector side-effects detected by anti-bot suites (`rebrowser-bot-detector`,
//! Cloudflare Turnstile, DataDome, etc.).

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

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

/// A command the browser has not answered in this time never will be.
pub const COMMAND_TIMEOUT: Duration = Duration::from_secs(30);
/// What a command fails with once the browser is gone; the pool then starts a new one.
pub const BROWSER_GONE: &str = "browser_gone";

type Taps = Arc<std::sync::Mutex<Vec<mpsc::UnboundedSender<Arc<CdpEvent>>>>>;
type PendingMap = Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>>;

#[derive(Clone)]
pub struct CdpTransport {
    next_id: Arc<AtomicU64>,
    tx: mpsc::UnboundedSender<String>,
    pending: PendingMap,
    events: broadcast::Sender<CdpEvent>,
    taps: Taps,
    closed: Arc<AtomicBool>,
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
        let taps = Taps::default();
        let closed = Arc::new(AtomicBool::new(false));
        let (taps_reader, closed_reader) = (Arc::clone(&taps), Arc::clone(&closed));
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
                    if let Ok(mut taps) = taps_reader.lock() {
                        if !taps.is_empty() {
                            let shared = Arc::new(evt.clone());
                            taps.retain(|tap| tap.send(Arc::clone(&shared)).is_ok());
                        }
                    }
                    let _ = events_reader.send(evt);
                }
            }
            // Fail all remaining waiters on disconnect
            let mut map = pending_reader.lock().await;
            // Set under the lock, so that no command can be added after the last ones were failed.
            closed_reader.store(true, Ordering::Release);
            for (_, waiter) in map.drain() {
                let _ = waiter.send(Err(BROWSER_GONE.to_owned()));
            }
            drop(map);
            if let Ok(mut taps) = taps_reader.lock() {
                taps.clear(); // the listeners' channels end
            }
        });

        Ok(Self {
            next_id: Arc::new(AtomicU64::new(1)),
            tx,
            pending,
            events,
            taps,
            closed,
        })
    }

    pub fn subscribe(&self) -> broadcast::Receiver<CdpEvent> {
        self.events.subscribe()
    }

    /// Every event from now on, in order and without loss. `subscribe` drops events when a listener falls behind,
    /// and a lost `Fetch.requestPaused` leaves its request hanging for good.
    pub fn tap(&self) -> mpsc::UnboundedReceiver<Arc<CdpEvent>> {
        let (tx, rx) = mpsc::unbounded_channel();
        if let Ok(mut taps) = self.taps.lock() {
            if !self.is_closed() {
                taps.push(tx);
            }
        }
        rx
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::Acquire)
    }

    /// Send a command whose answer does not matter.
    pub fn post(&self, method: &str, params: Value, session_id: Option<&str>) {
        if is_blocked_stealth_method(method) {
            return;
        }
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let mut payload = json!({ "id": id, "method": method, "params": params });
        if let Some(sid) = session_id {
            payload["sessionId"] = Value::String(sid.to_owned());
        }
        let _ = self.tx.send(payload.to_string());
    }

    /// Hand an event to the listeners, as the browser would.
    #[cfg(test)]
    pub(crate) fn deliver(&self, event: CdpEvent) {
        let event = Arc::new(event);
        self.taps.lock().unwrap().retain(|tap| tap.send(Arc::clone(&event)).is_ok());
    }

    /// Create an in-memory mock transport for deterministic offline protocol tests.
    /// Returns `(transport, outbound_rx, event_tx)` where the test can inspect outgoing
    /// JSON-RPC frames and push simulated CDP responses/events.
    pub fn new_mock() -> (
        Self,
        mpsc::UnboundedReceiver<String>,
        broadcast::Sender<CdpEvent>,
        PendingMap,
    ) {
        let (tx, rx) = mpsc::unbounded_channel::<String>();
        let pending: PendingMap = Arc::new(Mutex::new(HashMap::new()));
        let (events, _) = broadcast::channel::<CdpEvent>(256);
        let transport = Self {
            next_id: Arc::new(AtomicU64::new(1)),
            tx,
            pending: Arc::clone(&pending),
            events: events.clone(),
            taps: Taps::default(),
            closed: Arc::new(AtomicBool::new(false)),
        };
        (transport, rx, events, pending)
    }

    /// Resolve a pending mock request by `id` (used in offline protocol unit tests).
    pub async fn resolve_mock(pending: &PendingMap, id: u64, res: Result<Value, String>) {
        if let Some(waiter) = pending.lock().await.remove(&id) {
            let _ = waiter.send(res);
        }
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
            let mut pending = self.pending.lock().await;
            if self.is_closed() {
                return Err(BROWSER_GONE.to_owned());
            }
            pending.insert(id, reply_tx);
        }

        let serialized = payload.to_string();
        if self.tx.send(serialized).is_err() {
            self.pending.lock().await.remove(&id);
            return Err(BROWSER_GONE.to_owned());
        }

        match tokio::time::timeout(COMMAND_TIMEOUT, reply_rx).await {
            Ok(reply) => reply.map_err(|_| BROWSER_GONE.to_owned())?,
            Err(_) => {
                self.pending.lock().await.remove(&id);
                Err(format!("{method} was not answered in {}s", COMMAND_TIMEOUT.as_secs()))
            }
        }
    }
}
