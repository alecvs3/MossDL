//! Live & VCR CLI runner for `mossdl-plugins`.
//!
//! Usage:
//!   mossdl-plugin-cli resolve <plugin_id> <url> [--plugins-dir <dir>] [--download-check]
//!   mossdl-plugin-cli canary <manifest.json> [--plugins-dir <dir>] [--only <id1,id2>]

use mossdl_plugins::http::{HttpRequest, LiveHttpClient, PluginHttpClient};
use mossdl_plugins::{PluginEngine, PluginOutcome, ResolveContext};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Instant;

#[derive(Deserialize)]
struct CanaryManifest {
    plugins: Vec<CanaryEntry>,
}

#[derive(Deserialize)]
struct CanaryEntry {
    plugin_id: String,
    live_status: String,
    url: String,
    #[serde(default)]
    demoted_to_media: bool,
}

fn default_plugins_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../plugins")
}

fn verify_download_probe(http: &LiveHttpClient, url: &str, headers: &BTreeMap<String, String>) -> Result<(u16, usize, String), String> {
    let mut h = headers.clone();
    h.entry("Range".into()).or_insert_with(|| "bytes=0-65535".into());
    let req = HttpRequest {
        method: "GET".into(),
        url: url.to_string(),
        headers: h,
        body: None,
        timeout_ms: 20_000,
        allow_redirects: true,
        proxy_url: None,
        task_id: None,
        route_key: "direct".into(),
    };
    let resp = http.execute(&req)?;
    // A page's own scripts and styles also answer 200, and are what a wrong guess usually hits.
    let kind = resp.headers.iter().find(|(k, _)| k.eq_ignore_ascii_case("content-type")).map(|(_, v)| v.to_ascii_lowercase()).unwrap_or_default();
    if ["text/html", "text/css", "javascript", "font/"].iter().any(|web| kind.contains(web)) {
        return Err(format!("{url} is part of a web page ({kind}), not a file"));
    }
    let hash = hex::encode(Sha256::digest(resp.body.as_bytes()));
    Ok((resp.status, resp.body.len(), hash))
}

/// `exit` ends the program without closing the browser.
fn quit(code: i32) -> ! {
    mossdl_plugins::browser_bridge::close_browser();
    std::process::exit(code)
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let result = run();
    mossdl_plugins::browser_bridge::close_browser();
    result
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: mossdl-plugin-cli <resolve|canary> ...");
        quit(2);
    }

    let plugins_dir = args
        .windows(2)
        .find(|w| w[0] == "--plugins-dir")
        .map(|w| PathBuf::from(&w[1]))
        .unwrap_or_else(default_plugins_dir);
    let download_check = args.iter().any(|a| a == "--download-check");

    let live = Arc::new(LiveHttpClient::new());
    let engine = PluginEngine::new(&plugins_dir, live.clone());

    match args[1].as_str() {
        "resolve" => {
            if args.len() < 4 {
                eprintln!("Usage: mossdl-plugin-cli resolve <plugin_id> <url>");
                quit(2);
            }
            let pid = &args[2];
            let url = &args[3];
            let t0 = Instant::now();
            let outcome = engine.execute(pid, url, ResolveContext::new("resolve"));
            let ms = t0.elapsed().as_millis();
            println!(
                "{}",
                serde_json::to_string_pretty(&serde_json::json!({
                    "plugin_id": pid,
                    "elapsed_ms": ms,
                    "outcome": outcome,
                }))?
            );
            if let PluginOutcome::Items { items } = &outcome {
                if download_check {
                    if let Some(first) = items.first() {
                        if let Some(ref dl) = first.direct_url {
                            match verify_download_probe(&live, dl, &first.headers) {
                                Ok((st, bytes, sha)) => {
                                    eprintln!("[LIVE_DOWNLOAD_OK] {pid} HTTP {st} bytes={bytes} sha256_prefix={}", &sha[..12]);
                                }
                                Err(err) => {
                                    eprintln!("[LIVE_DOWNLOAD_FAIL] {pid} {err}");
                                    quit(1);
                                }
                            }
                        }
                    }
                }
            } else {
                quit(1);
            }
        }
        "canary" => {
            if args.len() < 3 {
                eprintln!("Usage: mossdl-plugin-cli canary <manifest.json> [--only a,b] [--download-check]");
                quit(2);
            }
            let raw = std::fs::read_to_string(&args[2])?;
            let manifest: CanaryManifest = serde_json::from_str(&raw)?;
            let only: Option<Vec<String>> = args
                .windows(2)
                .find(|w| w[0] == "--only")
                .map(|w| w[1].split(',').map(|s| s.trim().to_string()).collect());

            let mut passed = 0usize;
            let mut failed = 0usize;
            let mut skipped = 0usize;

            for entry in &manifest.plugins {
                if let Some(ref filter) = only {
                    if !filter.iter().any(|f| f == &entry.plugin_id) {
                        continue;
                    }
                }
                if entry.live_status != "active" || !engine.has_native_plugin(&entry.plugin_id) {
                    skipped += 1;
                    continue;
                }
                let t0 = Instant::now();
                let outcome = engine.execute(&entry.plugin_id, &entry.url, ResolveContext::new("resolve"));
                let ms = t0.elapsed().as_millis();
                match outcome {
                    PluginOutcome::Items { ref items } if !items.is_empty() => {
                        let first = &items[0];
                        let dl_info = if download_check {
                            if let Some(ref dl) = first.direct_url {
                                match verify_download_probe(&live, dl, &first.headers) {
                                    Ok((st, bytes, _)) if (200..300).contains(&st) => {
                                        format!(" dl=HTTP{st}({bytes}B)")
                                    }
                                    Ok((st, _, _)) => {
                                        failed += 1;
                                        println!("[FAIL] {:18} ({ms:4}ms) resolve=ok dl=HTTP{st}", entry.plugin_id);
                                        continue;
                                    }
                                    Err(e) => {
                                        failed += 1;
                                        println!("[FAIL] {:18} ({ms:4}ms) resolve=ok dl_err={e}", entry.plugin_id);
                                        continue;
                                    }
                                }
                            } else {
                                " dl=none".into()
                            }
                        } else {
                            String::new()
                        };
                        passed += 1;
                        println!(
                            "[PASS] {:18} ({ms:4}ms) items={} name={:?} size={:?}{dl_info}",
                            entry.plugin_id,
                            items.len(),
                            first.filename,
                            first.size
                        );
                    }
                    other => {
                        failed += 1;
                        println!("[FAIL] {:18} ({ms:4}ms) outcome={other:?}", entry.plugin_id);
                    }
                }
            }
            println!("\nLIVE_RUST_CANARY: passed={passed} failed={failed} skipped={skipped}");
            if failed > 0 {
                quit(1);
            }
        }
        other => {
            eprintln!("Unknown subcommand: {other}");
            quit(2);
        }
    }
    Ok(())
}
