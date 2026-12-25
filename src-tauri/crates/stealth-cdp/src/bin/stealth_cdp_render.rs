//! Lightweight JSON-stdio Clearcote renderer powered by `mossdl-stealth-cdp`.
//!
//! Reads a single JSON request from stdin, renders the page with optional
//! fingerprint-safe asset pruning and DOM link-stability waiting, and writes
//! the rendered HTML + cookies + UA JSON payload to stdout.

use std::collections::HashMap;
use std::io::{BufRead, Read};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::page::AdblockPruner;
use mossdl_stealth_cdp::{default_clearcote_path, LaunchOptions, StealthBrowser};
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Deserialize)]
struct RenderRequest {
    url: String,
    #[serde(default)]
    executable_path: Option<String>,
    #[serde(default)]
    proxy: Option<String>,
    #[serde(default)]
    initial_cookies: Vec<Value>,
    #[serde(default = "default_timeout_s")]
    timeout_seconds: f64,
    #[serde(default)]
    wait_seconds: f64,
    #[serde(default = "default_true")]
    prune_assets: bool,
}

fn default_timeout_s() -> f64 {
    30.0
}

fn default_true() -> bool {
    true
}

#[derive(Serialize)]
struct RenderResponse {
    ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
    html: String,
    final_url: String,
    title: String,
    engine: String,
    cookies: HashMap<String, String>,
    user_agent: String,
    blocked_assets: u64,
    sniffed_urls: Vec<String>,
    render_ms: u64,
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let daemon_mode = std::env::args().any(|a| a == "--daemon");
    let pruner = Arc::new(AdblockPruner::default_pruner());
    if daemon_mode {
        run_daemon(pruner).await;
        return;
    }

    let mut input = String::new();
    if let Err(e) = std::io::stdin().read_to_string(&mut input) {
        emit_err(format!("stdin read failed: {e}"));
        return;
    }
    let req: RenderRequest = match serde_json::from_str(&input) {
        Ok(r) => r,
        Err(e) => {
            emit_err(format!("invalid JSON request: {e}"));
            return;
        }
    };

    let exe = match req.executable_path.as_deref().map(PathBuf::from).or_else(default_clearcote_path) {
        Some(p) if p.is_file() => p,
        _ => {
            emit_err("Clearcote executable not found".to_owned());
            return;
        }
    };

    let t0 = Instant::now();
    let browser = match StealthBrowser::launch(LaunchOptions::new(exe)).await {
        Ok(b) => b,
        Err(e) => {
            emit_err(e);
            return;
        }
    };

    let result = run_render(&browser, &req, &pruner, t0).await;
    let _ = browser.close().await;

    match result {
        Ok(resp) => println!("{}", serde_json::to_string(&resp).unwrap_or_default()),
        Err(e) => emit_err(e),
    }
}

async fn run_daemon(pruner: Arc<AdblockPruner>) {
    let stdin = std::io::stdin();
    let mut browser: Option<StealthBrowser> = None;
    for line in stdin.lock().lines() {
        let Ok(raw) = line else { break };
        if raw.trim().is_empty() {
            continue;
        }
        let req: RenderRequest = match serde_json::from_str(&raw) {
            Ok(r) => r,
            Err(e) => {
                emit_err(format!("invalid JSON request: {e}"));
                continue;
            }
        };
        let t0 = Instant::now();
        if browser.is_none() {
            let exe = match req.executable_path.as_deref().map(PathBuf::from).or_else(default_clearcote_path) {
                Some(p) if p.is_file() => p,
                _ => {
                    emit_err("Clearcote executable not found".to_owned());
                    continue;
                }
            };
            match StealthBrowser::launch(LaunchOptions::new(exe)).await {
                Ok(b) => browser = Some(b),
                Err(e) => {
                    emit_err(e);
                    continue;
                }
            }
        }
        if let Some(ref b) = browser {
            match run_render(b, &req, &pruner, t0).await {
                Ok(resp) => println!("{}", serde_json::to_string(&resp).unwrap_or_default()),
                Err(e) => {
                    emit_err(e);
                    if let Some(old) = browser.take() {
                        let _ = old.close().await;
                    }
                }
            }
        }
    }
    if let Some(b) = browser {
        let _ = b.close().await;
    }
}

async fn run_render(
    browser: &StealthBrowser,
    req: &RenderRequest,
    pruner: &Arc<AdblockPruner>,
    t0: Instant,
) -> Result<RenderResponse, String> {
    let ctx = browser.new_context(req.proxy.as_deref()).await?;
    let mut page = ctx.new_page(1280, 720).await?;

    if !req.initial_cookies.is_empty() {
        let _ = page.set_cookies(req.initial_cookies.clone()).await;
    }

    let _ = page.enable_ajax_sniffer().await;

    let blocked_count = Arc::new(AtomicU64::new(0));
    if req.prune_assets {
        let bc = Arc::clone(&blocked_count);
        let pruner_ref = Arc::clone(pruner);
        let page_url = req.url.clone();
        page.enable_fetch_intercept(move |url, rtype| {
            let block = pruner_ref.should_block(url, &page_url, rtype);
            if block {
                bc.fetch_add(1, Ordering::Relaxed);
            }
            block
        })
        .await?;
    }

    let nav_timeout = Duration::from_secs_f64(req.timeout_seconds.clamp(5.0, 90.0));
    page.goto(&req.url, nav_timeout).await?;

    let _ = page
        .wait_for_link_stability(
            Duration::from_secs(3),
            Duration::from_millis(350),
            Duration::from_millis(120),
        )
        .await;

    if req.wait_seconds > 0.0 {
        tokio::time::sleep(Duration::from_secs_f64(req.wait_seconds.min(45.0))).await;
    }

    let html = page.content().await?;
    let final_url = page.url().await.unwrap_or_else(|_| req.url.clone());
    let title = page.title().await.unwrap_or_default();
    let user_agent = page.user_agent().await.unwrap_or_default();

    let mut cookies = HashMap::new();
    if let Ok(raw) = page.cookies().await {
        for c in raw {
            if let (Some(k), Some(v)) = (
                c.get("name").and_then(|x| x.as_str()),
                c.get("value").and_then(|x| x.as_str()),
            ) {
                cookies.insert(k.to_owned(), v.to_owned());
            }
        }
    }

    let sniffed_urls = page.sniffed_urls();
    let _ = page.close().await;

    Ok(RenderResponse {
        ok: true,
        error: None,
        html,
        final_url,
        title,
        engine: "clearcote:stealth-cdp".to_owned(),
        cookies,
        user_agent,
        blocked_assets: blocked_count.load(Ordering::Relaxed),
        sniffed_urls,
        render_ms: t0.elapsed().as_millis() as u64,
    })
}

fn emit_err(msg: String) {
    let resp = RenderResponse {
        ok: false,
        error: Some(msg),
        html: String::new(),
        final_url: String::new(),
        title: String::new(),
        engine: "clearcote:stealth-cdp".to_owned(),
        cookies: HashMap::new(),
        user_agent: String::new(),
        blocked_assets: 0,
        sniffed_urls: Vec::new(),
        render_ms: 0,
    };
    println!("{}", serde_json::to_string(&resp).unwrap_or_default());
}
