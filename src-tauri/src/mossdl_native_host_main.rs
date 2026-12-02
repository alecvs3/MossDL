//! Lightweight Rust native-messaging host shim for MossDL Capture (Chrome/Edge/Firefox).
//!
//! Speaks Chrome/Firefox Native Messaging (4-byte little-endian length-prefixed JSON on
//! stdin/stdout) and forwards frames to the running MossDL engine over its authenticated
//! loopback bridge (`<data_dir>/browser_bridge.json`). Starts in <10 ms and ~2 MiB RAM
//! instead of spawning a second frozen Python interpreter per browser connection.

use serde::Deserialize;
use serde_json::{json, Value};
use std::env;
use std::fs;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::Duration;

const PROTOCOL_VERSION: &str = "browser-capture/1";
const BRIDGE_INFO_FILENAME: &str = "browser_bridge.json";
const MAX_FRAME_BYTES: usize = 4 * 1024 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
const AUTH_TIMEOUT: Duration = Duration::from_secs(3);

#[derive(Debug, Deserialize)]
struct BridgeInfo {
    port: u16,
    token: String,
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
            if candidate.exists() {
                return candidate;
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = env::var("HOME") {
            let candidate = PathBuf::from(home)
                .join("Library")
                .join("Application Support")
                .join("ai.transfer.manager");
            if candidate.exists() {
                return candidate;
            }
        }
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let home = env::var("HOME").ok().map(PathBuf::from);
        let xdg = env::var("XDG_DATA_HOME")
            .ok()
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| home.as_ref().map(|h| h.join(".local").join("share")));
        if let Some(dir) = xdg {
            let candidate = dir.join("ai.transfer.manager");
            if candidate.exists() {
                return candidate;
            }
        }
        if let Some(h) = home {
            let candidate = h.join(".config").join("ai.transfer.manager");
            if candidate.exists() {
                return candidate;
            }
        }
    }
    env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .join(".transfer-manager")
}

fn connect_bridge(data_dir: &Path) -> io::Result<TcpStream> {
    let info_path = data_dir.join(BRIDGE_INFO_FILENAME);
    let raw = fs::read_to_string(&info_path)?;
    let info: BridgeInfo = serde_json::from_str(&raw)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let addr: SocketAddr = ([127, 0, 0, 1], info.port).into();
    let mut stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT)?;
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(AUTH_TIMEOUT));
    let _ = stream.set_write_timeout(Some(AUTH_TIMEOUT));

    let auth_bytes = serde_json::to_vec(&json!({ "auth": info.token }))
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    write_frame(&mut stream, &auth_bytes)?;

    let reply_bytes = read_frame(&mut stream)?.ok_or_else(|| {
        io::Error::new(io::ErrorKind::UnexpectedEof, "bridge closed during auth")
    })?;
    let reply: Value = serde_json::from_slice(&reply_bytes)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    if reply.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "bridge rejected auth token",
        ));
    }

    let _ = stream.set_read_timeout(None);
    let _ = stream.set_write_timeout(None);
    Ok(stream)
}

fn bridge_stdio(stream: TcpStream) -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut in_reader = BufReader::new(stdin.lock());
    let mut out_writer = BufWriter::new(stdout.lock());
    let mut sock_reader = BufReader::new(stream.try_clone()?);
    let mut sock_writer = BufWriter::new(stream);

    while let Some(frame) = read_frame(&mut in_reader)? {
        write_frame(&mut sock_writer, &frame)?;
        match read_frame(&mut sock_reader)? {
            Some(reply) => write_frame(&mut out_writer, &reply)?,
            None => {
                let err = offline_error_payload(&frame, "MossDL desktop engine disconnected");
                write_frame(&mut out_writer, &err)?;
                break;
            }
        }
    }
    Ok(())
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
    });
    serde_json::to_vec(&payload).unwrap_or_else(|_| {
        b"{\"version\":\"browser-capture/1\",\"type\":\"error\",\"code\":\"engine_offline\",\"message\":\"MossDL desktop app is not running\"}".to_vec()
    })
}

fn serve_offline_errors() -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut in_reader = BufReader::new(stdin.lock());
    let mut out_writer = BufWriter::new(stdout.lock());
    while let Some(frame) = read_frame(&mut in_reader)? {
        let err = offline_error_payload(&frame, "MossDL desktop app is not running");
        write_frame(&mut out_writer, &err)?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let no_fallback = args.iter().any(|a| a == "--no-fallback");
    let data_dir = resolve_data_dir(&args);

    if let Ok(stream) = connect_bridge(&data_dir) {
        return match bridge_stdio(stream) {
            Ok(()) => ExitCode::SUCCESS,
            Err(_) => ExitCode::FAILURE,
        };
    }

    if !no_fallback {
        if let Some(engine_path) = fallback_engine_path() {
            if let Ok(code) = spawn_fallback_engine(&engine_path, &data_dir) {
                return ExitCode::from(code as u8);
            }
        }
    }

    match serve_offline_errors() {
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
    fn offline_error_preserves_request_id() {
        let req = br#"{"version":"browser-capture/1","type":"hello","request_id":"req-42"}"#;
        let out = offline_error_payload(req, "offline");
        let parsed: Value = serde_json::from_slice(&out).unwrap();
        assert_eq!(parsed["version"], PROTOCOL_VERSION);
        assert_eq!(parsed["type"], "error");
        assert_eq!(parsed["code"], "engine_offline");
        assert_eq!(parsed["request_id"], "req-42");
    }
}
