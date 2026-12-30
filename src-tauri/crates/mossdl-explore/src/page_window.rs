//! Wave 7 Rust Page Window (`page_window_open`, `page_window_look`, `page_window_do`)
//! on the shared `mossdl_stealth_cdp::pool`.
//!
//! Security & UX invariants (matching `engine/page_window.py`):
//! - Viewport 1100x720, JPEG q=70, 150ms long-poll, RECENT=12 frames.
//! - Zero keyboard input (no passwords ever pass through).
//! - Pure-Rust 60x60px pixel-shift diff (`region_moved`) via `image` crate — aborts shifted
//!   clicks with `notice: "changed"` without running untrusted page canvas JS.
//! - Same-site/expected-link guard + `PageGuard` adblock; advert popups emit `notice: "advert_closed"`.
//! - 45s unwatched / 15m max lifetime reaper; 10m in-memory `PageWindowFind`.

use std::collections::BTreeMap;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use base64::Engine as _;
use mossdl_stealth_cdp::guard::{GuardConfig, PageGuard};
use mossdl_stealth_cdp::pool::{self, SolverPool};
use mossdl_stealth_cdp::proxy::browser_proxy;
use mossdl_stealth_cdp::request::CancelToken;
use serde_json::{json, Value};
use tokio::sync::{mpsc, Notify};
use url::Url;

use crate::host_deps::{ExploreHostDeps, ExploreOutcome, ExploreRoute};
use crate::session::{ExploreAuth, ExploreSessionState, PageWindowFind};

pub const VIEWPORT_WIDTH: u32 = 1100;
pub const VIEWPORT_HEIGHT: u32 = 720;
pub const LOOK_WAIT: Duration = Duration::from_millis(150);
pub const UNWATCHED_LIMIT: Duration = Duration::from_secs(45);
pub const LONGEST_LIMIT: Duration = Duration::from_secs(15 * 60);
pub const REDRAW_ACTIVE: Duration = Duration::from_millis(400);
pub const REDRAW_IDLE: Duration = Duration::from_millis(1500);
pub const RECENT_FRAMES: usize = 12;

const LINK_AT_JS: &str = "((x, y) => { const a = document.elementFromPoint(x, y)?.closest('a[href]'); return a ? a.href : ''; })";

#[derive(Debug, Clone)]
enum WindowAction {
    Press { x: f64, y: f64, picture: Vec<u8> },
    Scroll { x: f64, y: f64, by: f64 },
    Back,
}

struct WindowState {
    state: String,
    reason: String,
    notice: Option<String>,
    version: u64,
    host: String,
    picture: Vec<u8>,
    recent: BTreeMap<u64, Vec<u8>>,
    can_go_back: bool,
    found: Option<(String, String)>,
    seen_at: Instant,
    opened_at: Instant,
}

pub struct PageWindowSession {
    pub id: String,
    pub url: String,
    pub referer: String,
    inner: Mutex<WindowState>,
    changed: Condvar,
    actions_tx: Mutex<Option<mpsc::UnboundedSender<WindowAction>>>,
    ending: Arc<Notify>,
    cancel: CancelToken,
}

impl PageWindowSession {
    fn new(url: String, referer: String) -> Arc<Self> {
        let host = Url::parse(&url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
        let now = Instant::now();
        let id = format!(
            "pw-{:x}-{:x}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos(),
            std::process::id()
        );
        Arc::new(Self {
            id,
            url,
            referer,
            inner: Mutex::new(WindowState {
                state: "opening".to_string(),
                reason: String::new(),
                notice: None,
                version: 0,
                host,
                picture: Vec::new(),
                recent: BTreeMap::new(),
                can_go_back: false,
                found: None,
                seen_at: now,
                opened_at: now,
            }),
            changed: Condvar::new(),
            actions_tx: Mutex::new(None),
            ending: Arc::new(Notify::new()),
            cancel: CancelToken::default(),
        })
    }

    pub fn view(&self, known: u64, wait: Duration) -> Value {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.seen_at = Instant::now();
        let is_done = |s: &WindowState| s.version > known || matches!(s.state.as_str(), "found" | "closed" | "failed");
        if !is_done(&guard) && !wait.is_zero() {
            let (g, _) = self.changed.wait_timeout_while(guard, wait, |s| !is_done(s)).unwrap_or_else(|e| e.into_inner());
            guard = g;
        }
        guard.seen_at = Instant::now();
        let fresh = guard.version > known && !guard.picture.is_empty();
        let image = if fresh {
            let b64 = base64::engine::general_purpose::STANDARD.encode(&guard.picture);
            json!(format!("data:image/jpeg;base64,{b64}"))
        } else {
            Value::Null
        };
        let found = if guard.state == "found" {
            guard.found.as_ref().map(|(u, p)| json!({ "url": u, "page": p }))
        } else {
            None
        };
        json!({
            "session": self.id,
            "state": guard.state,
            "version": guard.version,
            "host": guard.host,
            "notice": guard.notice,
            "reason": guard.reason,
            "can_go_back": guard.can_go_back,
            "width": VIEWPORT_WIDTH,
            "height": VIEWPORT_HEIGHT,
            "found": found,
            "image": image,
        })
    }

    fn remembered(&self, version: u64) -> Option<Vec<u8>> {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        guard.recent.range(..=version).next_back().map(|(_, v)| v.clone())
    }

    fn tell(&self, notice: Option<&str>) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let next = notice.map(str::to_string);
        if guard.notice != next {
            guard.notice = next;
            guard.version += 1;
            self.changed.notify_all();
        }
    }

    pub fn end(&self, state: &str, reason: &str) {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if matches!(guard.state.as_str(), "found" | "closed" | "failed") {
            return;
        }
        guard.state = state.to_string();
        guard.reason = reason.to_string();
        guard.version += 1;
        drop(guard);
        self.cancel.cancel();
        self.ending.notify_waiters();
        self.changed.notify_all();
    }

    fn push_action(&self, action: WindowAction) -> bool {
        let open = self.inner.lock().unwrap_or_else(|e| e.into_inner()).state == "open";
        if !open {
            return false;
        }
        if let Some(tx) = self.actions_tx.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
            tx.send(action).is_ok()
        } else {
            false
        }
    }
}

/// Pure-Rust 60x60px pixel-shift detector (30px radius around `(x, y)`):
/// returns `true` if > 12% of pixels differ by > 10 in any RGB channel.
pub fn region_moved(before_jpeg: &[u8], after_jpeg: &[u8], x: f64, y: f64) -> bool {
    if before_jpeg == after_jpeg {
        return false;
    }
    let (Ok(img_a), Ok(img_b)) = (
        image::load_from_memory(before_jpeg),
        image::load_from_memory(after_jpeg),
    ) else {
        return false;
    };
    let a = img_a.to_rgb8();
    let b = img_b.to_rgb8();
    let (wa, ha) = a.dimensions();
    let (wb, hb) = b.dimensions();
    let reach: i32 = 30;
    let cx = x.round() as i32;
    let cy = y.round() as i32;
    let size = (reach * 2) as usize;
    let total = (size * size) as f64;
    let mut moved = 0usize;

    for dy in -reach..reach {
        for dx in -reach..reach {
            let px = cx + dx;
            let py = cy + dy;
            let pa = if px >= 0 && py >= 0 && (px as u32) < wa && (py as u32) < ha {
                a.get_pixel(px as u32, py as u32).0
            } else {
                [0, 0, 0]
            };
            let pb = if px >= 0 && py >= 0 && (px as u32) < wb && (py as u32) < hb {
                b.get_pixel(px as u32, py as u32).0
            } else {
                [0, 0, 0]
            };
            let diff = (pa[0] as i16 - pb[0] as i16)
                .abs()
                .max((pa[1] as i16 - pb[1] as i16).abs())
                .max((pa[2] as i16 - pb[2] as i16).abs());
            if diff > 10 {
                moved += 1;
            }
        }
    }
    (moved as f64) / total > 0.12
}

pub struct PageWindowRegistry {
    deps: Arc<dyn ExploreHostDeps>,
    session: Arc<ExploreSessionState>,
    current: Mutex<Option<Arc<PageWindowSession>>>,
}

impl PageWindowRegistry {
    pub fn new(deps: Arc<dyn ExploreHostDeps>, session: Arc<ExploreSessionState>) -> Self {
        Self {
            deps,
            session,
            current: Mutex::new(None),
        }
    }

    pub fn open(&self, url: &str, referer: &str) -> ExploreOutcome {
        let trimmed = url.trim();
        if !(trimmed.starts_with("http://") || trimmed.starts_with("https://")) {
            return ExploreOutcome::Handled(json!({ "error": "only a web page can be shown" }));
        }
        let route = self.deps.resolve_route();
        let proxy_url = match route {
            ExploreRoute::FallbackToPython { reason } => {
                return ExploreOutcome::fallback(format!("page_window_route:{reason}"));
            }
            ExploreRoute::Blocked { reason } => {
                return ExploreOutcome::Handled(json!({ "error": format!("route blocked: {reason}") }));
            }
            ExploreRoute::Direct => None,
            ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url),
        };

        let pool = match pool::shared() {
            Ok(p) => p,
            Err(e) => return ExploreOutcome::fallback(format!("page_window_pool:{e}")),
        };

        let win = PageWindowSession::new(trimmed.to_string(), referer.to_string());
        let session_id = win.id.clone();
        let prev = {
            let mut cur = self.current.lock().unwrap_or_else(|e| e.into_inner());
            cur.replace(Arc::clone(&win))
        };
        if let Some(old) = prev {
            old.end("closed", "another page was opened");
        }

        let deps = Arc::clone(&self.deps);
        let session = Arc::clone(&self.session);
        let rt = pool.runtime_handle();
        rt.spawn(async move {
            if let Err(err) = run_window_loop(pool, win.clone(), deps, session, proxy_url).await {
                win.end("failed", &err);
            } else {
                win.end("closed", "the browser closed");
            }
        });

        ExploreOutcome::Handled(json!({ "session": session_id }))
    }

    pub fn look(&self, session_id: &str, known: u64) -> Value {
        let cur = self.current.lock().unwrap_or_else(|e| e.into_inner()).clone();
        match cur {
            Some(w) if w.id == session_id => w.view(known, LOOK_WAIT),
            _ => json!({ "session": session_id, "state": "closed", "version": known, "reason": "replaced" }),
        }
    }

    pub fn do_action(&self, session_id: &str, action: &str, version: u64, x: f64, y: f64, by: f64) -> Value {
        let cur = self.current.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let Some(win) = cur.filter(|w| w.id == session_id) else {
            return json!({ "done": false });
        };
        if action == "close" {
            win.end("closed", "closed by the user");
            return json!({ "done": true });
        }
        if !matches!(action, "press" | "scroll" | "back") || !(0.0..=1.0).contains(&x) || !(0.0..=1.0).contains(&y) {
            return json!({ "done": false });
        }
        let px = x * f64::from(VIEWPORT_WIDTH);
        let py = y * f64::from(VIEWPORT_HEIGHT);
        let done = match action {
            "press" => match win.remembered(version) {
                Some(pic) => win.push_action(WindowAction::Press { x: px, y: py, picture: pic }),
                None => {
                    win.tell(Some("changed"));
                    false
                }
            },
            "scroll" => win.push_action(WindowAction::Scroll {
                x: px,
                y: py,
                by: by.clamp(-3000.0, 3000.0),
            }),
            "back" => win.push_action(WindowAction::Back),
            _ => false,
        };
        json!({ "done": done })
    }

    pub fn close_all(&self) {
        if let Some(w) = self.current.lock().unwrap_or_else(|e| e.into_inner()).take() {
            w.end("closed", "MossDL is closing");
        }
    }
}

async fn run_window_loop(
    pool: &'static Arc<SolverPool>,
    win: Arc<PageWindowSession>,
    deps: Arc<dyn ExploreHostDeps>,
    session: Arc<ExploreSessionState>,
    proxy_url: Option<String>,
) -> Result<(), String> {
    let pooled = pool.acquire_browser(&win.cancel, None).await?;
    let (proxy_server, proxy_auth) = match browser_proxy(proxy_url.as_deref())? {
        Some(bp) => (Some(bp.server), bp.auth),
        None => (None, None),
    };
    let ctx = pooled.browser.new_context(proxy_server.as_deref()).await?;
    let res = run_window_inner(&ctx, &win, &deps, &session, proxy_auth).await;
    let _ = ctx.close().await;
    res
}

async fn run_window_inner(
    ctx: &mossdl_stealth_cdp::StealthContext,
    win: &Arc<PageWindowSession>,
    deps: &Arc<dyn ExploreHostDeps>,
    session: &Arc<ExploreSessionState>,
    proxy_auth: Option<mossdl_stealth_cdp::ProxyAuth>,
) -> Result<(), String> {
    let (tx, mut rx) = mpsc::unbounded_channel::<WindowAction>();
    *win.actions_tx.lock().unwrap_or_else(|e| e.into_inner()) = Some(tx);

    let page = ctx.new_page(VIEWPORT_WIDTH, VIEWPORT_HEIGHT).await?;
    let auth = ExploreAuth::resolve(&win.url, None, deps.as_ref());
    let cookies = auth.parse_cookies();
    if !cookies.is_empty() {
        let cdp_cookies: Vec<Value> = cookies
            .iter()
            .map(|(n, v)| json!({ "name": n, "value": v, "url": win.url }))
            .collect();
        let _ = ctx.set_cookies(cdp_cookies).await;
    }

    let guard = PageGuard::start(
        page.transport(),
        page.target_id(),
        page.session_id(),
        ctx.id(),
        GuardConfig {
            page_url: win.url.clone(),
            allowed_hosts: Vec::new(),
            proxy_auth,
            gate: None,
            disable_adblock: false,
        },
    )
    .await?;

    let referer = if win.referer.is_empty() { None } else { Some(win.referer.as_str()) };
    if let Some(err) = page.navigate_with_referer(&win.url, referer).await? {
        return Err(err);
    }
    page.wait_for_link_stability(Duration::from_secs(5), Duration::from_millis(400), Duration::from_millis(150)).await;
    let ua = page.user_agent().await.unwrap_or_default();

    {
        let mut g = win.inner.lock().unwrap_or_else(|e| e.into_inner());
        if g.state != "opening" {
            return Ok(());
        }
        g.state = "open".to_string();
        g.version += 1;
        win.changed.notify_all();
    }

    let mut lively_until = Instant::now() + Duration::from_secs(5);
    let mut last_adverts = 0u32;

    loop {
        let (state, unwatched, too_long) = {
            let g = win.inner.lock().unwrap_or_else(|e| e.into_inner());
            (
                g.state.clone(),
                g.seen_at.elapsed() > UNWATCHED_LIMIT,
                g.opened_at.elapsed() > LONGEST_LIMIT,
            )
        };
        if state != "open" {
            return Ok(());
        }
        if unwatched {
            win.end("closed", "nobody is looking");
            return Ok(());
        }
        if too_long {
            win.end("closed", "open for too long");
            return Ok(());
        }

        // Check for captured downloads, plugin links, or advert closures.
        let (found_url, adverts_now) = {
            let seen = guard.shared.seen();
            let dl = seen.downloads.first().map(|d| d.url.clone());
            (dl, seen.adverts_opened)
        };
        if adverts_now > last_adverts {
            last_adverts = adverts_now;
            win.tell(Some("advert_closed"));
        }

        let current_url = page.url().await.unwrap_or_else(|_| win.url.clone());
        let known_plugin = current_url.split('#').next() != win.url.split('#').next()
            && deps.match_dedicated_plugin(&current_url).is_some();

        if let Some(addr) = found_url.or_else(|| if known_plugin { Some(current_url.clone()) } else { None }) {
            let mut c_map = BTreeMap::new();
            if let Ok(list) = ctx.cookies().await {
                for c in list {
                    if let (Some(n), Some(v)) = (c.get("name").and_then(Value::as_str), c.get("value").and_then(Value::as_str)) {
                        c_map.insert(n.to_string(), v.to_string());
                    }
                }
            }
            session.remember_page_window_find(PageWindowFind {
                address: addr.clone(),
                page: current_url.clone(),
                cookies: c_map,
                user_agent: ua.clone(),
                at: Instant::now(),
            });
            {
                let mut g = win.inner.lock().unwrap_or_else(|e| e.into_inner());
                g.found = Some((addr, current_url));
            }
            win.end("found", "");
            return Ok(());
        }

        // Capture frame and publish when pixels or host changed.
        if let Ok(b64) = page.screenshot_jpeg_base64(70).await {
            if let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(&b64) {
                let host = Url::parse(&current_url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
                let moved_on = current_url.split('#').next() != win.url.split('#').next();
                let mut g = win.inner.lock().unwrap_or_else(|e| e.into_inner());
                if bytes != g.picture || host != g.host || moved_on != g.can_go_back {
                    g.picture = bytes.clone();
                    if !host.is_empty() {
                        g.host = host;
                    }
                    g.can_go_back = moved_on;
                    g.version += 1;
                    let ver = g.version;
                    g.recent.insert(ver, bytes);
                    while g.recent.len() > RECENT_FRAMES {
                        if let Some(first_key) = g.recent.keys().next().copied() {
                            g.recent.remove(&first_key);
                        }
                    }
                    win.changed.notify_all();
                }
            }
        }

        let wait = if Instant::now() < lively_until { REDRAW_ACTIVE } else { REDRAW_IDLE };
        let next_act = tokio::select! {
            act = rx.recv() => act,
            () = win.ending.notified() => return Ok(()),
            () = tokio::time::sleep(wait) => None,
        };

        if let Some(act) = next_act {
            lively_until = Instant::now() + Duration::from_secs(5);
            match act {
                WindowAction::Press { x, y, picture } => {
                    if let Ok(now_b64) = page.screenshot_jpeg_base64(70).await {
                        if let Ok(now_bytes) = base64::engine::general_purpose::STANDARD.decode(&now_b64) {
                            if region_moved(&picture, &now_bytes, x, y) {
                                win.tell(Some("changed"));
                                continue;
                            }
                        }
                    }
                    win.tell(None);
                    let _ = page.evaluate_isolated(&format!("({LINK_AT_JS})({x}, {y})")).await;
                    let _ = page.click_point(x, y).await;
                }
                WindowAction::Scroll { x, y, by } => {
                    let _ = page.wheel_at(x, y, by).await;
                }
                WindowAction::Back => {
                    win.tell(None);
                    let _ = page.go_back().await;
                }
            }
        }
    }
}
