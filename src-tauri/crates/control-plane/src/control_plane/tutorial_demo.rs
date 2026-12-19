//! Ephemeral local loopback HTTP server for interactive onboarding & feature tutorials.
//!
//! Serves deterministic virtual payloads with full HTTP `Range` support and gentle
//! throughput pacing (~2 seconds per sample) so `transfer-core` executes real
//! multi-connection downloads with real progress, speed, and multipart grouping
//! without touching external networks or waking Python unnecessarily.

use serde_json::{json, Value};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

pub const DEMO_DIR_NAME: &str = "tutorial-demo";
pub const DEMO_URL_MARKER_MULTIPART: &str = "/files/MossDL-Showcase-Pack.";
pub const DEMO_URL_MARKER_VIDEO: &str = "/media/MossDL-4K-Tour-Clip.mp4";
pub const DEMO_EXPLORE_PATH: &str = "/explore";

const MULTIPART_SIZE_BYTES: u64 = 6 * 1024 * 1024; // 6 MiB per part (3 parts = 18 MiB)
const VIDEO_SIZE_BYTES: u64 = 8 * 1024 * 1024; // 8 MiB sample clip
const CHUNK_SIZE: usize = 64 * 1024; // 64 KiB
// Target ~4.0s per part so users have time to read the card, see live speeds, and try pause/right-click.
const MULTIPART_BYTES_PER_SEC: f64 = 1.5 * 1024.0 * 1024.0;
const VIDEO_BYTES_PER_SEC: f64 = 2.0 * 1024.0 * 1024.0;

struct RunningDemo {
    port: u16,
    demo_dir: PathBuf,
    shutdown: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

pub struct TutorialDemoServer {
    data_dir: PathBuf,
    running: Mutex<Option<RunningDemo>>,
}

impl TutorialDemoServer {
    pub fn new(data_dir: PathBuf) -> Self {
        Self {
            data_dir,
            running: Mutex::new(None),
        }
    }

    pub fn demo_dir(&self) -> PathBuf {
        self.data_dir.join(DEMO_DIR_NAME)
    }

    pub fn start(&self) -> Result<Value, String> {
        let mut guard = self
            .running
            .lock()
            .map_err(|_| "tutorial demo mutex poisoned".to_string())?;
        if let Some(active) = guard.as_ref() {
            return Ok(session_payload(active.port, &active.demo_dir));
        }

        let demo_dir = self.demo_dir();
        let _ = fs::remove_dir_all(&demo_dir);
        fs::create_dir_all(&demo_dir)
            .map_err(|e| format!("failed to create tutorial demo dir: {e}"))?;

        let listener = TcpListener::bind("127.0.0.1:0")
            .map_err(|e| format!("failed to bind tutorial demo server: {e}"))?;
        let port = listener
            .local_addr()
            .map_err(|e| format!("failed to inspect demo port: {e}"))?
            .port();

        let shutdown = Arc::new(AtomicBool::new(false));
        let shutdown_bg = Arc::clone(&shutdown);
        let handle = thread::Builder::new()
            .name("mossdl-tutorial-demo".to_string())
            .spawn(move || serve_loop(listener, port, shutdown_bg))
            .map_err(|e| format!("failed to spawn tutorial demo thread: {e}"))?;

        *guard = Some(RunningDemo {
            port,
            demo_dir: demo_dir.clone(),
            shutdown,
            handle: Some(handle),
        });
        Ok(session_payload(port, &demo_dir))
    }

    pub fn status(&self) -> Value {
        let guard = match self.running.lock() {
            Ok(g) => g,
            Err(_) => return json!({ "running": false }),
        };
        match guard.as_ref() {
            Some(active) => session_payload(active.port, &active.demo_dir),
            None => json!({ "running": false }),
        }
    }

    pub fn stop(&self) -> Value {
        let stopped = {
            let mut guard = match self.running.lock() {
                Ok(g) => g,
                Err(_) => return json!({ "running": false, "cleaned": false }),
            };
            guard.take()
        };

        if let Some(mut active) = stopped {
            active.shutdown.store(true, Ordering::SeqCst);
            let _ = TcpStream::connect(("127.0.0.1", active.port));
            if let Some(handle) = active.handle.take() {
                let _ = handle.join();
            }
        }

        let cleaned = cleanup_demo_dir(&self.data_dir);
        json!({ "running": false, "cleaned": cleaned })
    }
}

impl Drop for TutorialDemoServer {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

/// Remove any leftover `tutorial-demo` directory from a previous session or crash.
pub fn cleanup_demo_dir(data_dir: &Path) -> bool {
    let dir = data_dir.join(DEMO_DIR_NAME);
    if !dir.exists() {
        return false;
    }
    fs::remove_dir_all(&dir).is_ok()
}

fn session_payload(port: u16, demo_dir: &Path) -> Value {
    let base = format!("http://127.0.0.1:{port}");
    json!({
        "running": true,
        "port": port,
        "base_url": base,
        "demo_dir": demo_dir.to_string_lossy(),
        "explore_url": format!("{base}{DEMO_EXPLORE_PATH}"),
        "video_url": format!("{base}{DEMO_URL_MARKER_VIDEO}"),
        "multipart_urls": [
            format!("{base}/files/MossDL-Showcase-Pack.part01.rar"),
            format!("{base}/files/MossDL-Showcase-Pack.part02.rar"),
            format!("{base}/files/MossDL-Showcase-Pack.part03.rar"),
        ],
    })
}

fn serve_loop(listener: TcpListener, port: u16, shutdown: Arc<AtomicBool>) {
    for incoming in listener.incoming() {
        if shutdown.load(Ordering::SeqCst) {
            break;
        }
        let Ok(stream) = incoming else { continue };
        let shutdown_conn = Arc::clone(&shutdown);
        let _ = thread::Builder::new()
            .name("mossdl-demo-conn".to_string())
            .spawn(move || handle_connection(stream, port, shutdown_conn));
    }
}

struct VirtualAsset {
    filename: &'static str,
    content_type: &'static str,
    size: u64,
    bytes_per_sec: f64,
    seed: u8,
}

fn resolve_asset(path: &str) -> Option<VirtualAsset> {
    match path {
        "/files/MossDL-Showcase-Pack.part01.rar" => Some(VirtualAsset {
            filename: "MossDL-Showcase-Pack.part01.rar",
            content_type: "application/vnd.rar",
            size: MULTIPART_SIZE_BYTES,
            bytes_per_sec: MULTIPART_BYTES_PER_SEC,
            seed: 0x31,
        }),
        "/files/MossDL-Showcase-Pack.part02.rar" => Some(VirtualAsset {
            filename: "MossDL-Showcase-Pack.part02.rar",
            content_type: "application/vnd.rar",
            size: MULTIPART_SIZE_BYTES,
            bytes_per_sec: MULTIPART_BYTES_PER_SEC,
            seed: 0x32,
        }),
        "/files/MossDL-Showcase-Pack.part03.rar" => Some(VirtualAsset {
            filename: "MossDL-Showcase-Pack.part03.rar",
            content_type: "application/vnd.rar",
            size: MULTIPART_SIZE_BYTES,
            bytes_per_sec: MULTIPART_BYTES_PER_SEC,
            seed: 0x33,
        }),
        "/media/MossDL-4K-Tour-Clip.mp4" => Some(VirtualAsset {
            filename: "MossDL-4K-Tour-Clip.mp4",
            content_type: "video/mp4",
            size: VIDEO_SIZE_BYTES,
            bytes_per_sec: VIDEO_BYTES_PER_SEC,
            seed: 0x56,
        }),
        _ => None,
    }
}

fn handle_connection(mut stream: TcpStream, port: u16, shutdown: Arc<AtomicBool>) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(10)));

    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });

    let mut request_line = String::new();
    if reader.read_line(&mut request_line).unwrap_or(0) == 0 {
        return;
    }
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("GET");
    let raw_path = parts.next().unwrap_or("/");
    let path = raw_path.split('?').next().unwrap_or("/");

    let mut range_header: Option<String> = None;
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).unwrap_or(0) == 0 {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            break;
        }
        if let Some((k, v)) = trimmed.split_once(':') {
            if k.eq_ignore_ascii_case("range") {
                range_header = Some(v.trim().to_string());
            }
        }
    }

    if path == "/health" {
        let _ = write_simple(&mut stream, "200 OK", "text/plain; charset=utf-8", b"ok");
        return;
    }

    if path == DEMO_EXPLORE_PATH || path == "/" {
        let html = build_explore_html(port);
        let _ = write_simple(&mut stream, "200 OK", "text/html; charset=utf-8", html.as_bytes());
        return;
    }

    let Some(asset) = resolve_asset(path) else {
        let _ = write_simple(&mut stream, "404 Not Found", "text/plain", b"Not Found");
        return;
    };

    let (status, start, end) = match range_header.as_deref().and_then(|h| parse_range(h, asset.size)) {
        Some((s, e)) => ("206 Partial Content", s, e),
        None => ("200 OK", 0, asset.size - 1),
    };
    let len = end - start + 1;

    let mut headers = format!(
        "HTTP/1.1 {status}\r\n\
         Content-Type: {ct}\r\n\
         Content-Length: {len}\r\n\
         Accept-Ranges: bytes\r\n\
         Content-Disposition: attachment; filename=\"{name}\"\r\n\
         ETag: \"mossdl-demo-{seed}\"\r\n\
         Connection: close\r\n",
        ct = asset.content_type,
        name = asset.filename,
        seed = asset.seed,
    );
    if status.starts_with("206") {
        headers.push_str(&format!("Content-Range: bytes {start}-{end}/{total}\r\n", total = asset.size));
    }
    headers.push_str("\r\n");

    if stream.write_all(headers.as_bytes()).is_err() {
        return;
    }
    if method.eq_ignore_ascii_case("HEAD") {
        let _ = stream.flush();
        return;
    }

    let mut buf = vec![asset.seed; CHUNK_SIZE];
    // Give multipart files a realistic RAR5 magic prefix at offset 0.
    let started = Instant::now();
    let mut sent: u64 = 0;

    while sent < len && !shutdown.load(Ordering::Relaxed) {
        let to_send = ((len - sent) as usize).min(CHUNK_SIZE);
        if start == 0 && sent == 0 && asset.filename.ends_with(".rar") && to_send >= 8 {
            buf[..8].copy_from_slice(b"Rar!\x1a\x07\x01\x00");
        } else if start == 0 && sent == 0 {
            buf[..8].fill(asset.seed);
        }
        if stream.write_all(&buf[..to_send]).is_err() {
            break;
        }
        sent += to_send as u64;

        let expected = Duration::from_secs_f64(sent as f64 / asset.bytes_per_sec);
        let elapsed = started.elapsed();
        if expected > elapsed {
            let sleep_dur = (expected - elapsed).min(Duration::from_millis(40));
            thread::sleep(sleep_dur);
        }
    }
    let _ = stream.flush();
}

fn write_simple(stream: &mut TcpStream, status: &str, content_type: &str, body: &[u8]) -> std::io::Result<()> {
    let header = format!(
        "HTTP/1.1 {status}\r\n\
         Content-Type: {content_type}\r\n\
         Content-Length: {}\r\n\
         Connection: close\r\n\r\n",
        body.len()
    );
    stream.write_all(header.as_bytes())?;
    stream.write_all(body)?;
    stream.flush()
}

fn parse_range(header: &str, total: u64) -> Option<(u64, u64)> {
    let spec = header.strip_prefix("bytes=")?;
    let first = spec.split(',').next()?.trim();
    let (s, e) = first.split_once('-')?;
    if s.is_empty() {
        let suffix: u64 = e.parse().ok()?;
        let start = total.saturating_sub(suffix);
        return Some((start, total - 1));
    }
    let start: u64 = s.parse().ok()?;
    let end: u64 = if e.is_empty() { total - 1 } else { e.parse().ok()? };
    if start >= total || end < start {
        return None;
    }
    Some((start, end.min(total - 1)))
}

fn build_explore_html(port: u16) -> String {
    let base = format!("http://127.0.0.1:{port}");
    format!(
        r#"<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>MossDL Showcase — Multipart Pack &amp; Video</title>
</head>
<body>
  <main>
    <h1>MossDL Interactive Showcase</h1>
    <section>
      <h2>Multipart Archive Pack (3 parts · 18 MB)</h2>
      <ul>
        <li><a href="{base}/files/MossDL-Showcase-Pack.part01.rar">MossDL-Showcase-Pack.part01.rar</a></li>
        <li><a href="{base}/files/MossDL-Showcase-Pack.part02.rar">MossDL-Showcase-Pack.part02.rar</a></li>
        <li><a href="{base}/files/MossDL-Showcase-Pack.part03.rar">MossDL-Showcase-Pack.part03.rar</a></li>
      </ul>
    </section>
    <section>
      <h2>Video &amp; YouTube Links</h2>
      <ul>
        <li><a href="{base}/media/MossDL-4K-Tour-Clip.mp4">MossDL-4K-Tour-Clip.mp4</a></li>
        <li><a href="https://www.youtube.com/watch?v=aqz-KE-bpKQ">Big Buck Bunny 60fps 4K (YouTube Sample)</a></li>
      </ul>
    </section>
  </main>
</body>
</html>"#
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    #[test]
    fn demo_server_serves_explore_head_range_and_cleans_up() {
        let tmp = std::env::temp_dir().join(format!("mossdl-demo-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let srv = TutorialDemoServer::new(tmp.clone());

        let started = srv.start().expect("start demo server");
        assert_eq!(started["running"], true);
        let port = started["port"].as_u64().expect("port") as u16;
        assert!(srv.demo_dir().exists());

        // Check /explore HTML
        let mut s1 = TcpStream::connect(("127.0.0.1", port)).unwrap();
        s1.write_all(b"GET /explore HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").unwrap();
        let mut resp1 = String::new();
        s1.read_to_string(&mut resp1).unwrap();
        assert!(resp1.starts_with("HTTP/1.1 200 OK"));
        assert!(resp1.contains("MossDL-Showcase-Pack.part01.rar"));
        assert!(resp1.contains("youtube.com/watch?v="));

        // Check HEAD on multipart asset
        let mut s2 = TcpStream::connect(("127.0.0.1", port)).unwrap();
        s2.write_all(b"HEAD /files/MossDL-Showcase-Pack.part01.rar HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").unwrap();
        let mut resp2 = String::new();
        s2.read_to_string(&mut resp2).unwrap();
        assert!(resp2.starts_with("HTTP/1.1 200 OK"));
        assert!(resp2.contains("Accept-Ranges: bytes"));
        assert!(resp2.contains(&format!("Content-Length: {MULTIPART_SIZE_BYTES}")));

        // Check Range 206 on multipart asset
        let mut s3 = TcpStream::connect(("127.0.0.1", port)).unwrap();
        s3.write_all(b"GET /files/MossDL-Showcase-Pack.part01.rar HTTP/1.1\r\nHost: 127.0.0.1\r\nRange: bytes=0-15\r\n\r\n").unwrap();
        let mut resp3 = Vec::new();
        s3.read_to_end(&mut resp3).unwrap();
        let text = String::from_utf8_lossy(&resp3);
        assert!(text.starts_with("HTTP/1.1 206 Partial Content"));
        assert!(text.contains(&format!("Content-Range: bytes 0-15/{MULTIPART_SIZE_BYTES}")));
        assert!(text.contains("Rar!"));

        let stopped = srv.stop();
        assert_eq!(stopped["running"], false);
        assert!(!srv.demo_dir().exists());
        let _ = fs::remove_dir_all(&tmp);
    }
}
