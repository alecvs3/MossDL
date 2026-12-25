//! Head-to-head benchmark binary for `mossdl-stealth-cdp`.
//!
//! Driven by the Phase 0 fair benchmark script: connects to the local fixture
//! server, runs `warm_idle` -> `single_active` -> `peak_3x` -> `post_close`,
//! prints structured JSON lines (`STATE:<name>` / `RESULT:<json>`) so the
//! parent harness measures full process-tree active RAM with `psutil`.

use std::io::{self, BufRead, Write};
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::{default_clearcote_path, LaunchOptions, StealthBrowser};
use serde_json::json;

const FINGERPRINT_JS: &str = r#"(async () => {
  let cdpStackLeak = false;
  try {
    const err = new Error();
    Object.defineProperty(err, 'stack', {
      configurable: true,
      get() { cdpStackLeak = true; return ''; }
    });
    console.debug(err);
  } catch (e) {}

  let webglVendor = null;
  let webglRenderer = null;
  try {
    const glCanvas = document.createElement('canvas');
    const gl = glCanvas.getContext('webgl') || glCanvas.getContext('experimental-webgl');
    if (gl) {
      const dbg = gl.getExtension('WEBGL_debug_renderer_info');
      if (dbg) {
        webglVendor = gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL);
        webglRenderer = gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL);
      }
    }
  } catch (e) {}

  let canvasLen = 0;
  let canvasSample = '';
  try {
    const c = document.getElementById('c') || document.createElement('canvas');
    const ctx = c.getContext('2d');
    ctx.textBaseline = 'top';
    ctx.font = '14px Arial';
    ctx.fillStyle = '#f60';
    ctx.fillRect(10, 10, 100, 30);
    ctx.fillStyle = '#069';
    ctx.fillText('MossDL Clearcote FP Check 123', 12, 16);
    const data = c.toDataURL();
    canvasLen = data.length;
    canvasSample = data.slice(0, 80);
  } catch (e) {}

  let audioSampleRate = null;
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) {
      const ac = new AC();
      audioSampleRate = ac.sampleRate;
      await ac.close();
    }
  } catch (e) {}

  const plugins = Array.from(navigator.plugins || []).map(p => p.name).sort();
  const chromeKeys = window.chrome ? Object.keys(window.chrome).sort() : null;
  const v = document.createElement('video');
  const codecs = {
    h264: v.canPlayType('video/mp4; codecs="avc1.42E01E"'),
    vp9: v.canPlayType('video/webm; codecs="vp9"'),
    opus: v.canPlayType('audio/ogg; codecs="opus"'),
  };
  let uaDataBrands = null;
  let uaDataPlatform = null;
  if (navigator.userAgentData) {
    uaDataBrands = (navigator.userAgentData.brands || []).map(b => b.brand + ':' + b.version);
    uaDataPlatform = navigator.userAgentData.platform;
  }

  return {
    cdp_stack_leak: cdpStackLeak,
    webdriver: navigator.webdriver,
    user_agent: navigator.userAgent,
    ua_brands: uaDataBrands,
    ua_platform: uaDataPlatform,
    languages: Array.from(navigator.languages || []),
    hardware_concurrency: navigator.hardwareConcurrency,
    device_memory: navigator.deviceMemory ?? null,
    pdf_viewer_enabled: navigator.pdfViewerEnabled,
    plugins_count: plugins.length,
    plugins_names: plugins,
    chrome_present: Boolean(window.chrome),
    chrome_keys: chromeKeys,
    webgl_vendor: webglVendor,
    webgl_renderer: webglRenderer,
    is_swiftshader: Boolean(webglRenderer && /swiftshader/i.test(webglRenderer)),
    webrtc_present: typeof RTCPeerConnection === 'function',
    media_capabilities_present: Boolean(navigator.mediaCapabilities),
    codecs,
    audio_sample_rate: audioSampleRate,
    canvas_len: canvasLen,
    canvas_sample: canvasSample,
    outer_width_gt_0: window.outerWidth > 0,
    outer_height_gt_0: window.outerHeight > 0,
  };
})()"#;

fn signal_and_wait(state: &str) {
    println!("STATE:{state}");
    let _ = io::stdout().flush();
    let mut line = String::new();
    let _ = io::stdin().lock().read_line(&mut line);
}

#[tokio::main]
async fn main() -> Result<(), String> {
    let mut args = std::env::args().skip(1);
    let mut base_url = String::new();
    let mut capture_fp = true;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--url" => base_url = args.next().unwrap_or_default(),
            "--no-fp" => capture_fp = false,
            _ => {}
        }
    }
    if base_url.is_empty() {
        return Err("Usage: bench-stealth-cdp --url <http://127.0.0.1:port>".to_owned());
    }

    let exe = default_clearcote_path().ok_or("Clearcote executable not found")?;

    let t_launch0 = Instant::now();
    let browser = StealthBrowser::launch(LaunchOptions::new(exe)).await?;
    let launch_ms = t_launch0.elapsed().as_secs_f64() * 1000.0;

    // 1. Warm idle
    tokio::time::sleep(Duration::from_millis(1200)).await;
    signal_and_wait("warm_idle");

    // 2. Single active solve/explore page with in-process Rust Fetch interception
    let t_ctx0 = Instant::now();
    let ctx1 = browser.new_context(None).await?;
    let mut page1 = ctx1.new_page(1280, 720).await?;
    page1.enable_fetch_intercept(|_url, _rtype| false).await?;

    let t_nav0 = Instant::now();
    page1
        .goto(&format!("{base_url}/page1"), Duration::from_secs(15))
        .await?;
    let _ = page1.evaluate("window.__sub_done").await?;
    let nav_ms = t_nav0.elapsed().as_secs_f64() * 1000.0;
    let first_ctx_and_nav_ms = t_ctx0.elapsed().as_secs_f64() * 1000.0;
    let route_hits = page1.fetch_hits();

    let fp = if capture_fp {
        Some(page1.evaluate(FINGERPRINT_JS).await?)
    } else {
        None
    };

    tokio::time::sleep(Duration::from_millis(600)).await;
    signal_and_wait("single_active");

    // 3. Peak concurrency: 3 concurrent isolated contexts
    let ctx2 = browser.new_context(None).await?;
    let ctx3 = browser.new_context(None).await?;
    let mut p2 = ctx2.new_page(1280, 720).await?;
    let mut p3 = ctx3.new_page(1280, 720).await?;
    p2.enable_fetch_intercept(|_u, _t| false).await?;
    p3.enable_fetch_intercept(|_u, _t| false).await?;
    let url2 = format!("{base_url}/page2");
    let url3 = format!("{base_url}/page3");
    let (r2, r3) = tokio::join!(
        p2.goto(&url2, Duration::from_secs(15)),
        p3.goto(&url3, Duration::from_secs(15)),
    );
    r2?;
    r3?;
    let _ = tokio::join!(
        p2.evaluate("window.__sub_done"),
        p3.evaluate("window.__sub_done"),
    );

    tokio::time::sleep(Duration::from_millis(800)).await;
    signal_and_wait("peak_3x");

    // 4. Post-close reclaim
    let _ = tokio::join!(ctx1.close(), ctx2.close(), ctx3.close());
    tokio::time::sleep(Duration::from_millis(1200)).await;
    signal_and_wait("post_close");

    let out = json!({
        "timings_ms": {
            "driver_start_ms": 0.0,
            "browser_launch_ms": (launch_ms * 10.0).round() / 10.0,
            "first_ctx_and_nav_ms": (first_ctx_and_nav_ms * 10.0).round() / 10.0,
            "nav_with_20_routes_ms": (nav_ms * 10.0).round() / 10.0,
            "route_hits": route_hits,
        },
        "fingerprint": fp,
    });
    println!("RESULT:{out}");
    let _ = io::stdout().flush();

    browser.close().await?;
    Ok(())
}
