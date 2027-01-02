//! Lightweight Rust native-messaging host shim for MossDL Capture (Chrome/Edge/Firefox).
//!
//! Speaks Chrome/Firefox Native Messaging (4-byte little-endian length-prefixed JSON on
//! stdin/stdout) and forwards frames to the running MossDL engine over its authenticated
//! loopback bridge (`<data_dir>/browser_bridge.json`). Starts in <10 ms and ~2 MiB RAM.

mod launch;

use mossdl_native_host::{self as native_host, PROTOCOL_VERSION};

use serde::Deserialize;
use serde_json::{json, Value};
use std::env;
use std::fs::{self, OpenOptions};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const BRIDGE_INFO_FILENAME: &str = "browser_bridge.json";
const MAX_FRAME_BYTES: usize = 4 * 1024 * 1024;
const MAX_LOG_BYTES: u64 = 512 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
const AUTH_TIMEOUT: Duration = Duration::from_secs(3);

#[derive(Debug, Deserialize)]
struct BridgeInfo {
    port: u16,
    token: String,
}

fn log_diag(data_dir: &Path, message: &str) {
    let logs_dir = data_dir.join("logs");
    if fs::create_dir_all(&logs_dir).is_err() {
        return;
    }
    let log_path = logs_dir.join("native_host.log");
    if let Ok(meta) = fs::metadata(&log_path) {
        if meta.len() > MAX_LOG_BYTES {
            let rotated = logs_dir.join("native_host.log.1");
            let _ = fs::rename(&log_path, rotated);
        }
    }
    let epoch_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    let level = if message.contains("error") || message.contains("unavailable") || message.contains("rejected") {
        "WARN"
    } else {
        "INFO"
    };
    let line = json!({
        "epoch_ms": epoch_ms,
        "level": level,
        "tier": "native_host",
        "subsystem": "native_host:bridge",
        "message": message,
        "pid": std::process::id(),
    });
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&log_path) {
        let _ = writeln!(file, "{line}");
    }
}

fn read_frame<R: Read>(reader: &mut R) -> io::Result<Option<Vec<u8>>> {
    let mut header = [0u8; 4];
    let mut read = 0usize;
    while read < 4 {
        let n = reader.read(&mut header[read..])?;
        if n == 0 {
            if read == 0 {
                return Ok(None);
            }
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "truncated native-messaging frame header",
            ));
        }
        read += n;
    }
    let len = u32::from_le_bytes(header) as usize;
    if len > MAX_FRAME_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "native-messaging frame exceeds 4 MiB limit",
        ));
    }
    let mut payload = vec![0u8; len];
    reader.read_exact(&mut payload)?;
    Ok(Some(payload))
}

fn write_frame<W: Write>(writer: &mut W, payload: &[u8]) -> io::Result<()> {
    if payload.len() > MAX_FRAME_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "native-messaging response exceeds 4 MiB limit",
        ));
    }
    let len = (payload.len() as u32).to_le_bytes();
    writer.write_all(&len)?;
    writer.write_all(payload)?;
    writer.flush()
}

#[cfg(any(test, all(unix, not(target_os = "macos"))))]
fn pick_unix_data_dir(xdg_data_home: Option<&Path>, home: Option<&Path>) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    let mut push_unique = |path: PathBuf| {
        if !candidates.contains(&path) {
            candidates.push(path);
        }
    };
    if let Some(dir) = xdg_data_home.filter(|p| !p.as_os_str().is_empty()) {
        push_unique(dir.join("ai.transfer.manager"));
    }
    if let Some(h) = home.filter(|p| !p.as_os_str().is_empty()) {
        push_unique(h.join(".local").join("share").join("ai.transfer.manager"));
        push_unique(h.join(".config").join("ai.transfer.manager"));
    }
    if let Some(active) = candidates
        .iter()
        .find(|dir| dir.join(BRIDGE_INFO_FILENAME).is_file())
    {
        return Some(active.clone());
    }
    if let Some(existing) = candidates.iter().find(|dir| dir.exists()) {
        return Some(existing.clone());
    }
    candidates.into_iter().next()
}

fn resolve_data_dir(args: &[String]) -> PathBuf {
    for pair in args.windows(2) {
        if pair[0] == "--data-dir" && !pair[1].is_empty() {
            return PathBuf::from(&pair[1]);
        }
    }
    if let Ok(env_dir) = env::var("TRANSFER_DATA_DIR") {
        if !env_dir.trim().is_empty() {
            return PathBuf::from(env_dir);
        }
    }
    #[cfg(target_os = "windows")]
    {
        if let Ok(appdata) = env::var("APPDATA") {
            let candidate = PathBuf::from(appdata).join("ai.transfer.manager");
            return candidate;
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = env::var("HOME") {
            return PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join("ai.transfer.manager");
        }
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let home = env::var_os("HOME").map(PathBuf::from);
        let xdg = env::var_os("XDG_DATA_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        if let Some(dir) = pick_unix_data_dir(xdg.as_deref(), home.as_deref()) {
            return dir;
        }
    }
    env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .join(".transfer-manager")
}

struct AuthReader<'a>(&'a TcpStream, Instant);

impl Read for AuthReader<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let remaining = self.1.checked_duration_since(Instant::now())
            .ok_or(io::ErrorKind::TimedOut)?;
        self.0.set_read_timeout(Some(remaining))?;
        self.0.read(buf)
    }
}

fn connect_bridge(data_dir: &Path, deadline: Instant) -> Result<(TcpStream, u16), String> {
    let info_path = data_dir.join(BRIDGE_INFO_FILENAME);
    let raw = fs::read_to_string(&info_path)
        .map_err(|e| format!("bridge info unavailable ({}): {e}", info_path.display()))?;
    let info: BridgeInfo = serde_json::from_str(&raw)
        .map_err(|e| format!("bridge info malformed: {e}"))?;
    let addr: SocketAddr = ([127, 0, 0, 1], info.port).into();
    let timeout = CONNECT_TIMEOUT.min(deadline.saturating_duration_since(Instant::now()));
    let mut stream = TcpStream::connect_timeout(&addr, timeout)
        .map_err(|e| format!("TCP connect to 127.0.0.1:{} failed: {e}", info.port))?;
    let _ = stream.set_nodelay(true);
    let auth_deadline = deadline.min(Instant::now() + AUTH_TIMEOUT);
    stream.set_write_timeout(Some(auth_deadline.saturating_duration_since(Instant::now())))
        .map_err(|e| format!("bridge auth timeout setup failed: {e}"))?;

    let auth_bytes = serde_json::to_vec(&json!({ "auth": info.token }))
        .map_err(|e| format!("auth serialization failed: {e}"))?;
    write_frame(&mut stream, &auth_bytes)
        .map_err(|e| format!("bridge auth write failed on port {}: {e}", info.port))?;

    let reply_bytes = read_frame(&mut AuthReader(&stream, auth_deadline))
        .map_err(|e| format!("bridge auth read failed on port {}: {e}", info.port))?
        .ok_or_else(|| format!("bridge closed during auth on port {}", info.port))?;
    let reply: Value = serde_json::from_slice(&reply_bytes)
        .map_err(|e| format!("bridge auth reply invalid JSON: {e}"))?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(format!("bridge rejected auth token on port {}", info.port));
    }

    let _ = stream.set_read_timeout(None);
    let _ = stream.set_write_timeout(None);
    Ok((stream, info.port))
}

fn bridge_stdio(stream: TcpStream, data_dir: &Path, mut in_reader: impl Read) -> io::Result<()> {
    let reader_stream = stream.try_clone()?;
    let writer_stream = stream;
    let browser_closed = Arc::new(AtomicBool::new(false));
    let browser_closed_reader = Arc::clone(&browser_closed);
    let log_dir = data_dir.to_path_buf();

    // Thread A continuously pumps bridge -> browser stdout so MossDL shutting
    // down or restarting immediately tears down the native messaging port.
    let pump_out = thread::spawn(move || {
        let stdout = io::stdout();
        let mut out_writer = BufWriter::new(stdout.lock());
        let mut sock_reader = BufReader::new(reader_stream);
        loop {
            match read_frame(&mut sock_reader) {
                Ok(Some(reply)) => {
                    if write_frame(&mut out_writer, &reply).is_err() {
                        break;
                    }
                }
                Ok(None) | Err(_) => {
                    if !browser_closed_reader.load(Ordering::Acquire) {
                        log_diag(&log_dir, "bridge disconnected while browser port was open; exiting");
                        let _ = out_writer.flush();
                        std::process::exit(0);
                    }
                    break;
                }
            }
        }
    });

    let mut sock_writer = BufWriter::new(writer_stream.try_clone()?);
    let mut write_res = Ok(());
    while let Ok(Some(frame)) = read_frame(&mut in_reader) {
        if let Err(err) = write_frame(&mut sock_writer, &frame) {
            write_res = Err(err);
            break;
        }
    }
    let _ = sock_writer.flush();
    browser_closed.store(true, Ordering::Release);
    // Shut down only the write half so pending replies still drain to stdout.
    let _ = writer_stream.shutdown(Shutdown::Write);
    let _ = pump_out.join();
    write_res
}

fn fallback_engine_path() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    let dir = exe.parent()?;
    let bin_name = if cfg!(target_os = "windows") {
        "transfer-engine.exe"
    } else {
        "transfer-engine"
    };
    let candidates = [
        dir.join(bin_name),
        dir.join("..").join("transfer-engine").join(bin_name),
        dir.join("transfer-engine").join(bin_name),
    ];
    candidates.into_iter().find(|p| p.is_file())
}

fn spawn_fallback_engine(engine_path: &Path, data_dir: &Path) -> io::Result<i32> {
    let mut cmd = Command::new(engine_path);
    cmd.arg("--native")
        .arg(data_dir)
        .stdin(Stdio::inherit())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let status = cmd.status()?;
    Ok(status.code().unwrap_or(1))
}

fn offline_error_payload(request_bytes: &[u8], message: &str) -> Vec<u8> {
    let request_id = serde_json::from_slice::<Value>(request_bytes)
        .ok()
        .and_then(|v| v.get("request_id").and_then(Value::as_str).map(String::from));
    let payload = json!({
        "version": PROTOCOL_VERSION,
        "type": "error",
        "request_id": request_id,
        "code": "engine_offline",
        "message": message,
        "error": {
            "code": "engine_offline",
            "message": message,
        },
    });
    serde_json::to_vec(&payload).unwrap_or_else(|_| {
        b"{\"version\":\"browser-capture/1\",\"type\":\"error\",\"code\":\"engine_offline\",\"message\":\"MossDL is not running\",\"error\":{\"code\":\"engine_offline\",\"message\":\"MossDL is not running\"}}".to_vec()
    })
}

fn serve_offline(data_dir: &Path) -> io::Result<()> {
    let mut reader = BufReader::new(io::stdin().lock());
    while let Some(frame) = read_frame(&mut reader)? {
        let message = if launch::requested(&frame) {
            match launch::connect(data_dir) {
                Ok(mut stream) => {
                    // Keep the same buffered reader so pipelined frames survive startup.
                    write_frame(&mut stream, &frame)?;
                    return bridge_stdio(stream, data_dir, reader);
                }
                Err(reason) => {
                    log_diag(data_dir, &format!("desktop launch error: {reason}"));
                    "Could not start MossDL. Open it manually, repair the browser connection in Settings and retry."
                }
            }
        } else {
            "MossDL is not running. Open MossDL and reconnect."
        };
        write_frame(&mut io::stdout().lock(), &offline_error_payload(&frame, message))?;
    }
    Ok(())
}

fn arg_value(args: &[String], flag: &str) -> Option<String> {
    args.windows(2)
        .find(|pair| pair[0] == flag && !pair[1].is_empty())
        .map(|pair| pair[1].clone())
}

fn arg_values(args: &[String], flag: &str) -> Vec<String> {
    args.windows(2)
        .filter(|pair| pair[0] == flag && !pair[1].is_empty())
        .map(|pair| pair[1].clone())
        .collect()
}

fn run_cli_command(args: &[String], data_dir: &Path) -> Option<ExitCode> {
    let reg_root = arg_value(args, "--registration-root")
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir.join("browser-registration"));
    let host_path = arg_value(args, "--host-path")
        .map(PathBuf::from)
        .or_else(|| env::current_exe().ok());

    if args.iter().any(|a| a == "--register") {
        let Some(host) = host_path else {
            eprintln!("could not resolve native host executable path");
            return Some(ExitCode::FAILURE);
        };
        let extra_ids = arg_values(args, "--extra-id");
        let register_system = !args.iter().any(|a| a == "--no-system");
        return match native_host::install(&reg_root, &host, &extra_ids, register_system) {
            Ok(val) => {
                println!("{}", serde_json::to_string_pretty(&val).unwrap_or_default());
                Some(ExitCode::SUCCESS)
            }
            Err(err) => {
                eprintln!("{err}");
                Some(ExitCode::FAILURE)
            }
        };
    }

    if args.iter().any(|a| a == "--status") {
        let val = native_host::status(&reg_root, host_path.as_deref(), Some(data_dir));
        println!("{}", serde_json::to_string_pretty(&val).unwrap_or_default());
        return Some(ExitCode::SUCCESS);
    }

    if args.iter().any(|a| a == "--unregister") {
        let unregister_system = !args.iter().any(|a| a == "--no-system");
        return match native_host::uninstall(&reg_root, unregister_system) {
            Ok(val) => {
                println!("{}", serde_json::to_string_pretty(&val).unwrap_or_default());
                Some(ExitCode::SUCCESS)
            }
            Err(err) => {
                eprintln!("{err}");
                Some(ExitCode::FAILURE)
            }
        };
    }

    None
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let data_dir = resolve_data_dir(&args);
    if let Some(code) = run_cli_command(&args, &data_dir) {
        return code;
    }

    let allow_fallback = args.iter().any(|a| a == "--allow-fallback")
        && !args.iter().any(|a| a == "--no-fallback");

    match connect_bridge(&data_dir, Instant::now() + CONNECT_TIMEOUT + AUTH_TIMEOUT) {
        Ok((stream, port)) => {
            log_diag(
                &data_dir,
                &format!("connected to bridge on 127.0.0.1:{port} (data_dir={})", data_dir.display()),
            );
            return match bridge_stdio(stream, &data_dir, BufReader::new(io::stdin().lock())) {
                Ok(()) => ExitCode::SUCCESS,
                Err(err) => {
                    log_diag(&data_dir, &format!("bridge stdio ended with error: {err}"));
                    ExitCode::FAILURE
                }
            };
        }
        Err(reason) => {
            log_diag(
                &data_dir,
                &format!("bridge unavailable (data_dir={}): {reason}", data_dir.display()),
            );
        }
    }

    if allow_fallback {
        if let Some(engine_path) = fallback_engine_path() {
            log_diag(&data_dir, "spawning explicit fallback engine");
            if let Ok(code) = spawn_fallback_engine(&engine_path, &data_dir) {
                return ExitCode::from(code as u8);
            }
        }
    }

    match serve_offline(&data_dir) {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => ExitCode::FAILURE,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn frame_roundtrip_and_eof() {
        let mut buf = Vec::new();
        let msg = br#"{"version":"browser-capture/1","type":"hello"}"#;
        write_frame(&mut buf, msg).unwrap();

        let mut cursor = Cursor::new(buf);
        let decoded = read_frame(&mut cursor).unwrap().unwrap();
        assert_eq!(decoded, msg);
        assert!(read_frame(&mut cursor).unwrap().is_none());
    }

    #[test]
    fn oversized_frame_rejected() {
        let too_big = ((MAX_FRAME_BYTES as u32) + 1).to_le_bytes();
        let mut cursor = Cursor::new(too_big.to_vec());
        let err = read_frame(&mut cursor).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidData);
    }

    #[test]
    fn resolve_data_dir_prefers_cli_flag() {
        let args = vec![
            "mossdl-native-host".to_string(),
            "--data-dir".to_string(),
            "/tmp/custom-mossdl".to_string(),
        ];
        assert_eq!(resolve_data_dir(&args), PathBuf::from("/tmp/custom-mossdl"));
    }

    #[test]
    fn offline_error_includes_nested_and_legacy_fields() {
        let req = br#"{"version":"browser-capture/1","type":"hello","request_id":"req-42"}"#;
        let out = offline_error_payload(req, "MossDL is not running");
        let parsed: Value = serde_json::from_slice(&out).unwrap();
        assert_eq!(parsed["version"], PROTOCOL_VERSION);
        assert_eq!(parsed["type"], "error");
        assert_eq!(parsed["code"], "engine_offline");
        assert_eq!(parsed["message"], "MossDL is not running");
        assert_eq!(parsed["error"]["code"], "engine_offline");
        assert_eq!(parsed["error"]["message"], "MossDL is not running");
        assert_eq!(parsed["request_id"], "req-42");
    }

    #[test]
    fn pick_unix_data_dir_finds_active_bridge_when_xdg_is_overridden() {
        let root = env::temp_dir().join(format!(
            "mossdl-native-host-unix-dir-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        let sandbox_xdg = root.join("snap-firefox-xdg");
        let home = root.join("home");
        let real_data = home.join(".local").join("share").join("ai.transfer.manager");
        fs::create_dir_all(&sandbox_xdg).unwrap();
        fs::create_dir_all(&real_data).unwrap();
        fs::write(real_data.join(BRIDGE_INFO_FILENAME), b"{}").unwrap();

        let chosen = pick_unix_data_dir(Some(&sandbox_xdg), Some(&home)).unwrap();
        assert_eq!(chosen, real_data);
        let _ = fs::remove_dir_all(&root);
    }
}
