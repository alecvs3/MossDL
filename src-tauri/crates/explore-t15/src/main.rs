//! Phase 5 Tier 1.5 Prototype: Static Script Pre-Classifier + Pure-Rust Micro-JS/DOM Sandbox.
//!
//! Reads JSON `{ "url": "...", "html": "...", "click_selectors": [...] }` from stdin,
//! runs Step 5a (sub-ms static pre-scan + WAF/SPA classifier + inline atob/URL extraction)
//! and Step 5b (sandboxed `boa_engine` execution with virtualized timers & minimal DOM),
//! and prints structured telemetry + discovered links to stdout.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::io::Read;
use std::rc::Rc;
use std::time::Instant;

use base64::Engine as _;
use boa_engine::object::ObjectInitializer;
use boa_engine::property::Attribute;
use boa_engine::{js_string, Context, JsArgs, JsError, JsResult, JsValue, NativeFunction, Source};
use regex::Regex;
use scraper::{Html, Selector};
use serde::{Deserialize, Serialize};
use url::Url;

#[derive(Deserialize)]
struct T15Request {
    url: String,
    html: String,
    #[serde(default = "default_budget_ms")]
    budget_ms: u64,
}

fn default_budget_ms() -> u64 {
    50
}

#[derive(Serialize)]
struct T15Response {
    url: String,
    classification: String, // "static_extracted" | "js_resolved" | "skip_waf" | "skip_heavy_spa" | "bail"
    bail_reason: Option<String>,
    static_urls_before: usize,
    discovered_urls: Vec<String>,
    redirects: Vec<String>,
    timers_fast_forwarded_ms: u64,
    inline_scripts_run: usize,
    onclick_handlers_run: usize,
    elapsed_ms: u64,
}

#[derive(Default)]
struct SandboxState {
    base_url: String,
    elements_by_id: HashMap<String, DomNode>,
    discovered_urls: Vec<String>,
    redirects: Vec<String>,
    timers: Vec<(u64, String)>,
    timers_fast_forwarded_ms: u64,
}

#[derive(Clone, Default)]
struct DomNode {
    id: String,
    href: String,
    inner_html: String,
    text: String,
}

fn main() {
    let mut input = String::new();
    if std::io::stdin().read_to_string(&mut input).is_err() {
        return;
    }
    let req: T15Request = match serde_json::from_str(&input) {
        Ok(r) => r,
        Err(e) => {
            println!("{}", serde_json::json!({"classification": "bail", "bail_reason": format!("invalid_json:{e}")}));
            return;
        }
    };
    let resp = run_tier15(&req);
    println!("{}", serde_json::to_string(&resp).unwrap_or_default());
}

fn run_tier15(req: &T15Request) -> T15Response {
    let t0 = Instant::now();
    let base = Url::parse(&req.url).ok();
    let doc = Html::parse_document(&req.html);

    let a_sel = Selector::parse("a[href]").unwrap();
    let mut existing_urls: HashSet<String> = HashSet::new();
    for el in doc.select(&a_sel) {
        if let Some(href) = el.value().attr("href") {
            if let Some(abs) = resolve_url(base.as_ref(), href) {
                existing_urls.insert(abs);
            }
        }
    }
    let static_urls_before = existing_urls.len();

    // --- Step 5a: Sub-ms WAF / Heavy-SPA Pre-Classifier ---
    let low = req.html[..req.html.len().min(65536)].to_ascii_lowercase();
    if low.contains("cf-turnstile")
        || low.contains("cdn-cgi/challenge")
        || low.contains("just a moment...")
        || low.contains("ddos-guard")
        || low.contains("hcaptcha.com/1/api.js")
    {
        return T15Response {
            url: req.url.clone(),
            classification: "skip_waf".to_owned(),
            bail_reason: Some("waf_detected".to_owned()),
            static_urls_before,
            discovered_urls: vec![],
            redirects: vec![],
            timers_fast_forwarded_ms: 0,
            inline_scripts_run: 0,
            onclick_handlers_run: 0,
            elapsed_ms: t0.elapsed().as_millis() as u64,
        };
    }

    let script_sel = Selector::parse("script").unwrap();
    let mut inline_scripts: Vec<String> = Vec::new();
    let mut heavy_spa_markers = 0usize;
    for s in doc.select(&script_sel) {
        if let Some(src) = s.value().attr("src") {
            let s_low = src.to_ascii_lowercase();
            if s_low.contains("react") || s_low.contains("vue") || s_low.contains("angular") || s_low.contains("_next/static") || s_low.contains("nuxt") {
                heavy_spa_markers += 1;
            }
        } else {
            let code = s.text().collect::<String>();
            if !code.trim().is_empty() && code.len() < 32_768 {
                if code.contains("webpackChunk") || code.contains("__NEXT_DATA__") {
                    heavy_spa_markers += 1;
                }
                inline_scripts.push(code);
            }
        }
    }

    // Collect onclick handlers on buttons/links/divs
    let click_sel = Selector::parse("[onclick]").unwrap();
    let mut onclick_handlers: Vec<String> = Vec::new();
    for el in doc.select(&click_sel) {
        if let Some(code) = el.value().attr("onclick") {
            let trimmed = code.trim();
            if !trimmed.is_empty() && trimmed.len() < 4096 {
                onclick_handlers.push(trimmed.to_owned());
            }
        }
    }

    // Step 5a static atob() / inline URL extraction
    let mut discovered: Vec<String> = Vec::new();
    let mut seen_new: HashSet<String> = HashSet::new();
    let atob_re = Regex::new(r#"atob\(\s*["']([A-Za-z0-9+/=]{12,512})["']\s*\)"#).unwrap();
    let url_re = Regex::new(r#"https?://[^\s"'<>\\)]+"#).unwrap();
    for code in inline_scripts.iter().chain(onclick_handlers.iter()) {
        for cap in atob_re.captures_iter(code) {
            if let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(&cap[1]) {
                let decoded = String::from_utf8_lossy(&bytes);
                for m in url_re.find_iter(&decoded) {
                    let u = m.as_str().to_owned();
                    if !existing_urls.contains(&u) && seen_new.insert(u.clone()) {
                        discovered.push(u);
                    }
                }
            }
        }
    }

    if inline_scripts.is_empty() && onclick_handlers.is_empty() {
        return T15Response {
            url: req.url.clone(),
            classification: if !discovered.is_empty() { "static_extracted" } else { "bail" }.to_owned(),
            bail_reason: if discovered.is_empty() { Some("no_inline_js".to_owned()) } else { None },
            static_urls_before,
            discovered_urls: discovered,
            redirects: vec![],
            timers_fast_forwarded_ms: 0,
            inline_scripts_run: 0,
            onclick_handlers_run: 0,
            elapsed_ms: t0.elapsed().as_millis() as u64,
        };
    }

    if heavy_spa_markers >= 2 && onclick_handlers.is_empty() && discovered.is_empty() {
        return T15Response {
            url: req.url.clone(),
            classification: "skip_heavy_spa".to_owned(),
            bail_reason: Some("heavy_spa_framework".to_owned()),
            static_urls_before,
            discovered_urls: vec![],
            redirects: vec![],
            timers_fast_forwarded_ms: 0,
            inline_scripts_run: 0,
            onclick_handlers_run: 0,
            elapsed_ms: t0.elapsed().as_millis() as u64,
        };
    }

    // --- Step 5b: Sandboxed Pure-Rust Micro-JS Execution (`boa_engine`) ---
    let mut elements_by_id = HashMap::new();
    let id_sel = Selector::parse("[id]").unwrap();
    for el in doc.select(&id_sel) {
        if let Some(id) = el.value().attr("id") {
            elements_by_id.insert(
                id.to_owned(),
                DomNode {
                    id: id.to_owned(),
                    href: el.value().attr("href").unwrap_or("").to_owned(),
                    inner_html: el.inner_html(),
                    text: el.text().collect::<String>(),
                },
            );
        }
    }

    let state = Rc::new(RefCell::new(SandboxState {
        base_url: req.url.clone(),
        elements_by_id,
        ..Default::default()
    }));

    let mut ctx = Context::default();
    install_browser_shims(&mut ctx, Rc::clone(&state));

    let mut bail_reason: Option<String> = None;
    let mut scripts_run = 0usize;
    let mut clicks_run = 0usize;

    for code in &inline_scripts {
        if t0.elapsed().as_millis() as u64 > req.budget_ms {
            bail_reason = Some("budget_exceeded".to_owned());
            break;
        }
        scripts_run += 1;
        if let Err(err) = ctx.eval(Source::from_bytes(code.as_bytes())) {
            bail_reason = Some(classify_js_error(&err));
        }
    }

    // Execute onclick handlers (e.g., Download / Show Mirrors buttons)
    for code in &onclick_handlers {
        if t0.elapsed().as_millis() as u64 > req.budget_ms {
            bail_reason = Some("budget_exceeded".to_owned());
            break;
        }
        clicks_run += 1;
        let _ = ctx.eval(Source::from_bytes(code.as_bytes()));
    }

    // Fast-forward virtual timers (e.g., 15s countdowns -> 0 ms wall clock!)
    for _ in 0..16 {
        if t0.elapsed().as_millis() as u64 > req.budget_ms {
            break;
        }
        let next_timer = {
            let mut st = state.borrow_mut();
            if st.timers.is_empty() {
                None
            } else {
                Some(st.timers.remove(0))
            }
        };
        let Some((delay_ms, cb_code)) = next_timer else { break };
        state.borrow_mut().timers_fast_forwarded_ms += delay_ms;
        if let Err(err) = ctx.eval(Source::from_bytes(cb_code.as_bytes())) {
            if bail_reason.is_none() {
                bail_reason = Some(classify_js_error(&err));
            }
        }
    }

    // Harvest URLs from mutated DOM nodes, redirects, and captured links
    let st = state.borrow();
    for node in st.elements_by_id.values() {
        if let Some(abs) = resolve_url(base.as_ref(), &node.href) {
            if !existing_urls.contains(&abs) && seen_new.insert(abs.clone()) {
                discovered.push(abs);
            }
        }
        for m in url_re.find_iter(&node.inner_html) {
            let u = m.as_str().to_owned();
            if !existing_urls.contains(&u) && seen_new.insert(u.clone()) {
                discovered.push(u);
            }
        }
    }
    for u in st.discovered_urls.iter().chain(st.redirects.iter()) {
        if let Some(abs) = resolve_url(base.as_ref(), u) {
            if !existing_urls.contains(&abs) && seen_new.insert(abs.clone()) {
                discovered.push(abs);
            }
        }
    }

    let classification = if !discovered.is_empty() || !st.redirects.is_empty() {
        "js_resolved".to_owned()
    } else {
        "bail".to_owned()
    };

    T15Response {
        url: req.url.clone(),
        classification,
        bail_reason: if discovered.is_empty() && st.redirects.is_empty() {
            bail_reason.or_else(|| Some("no_new_links".to_owned()))
        } else {
            None
        },
        static_urls_before,
        discovered_urls: discovered,
        redirects: st.redirects.clone(),
        timers_fast_forwarded_ms: st.timers_fast_forwarded_ms,
        inline_scripts_run: scripts_run,
        onclick_handlers_run: clicks_run,
        elapsed_ms: t0.elapsed().as_millis() as u64,
    }
}

fn install_browser_shims(ctx: &mut Context, state: Rc<RefCell<SandboxState>>) {
    // atob / btoa
    let _ = ctx.register_global_builtin_callable(
        js_string!("atob"),
        1,
        NativeFunction::from_fn_ptr(|_, args, ctx| {
            let s = args.get_or_undefined(0).to_string(ctx)?.to_std_string_escaped();
            let decoded = base64::engine::general_purpose::STANDARD
                .decode(s.trim())
                .unwrap_or_default();
            Ok(JsValue::from(js_string!(String::from_utf8_lossy(&decoded).into_owned())))
        }),
    );
    let _ = ctx.register_global_builtin_callable(
        js_string!("btoa"),
        1,
        NativeFunction::from_fn_ptr(|_, args, ctx| {
            let s = args.get_or_undefined(0).to_string(ctx)?.to_std_string_escaped();
            let encoded = base64::engine::general_purpose::STANDARD.encode(s.as_bytes());
            Ok(JsValue::from(js_string!(encoded)))
        }),
    );

    // Native hooks called by the JS shim bootstrap
    let st_url = Rc::clone(&state);
    let _ = ctx.register_global_callable(
        js_string!("__mossdl_record_url"),
        1,
        unsafe {
            NativeFunction::from_closure(move |_, args, ctx| -> JsResult<JsValue> {
                let u = args.get_or_undefined(0).to_string(ctx)?.to_std_string_escaped();
                if !u.is_empty() {
                    st_url.borrow_mut().discovered_urls.push(u);
                }
                Ok(JsValue::undefined())
            })
        },
    );

    let st_redir = Rc::clone(&state);
    let _ = ctx.register_global_callable(
        js_string!("__mossdl_redirect"),
        1,
        unsafe {
            NativeFunction::from_closure(move |_, args, ctx| -> JsResult<JsValue> {
                let u = args.get_or_undefined(0).to_string(ctx)?.to_std_string_escaped();
                if !u.is_empty() {
                    st_redir.borrow_mut().redirects.push(u);
                }
                Ok(JsValue::undefined())
            })
        },
    );

    let st_timer = Rc::clone(&state);
    let _ = ctx.register_global_callable(
        js_string!("__mossdl_schedule"),
        2,
        unsafe {
            NativeFunction::from_closure(move |_, args, ctx| -> JsResult<JsValue> {
                let delay = args.get_or_undefined(0).to_number(ctx).unwrap_or(0.0).max(0.0) as u64;
                let code = args.get_or_undefined(1).to_string(ctx)?.to_std_string_escaped();
                st_timer.borrow_mut().timers.push((delay, code));
                Ok(JsValue::from(1))
            })
        },
    );

    // Seed known DOM elements by id into JS map + lightweight DOM/window/location/timer shims
    let initial_nodes: Vec<serde_json::Value> = state
        .borrow()
        .elements_by_id
        .values()
        .map(|n| {
            serde_json::json!({
                "id": n.id,
                "href": n.href,
                "innerHTML": n.inner_html,
                "textContent": n.text,
            })
        })
        .collect();
    let seed_json = serde_json::to_string(&initial_nodes).unwrap_or_else(|_| "[]".to_owned());
    let base_url_json = serde_json::to_string(&state.borrow().base_url).unwrap_or_else(|_| "\"\"".to_owned());

    let bootstrap = format!(
        r#"
        const __nodes = Object.create(null);
        const __timers = [];
        function __makeEl(seed) {{
            const el = {{
                id: seed.id || '',
                _href: seed.href || '',
                _innerHTML: seed.innerHTML || '',
                textContent: seed.textContent || '',
                style: {{ display: '' }},
                dataset: {{}},
                classList: {{ add(){{}}, remove(){{}}, toggle(){{}}, contains(){{ return false; }} }},
                get href() {{ return this._href; }},
                set href(v) {{ this._href = String(v); __mossdl_record_url(this._href); }},
                get innerHTML() {{ return this._innerHTML; }},
                set innerHTML(v) {{
                    this._innerHTML = String(v);
                    const matches = this._innerHTML.match(/https?:\/\/[^\s"'<>\\)]+/g);
                    if (matches) matches.forEach((u) => __mossdl_record_url(u));
                }},
                setAttribute(k, v) {{
                    if (String(k).toLowerCase() === 'href') this.href = v;
                }},
                getAttribute(k) {{
                    if (String(k).toLowerCase() === 'href') return this._href;
                    return null;
                }},
                addEventListener(ev, fn) {{
                    if (ev === 'click' && typeof fn === 'function') {{
                        try {{ fn({{ preventDefault(){{}}, stopPropagation(){{}} }}); }} catch (_) {{}}
                    }}
                }},
                click() {{}},
                appendChild(c) {{ if (c && c.href) __mossdl_record_url(c.href); return c; }},
            }};
            return el;
        }}
        for (const n of {seed_json}) {{ __nodes[n.id] = __makeEl(n); }}
        globalThis.window = globalThis;
        globalThis.self = globalThis;
        globalThis.console = {{ log(){{}}, warn(){{}}, error(){{}}, debug(){{}} }};
        globalThis.navigator = {{ userAgent: "Mozilla/5.0 Chrome/136.0.0.0", language: "en-US" }};
        globalThis.location = {{
            _href: {base_url_json},
            get href() {{ return this._href; }},
            set href(v) {{ this._href = String(v); __mossdl_redirect(this._href); }},
            assign(v) {{ this.href = v; }},
            replace(v) {{ this.href = v; }},
        }};
        globalThis.open = function(u) {{ if (u) __mossdl_record_url(String(u)); return null; }};
        globalThis.setTimeout = function(fn, ms) {{
            const idx = __timers.length;
            __timers.push(fn);
            __mossdl_schedule(ms || 0, typeof fn === 'function' ? `__timers[${{idx}}]()` : String(fn));
            return idx + 1;
        }};
        globalThis.setInterval = globalThis.setTimeout;
        globalThis.clearTimeout = function() {{}};
        globalThis.clearInterval = function() {{}};
        globalThis.document = {{
            readyState: 'complete',
            cookie: '',
            location: globalThis.location,
            getElementById(id) {{
                if (!__nodes[id]) __nodes[id] = __makeEl({{ id }});
                return __nodes[id];
            }},
            querySelector(sel) {{
                if (typeof sel === 'string' && sel.startsWith('#')) return this.getElementById(sel.slice(1));
                return __makeEl({{}});
            }},
            querySelectorAll() {{ return []; }},
            createElement(tag) {{ return __makeEl({{ id: '' }}); }},
            addEventListener(ev, fn) {{
                if (ev === 'DOMContentLoaded' && typeof fn === 'function') {{
                    try {{ fn(); }} catch (_) {{}}
                }}
            }},
        }};
        "#
    );

    let _ = ctx.eval(Source::from_bytes(bootstrap.as_bytes()));
    let _ = ObjectInitializer::new(ctx).property(js_string!("_ok"), true, Attribute::READONLY).build();
}

fn classify_js_error(err: &JsError) -> String {
    let msg = err.to_string();
    if let Some(rest) = msg.strip_prefix("ReferenceError: ") {
        let ident = rest.split_whitespace().next().unwrap_or("unknown");
        return format!("missing_api:{ident}");
    }
    if msg.contains("is not a function") {
        let token = msg.split(" is not a function").next().unwrap_or("fn");
        let short = token.rsplit('.').next().unwrap_or(token).trim();
        return format!("missing_api:{short}");
    }
    format!("js_error:{}", &msg[..msg.len().min(48)])
}

fn resolve_url(base: Option<&Url>, raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.starts_with('#') || trimmed.starts_with("javascript:") || trimmed.starts_with("mailto:") {
        return None;
    }
    if let Ok(u) = Url::parse(trimmed) {
        if u.scheme() == "http" || u.scheme() == "https" {
            return Some(u.to_string());
        }
        return None;
    }
    base.and_then(|b| b.join(trimmed).ok())
        .filter(|u| u.scheme() == "http" || u.scheme() == "https")
        .map(|u| u.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_js_menu_countdown_and_atob_in_milliseconds() {
        let html = r#"
            <html><body>
              <button onclick="openMirrors()">Download</button>
              <div id="mirrors"></div>
              <script>
                function openMirrors() {
                  setTimeout(function() {
                    var link = atob("aHR0cHM6Ly92aWtpbmdmaWxlLmNvbS9mL3Rlc3QxMjM=");
                    document.getElementById("mirrors").innerHTML = '<a href="' + link + '">VikingFile</a>';
                  }, 15000);
                }
              </script>
            </body></html>
        "#;
        let resp = run_tier15(&T15Request {
            url: "https://example.test/release".to_owned(),
            html: html.to_owned(),
            budget_ms: 100,
        });
        assert_eq!(resp.classification, "js_resolved");
        assert!(resp.discovered_urls.contains(&"https://vikingfile.com/f/test123".to_owned()));
        assert_eq!(resp.timers_fast_forwarded_ms, 15_000);
    }

    #[test]
    fn skips_waf_immediately() {
        let html = r#"<html><title>Just a moment...</title><body><div class="cf-turnstile"></div></body></html>"#;
        let resp = run_tier15(&T15Request {
            url: "https://cf.example/".to_owned(),
            html: html.to_owned(),
            budget_ms: 50,
        });
        assert_eq!(resp.classification, "skip_waf");
        assert_eq!(resp.bail_reason.as_deref(), Some("waf_detected"));
    }
}
