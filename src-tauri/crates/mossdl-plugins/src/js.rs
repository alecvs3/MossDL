//! Sandboxed QuickJS (`rquickjs`) runtime for Tier-2 and Tier-3 MossDL plugins.
//!
//! Security & performance invariants:
//! - Hard 16 MiB heap limit per VM instance.
//! - Hard 500 ms JS execution interrupt timeout (prevents infinite loops / ReDoS).
//! - Zero filesystem, environment, or process globals exposed.
//! - Every HTTP call goes through `is_host_allowed` + `PluginHttpClient` (honoring proxy/VPN & VCR).

use crate::http::{classify_challenge, is_host_allowed, ChallengeVerdict, HttpRequest, PluginHttpClient};
use crate::{PluginItem, PluginOutcome, ResolveContext, FALLBACK_PREFIX};
use base64::Engine as _;
use md5::Md5;
use rquickjs::{Context, Function, Runtime};
use scraper::{Html, Selector};
use sha1::Sha1;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Instant;
use url::Url;

static JS_RUN_SEQ: AtomicU64 = AtomicU64::new(1);

const JS_MEMORY_LIMIT_BYTES: usize = 16 * 1024 * 1024;
const JS_EXECUTION_TIMEOUT_MS: u64 = 500;

const HOST_PRELUDE: &str = r#"
const http = {
  request(method, url, opts) {
    const o = opts || {};
    const raw = __mossdl_http(
      String(method || "GET"),
      String(url),
      JSON.stringify(o.headers || {}),
      o.body != null ? String(o.body) : "",
      o.allow_redirects !== false
    );
    const parsed = JSON.parse(raw);
    if (parsed.error) throw new Error(parsed.error);
    return parsed;
  },
  get(url, opts) { return this.request("GET", url, opts); },
  post(url, opts) { return this.request("POST", url, opts); },
  head(url, opts) { return this.request("HEAD", url, opts); },
};

const html = {
  select(doc, css) {
    return JSON.parse(__mossdl_html_select(String(doc || ""), String(css || "")));
  },
  selectOne(doc, css) {
    const arr = this.select(doc, css);
    return arr.length > 0 ? arr[0] : null;
  },
};

const url = {
  resolve(base, rel) { return __mossdl_url_resolve(String(base || ""), String(rel || "")); },
};

const crypto = {
  base64Decode(s) { return __mossdl_b64_decode(String(s || "")); },
  base64Encode(s) { return __mossdl_b64_encode(String(s || "")); },
  hash(alg, s) { return __mossdl_hash(String(alg || "sha256"), String(s || "")); },
  rot13(s) {
    return String(s || "").replace(/[A-Za-z]/g, (c) => {
      const base = c <= "Z" ? 65 : 97;
      return String.fromCharCode(((c.charCodeAt(0) - base + 13) % 26) + base);
    });
  },
};

const captcha = {
  solveMath(expr) {
    const out = __mossdl_solve_math(String(expr || ""));
    return out === "" ? null : out;
  },
};

const browser = {
  available() { return __mossdl_browser_available(); },
  solve(targetUrl, opts) {
    const raw = __mossdl_browser_solve(String(targetUrl || ""), JSON.stringify(opts || {}));
    const parsed = JSON.parse(raw);
    if (parsed.error) throw new Error(parsed.error);
    return parsed;
  },
  render(targetUrl, opts) {
    const o = Object.assign({ solve_turnstile: false }, opts || {});
    return this.solve(targetUrl, o);
  },
};

function sleep(ms) {
  __mossdl_sleep(Number(ms) || 0);
}
"#;

fn fallback(provider: &str, detail: impl std::fmt::Display) -> PluginOutcome {
    PluginOutcome::FallbackToPython {
        provider: provider.to_string(),
        reason: format!("{FALLBACK_PREFIX} provider={provider} {detail}"),
    }
}

pub fn run_js_file(
    plugin_id: &str,
    script_path: &Path,
    raw_url: &str,
    ctx: &ResolveContext,
    http: Arc<dyn PluginHttpClient>,
) -> PluginOutcome {
    let source = match std::fs::read_to_string(script_path) {
        Ok(s) => s,
        Err(e) => return fallback(plugin_id, format!("js_read_error={e}")),
    };
    run_js_source(plugin_id, &source, raw_url, ctx, http)
}

pub fn run_js_source(
    plugin_id: &str,
    script_source: &str,
    raw_url: &str,
    resolve_ctx: &ResolveContext,
    http: Arc<dyn PluginHttpClient>,
) -> PluginOutcome {
    let rt = match Runtime::new() {
        Ok(r) => r,
        Err(e) => return fallback(plugin_id, format!("qjs_runtime_init={e}")),
    };
    rt.set_memory_limit(JS_MEMORY_LIMIT_BYTES);
    let io_elapsed_ms = Arc::new(AtomicU64::new(0));
    let io_elapsed_interrupt = io_elapsed_ms.clone();
    let started = Instant::now();
    rt.set_interrupt_handler(Some(Box::new(move || {
        let total_ms = started.elapsed().as_millis() as u64;
        let io_ms = io_elapsed_interrupt.load(Ordering::Relaxed);
        total_ms.saturating_sub(io_ms) > JS_EXECUTION_TIMEOUT_MS
    })));

    let js_ctx = match Context::full(&rt) {
        Ok(c) => c,
        Err(e) => return fallback(plugin_id, format!("qjs_context_init={e}")),
    };

    let allowed_hosts = resolve_ctx.allowed_hosts.clone();
    let proxy_url = resolve_ctx.proxy_url.clone();
    let task_id = resolve_ctx.task_id.clone().or_else(|| {
        let seq = JS_RUN_SEQ.fetch_add(1, Ordering::Relaxed);
        Some(format!("js-run-{plugin_id}-{seq}"))
    });
    let route_key = resolve_ctx.route_key.clone();
    let operation = if resolve_ctx.operation.is_empty() {
        "resolve".to_string()
    } else {
        resolve_ctx.operation.clone()
    };

    let browser_trace = crate::browser_bridge::BrowserTrace::default();
    let eval_result: Result<String, String> = js_ctx.with(|ctx| {
        let globals = ctx.globals();

        let http_clone = http.clone();
        let allow_clone = allowed_hosts.clone();
        let proxy_clone = proxy_url.clone();
        let tid_clone = task_id.clone();
        let rkey_clone = route_key.clone();
        let io_elapsed_http = io_elapsed_ms.clone();
        let http_fn = Function::new(
            ctx.clone(),
            move |method: String,
                  req_url: String,
                  headers_json: String,
                  body: String,
                  allow_redirects: bool|
                  -> String {
                if let Err(err) = is_host_allowed(&req_url, &allow_clone) {
                    return serde_json::json!({ "error": err }).to_string();
                }
                let headers: BTreeMap<String, String> =
                    serde_json::from_str(&headers_json).unwrap_or_default();
                let req = HttpRequest {
                    method,
                    url: req_url,
                    headers,
                    body: if body.is_empty() { None } else { Some(body) },
                    timeout_ms: 20_000,
                    allow_redirects,
                    proxy_url: proxy_clone.clone(),
                    task_id: tid_clone.clone(),
                    route_key: rkey_clone.clone(),
                };
                let io_start = Instant::now();
                let exec_res = http_clone.execute(&req);
                io_elapsed_http.fetch_add(io_start.elapsed().as_millis() as u64, Ordering::Relaxed);
                match exec_res {
                    Ok(resp) => {
                        let challenge = match classify_challenge(&resp) {
                            ChallengeVerdict::Clear => serde_json::Value::Null,
                            ChallengeVerdict::CloudflareTurnstile { site_key } => {
                                serde_json::json!({ "kind": "turnstile", "site_key": site_key })
                            }
                            ChallengeVerdict::CloudflareInterstitial => {
                                serde_json::json!({ "kind": "browser_session", "reason": "cloudflare_interstitial" })
                            }
                            ChallengeVerdict::GenericBotChallenge { reason } => {
                                serde_json::json!({ "kind": "browser_session", "reason": reason })
                            }
                        };
                        serde_json::json!({
                            "status": resp.status,
                            "url": resp.url,
                            "headers": resp.headers,
                            "body": resp.body,
                            "challenge": challenge,
                        })
                        .to_string()
                    }
                    Err(err) => serde_json::json!({ "error": err }).to_string(),
                }
            },
        )
        .map_err(|e| format!("bind __mossdl_http: {e}"))?;
        globals
            .set("__mossdl_http", http_fn)
            .map_err(|e| format!("set __mossdl_http: {e}"))?;

        let html_fn = Function::new(ctx.clone(), |doc: String, css: String| -> String {
            let Ok(sel) = Selector::parse(&css) else {
                return "[]".to_string();
            };
            let parsed = Html::parse_document(&doc);
            let nodes: Vec<serde_json::Value> = parsed
                .select(&sel)
                .map(|el| {
                    let attrs: BTreeMap<String, String> = el
                        .value()
                        .attrs()
                        .map(|(k, v)| (k.to_string(), v.to_string()))
                        .collect();
                    let text: String = el.text().collect::<String>().trim().to_string();
                    serde_json::json!({
                        "text": text,
                        "attrs": attrs,
                    })
                })
                .collect();
            serde_json::to_string(&nodes).unwrap_or_else(|_| "[]".to_string())
        })
        .map_err(|e| format!("bind __mossdl_html_select: {e}"))?;
        globals
            .set("__mossdl_html_select", html_fn)
            .map_err(|e| format!("set __mossdl_html_select: {e}"))?;

        let url_fn = Function::new(ctx.clone(), |base: String, rel: String| -> String {
            Url::parse(&base)
                .ok()
                .and_then(|b| b.join(&rel).ok())
                .map(|u| u.to_string())
                .unwrap_or(rel)
        })
        .map_err(|e| format!("bind __mossdl_url_resolve: {e}"))?;
        globals
            .set("__mossdl_url_resolve", url_fn)
            .map_err(|e| format!("set __mossdl_url_resolve: {e}"))?;

        let b64d = Function::new(ctx.clone(), |s: String| -> String {
            base64::engine::general_purpose::STANDARD
                .decode(s.trim())
                .map(|b| String::from_utf8_lossy(&b).into_owned())
                .unwrap_or_default()
        })
        .map_err(|e| format!("bind __mossdl_b64_decode: {e}"))?;
        globals.set("__mossdl_b64_decode", b64d).map_err(|e| format!("{e}"))?;

        let b64e = Function::new(ctx.clone(), |s: String| -> String {
            base64::engine::general_purpose::STANDARD.encode(s.as_bytes())
        })
        .map_err(|e| format!("bind __mossdl_b64_encode: {e}"))?;
        globals.set("__mossdl_b64_encode", b64e).map_err(|e| format!("{e}"))?;

        let hash_fn = Function::new(ctx.clone(), |alg: String, s: String| -> String {
            match alg.to_ascii_lowercase().as_str() {
                "md5" => hex::encode(Md5::digest(s.as_bytes())),
                "sha1" => hex::encode(Sha1::digest(s.as_bytes())),
                _ => hex::encode(Sha256::digest(s.as_bytes())),
            }
        })
        .map_err(|e| format!("bind __mossdl_hash: {e}"))?;
        globals.set("__mossdl_hash", hash_fn).map_err(|e| format!("{e}"))?;

        let math_fn = Function::new(ctx.clone(), |expr: String| -> String {
            mossdl_solver::ocr::solve_math_captcha(&expr)
                .map(|v| v.to_string())
                .unwrap_or_default()
        })
        .map_err(|e| format!("bind __mossdl_solve_math: {e}"))?;
        globals.set("__mossdl_solve_math", math_fn).map_err(|e| format!("{e}"))?;

        let is_offline = http.is_offline_replay();
        let browser_off = resolve_ctx.browser.off;
        let browser_fn = Function::new(ctx.clone(), move || -> bool {
            if browser_off {
                return false;
            }
            !is_offline && mossdl_stealth_cdp::pool::available()
        })
        .map_err(|e| format!("bind __mossdl_browser_available: {e}"))?;
        globals.set("__mossdl_browser_available", browser_fn).map_err(|e| format!("{e}"))?;

        let io_sleep = io_elapsed_ms.clone();
        let sleep_offline = http.is_offline_replay();
        let sleep_fn = Function::new(ctx.clone(), move |ms: f64| {
            if sleep_offline || ms <= 0.0 {
                return;
            }
            let clamped = (ms as u64).min(30_000);
            let t0 = Instant::now();
            std::thread::sleep(std::time::Duration::from_millis(clamped));
            io_sleep.fetch_add(t0.elapsed().as_millis() as u64, Ordering::Relaxed);
        })
        .map_err(|e| format!("bind __mossdl_sleep: {e}"))?;
        globals.set("__mossdl_sleep", sleep_fn).map_err(|e| format!("{e}"))?;

        let io_browser = io_elapsed_ms.clone();
        let http_browser = http.clone();
        let allow_browser = allowed_hosts.clone();
        let browser_ctx = ResolveContext { task_id: task_id.clone(), allowed_hosts: allowed_hosts.clone(), ..resolve_ctx.clone() };
        let trace_browser = Arc::clone(&browser_trace);
        let browser_solve_fn = Function::new(
            ctx.clone(),
            move |target_url: String, opts_json: String| -> String {
                if http_browser.is_offline_replay() {
                    return serde_json::json!({ "error": "offline_vcr_replay" }).to_string();
                }
                if let Err(err) = is_host_allowed(&target_url, &allow_browser) {
                    return serde_json::json!({ "error": err }).to_string();
                }
                let t0 = Instant::now();
                let answer = crate::browser_bridge::solve_for_plugin(
                    &target_url, &opts_json, &browser_ctx, http_browser.as_ref(), &trace_browser,
                );
                io_browser.fetch_add(t0.elapsed().as_millis() as u64, Ordering::Relaxed);
                answer
            },
        )
        .map_err(|e| format!("bind __mossdl_browser_solve: {e}"))?;
        globals
            .set("__mossdl_browser_solve", browser_solve_fn)
            .map_err(|e| format!("set __mossdl_browser_solve: {e}"))?;

        let input_json = serde_json::json!({
            "url": raw_url,
            "operation": operation,
            "plugin_id": plugin_id,
        })
        .to_string();

        let wrapped = format!(
            "{HOST_PRELUDE}\n{script_source}\n;(function() {{\n  const __in = {input_json};\n  const __fn = (typeof resolve === 'function') ? resolve : null;\n  if (!__fn) return JSON.stringify({{ outcome: 'fallback_to_python', provider: __in.plugin_id, reason: 'missing_resolve_fn' }});\n  const __out = __fn(__in.url, __in);\n  return JSON.stringify(__out);\n}})()"
        );

        ctx.eval::<String, _>(wrapped).map_err(|e| {
            let caught = ctx.catch();
            if let Some(exc) = caught.as_exception() {
                if let Some(msg) = exc.message() {
                    return format!("js_exception={msg}");
                }
            }
            format!("js_eval_error={e}")
        })
    });

    let outcome = match eval_result {
        Ok(raw_json) => parse_js_outcome(plugin_id, raw_url, &raw_json),
        Err(err) => fallback(plugin_id, err),
    };
    crate::browser_bridge::explain(plugin_id, outcome, &browser_trace)
}

fn parse_js_outcome(plugin_id: &str, raw_url: &str, raw_json: &str) -> PluginOutcome {
    let val: serde_json::Value = match serde_json::from_str(raw_json) {
        Ok(v) => v,
        Err(e) => return fallback(plugin_id, format!("invalid_js_json={e}")),
    };
    if let Some(outcome) = val.get("outcome").and_then(|v| v.as_str()) {
        if let Ok(parsed) = serde_json::from_value::<PluginOutcome>(val.clone()) {
            return parsed;
        }
        return fallback(plugin_id, format!("unparseable_outcome={outcome}"));
    }
    if let Some(arr) = val.get("items").and_then(|v| v.as_array()) {
        let mut items = Vec::with_capacity(arr.len());
        for entry in arr {
            let direct_url = entry.get("direct_url").and_then(|v| v.as_str()).map(|s| s.to_string());
            let filename = entry
                .get("filename")
                .and_then(|v| v.as_str())
                .unwrap_or("download.bin")
                .to_string();
            let size = entry.get("size").and_then(|v| v.as_u64());
            let source_url = entry
                .get("source_url")
                .and_then(|v| v.as_str())
                .unwrap_or(raw_url)
                .to_string();
            let headers = entry
                .get("headers")
                .and_then(|v| serde_json::from_value(v.clone()).ok())
                .unwrap_or_default();
            let accept_ranges = entry
                .get("accept_ranges")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let item_id = entry.get("item_id").and_then(|v| v.as_str()).map(|s| s.to_string());
            let relative_path = entry
                .get("relative_path")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            items.push(PluginItem {
                provider: plugin_id.to_string(),
                source_url,
                direct_url,
                filename,
                size,
                headers,
                accept_ranges,
                item_id,
                relative_path,
                metadata: BTreeMap::new(),
            });
        }
        return PluginOutcome::Items { items };
    }
    fallback(plugin_id, "missing_items_or_outcome")
}
