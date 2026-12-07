use super::crypto::{
    decrypt_cnl2, extract_cnl_key, extract_safe_urls, parse_passwords, sanitize_http_url,
    sanitize_package_name, MAX_URLS_PER_BATCH,
};
use super::server::{CnlBatch, CnlServer};
use aes::cipher::{block_padding::Pkcs7, BlockEncryptMut, KeyIvInit};
use base64::Engine as _;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

type Aes128CbcEnc = cbc::Encryptor<aes::Aes128>;

const OFFICIAL_JD_JK: &str = "function f(){ return '31323334353637383930393837363534';}";
const OFFICIAL_JD_CRYPTED: &str =
    "DRurBGEf2ntP7Z0WDkMP8e1ZeK7PswJGeBHCg4zEYXZSE3Qqxsbi5EF1KosgkKQ9SL8qOOUAI+eDPFypAtQS9A==";
const OFFICIAL_JD_URL: &str = "http://rapidshare.com/files/285626259/jDownloader.dmg";

fn hex_bytes(s: &str) -> [u8; 16] {
    let mut out = [0u8; 16];
    for i in 0..16 {
        out[i] = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).unwrap();
    }
    out
}

fn encrypt_cnl2_pkcs7(plaintext: &str, hex_key: &str) -> String {
    let key = hex_bytes(hex_key);
    let raw = plaintext.as_bytes();
    let mut buf = vec![0u8; raw.len() + 16];
    buf[..raw.len()].copy_from_slice(raw);
    let ct = Aes128CbcEnc::new(&key.into(), &key.into())
        .encrypt_padded_mut::<Pkcs7>(&mut buf, raw.len())
        .unwrap();
    base64::engine::general_purpose::STANDARD.encode(ct)
}

async fn http_request(
    port: u16,
    method: &str,
    path: &str,
    headers: &[(&str, &str)],
    body: &[u8],
) -> (u16, HashMap<String, String>, Vec<u8>) {
    let mut stream = TcpStream::connect(("127.0.0.1", port)).await.unwrap();
    let mut req = format!("{method} {path} HTTP/1.1\r\n");
    let has_host = headers.iter().any(|(k, _)| k.eq_ignore_ascii_case("host"));
    if !has_host {
        req.push_str(&format!("Host: 127.0.0.1:{port}\r\n"));
    }
    let has_cl = headers
        .iter()
        .any(|(k, _)| k.eq_ignore_ascii_case("content-length"));
    for (k, v) in headers {
        req.push_str(&format!("{k}: {v}\r\n"));
    }
    if !body.is_empty() && !has_cl {
        req.push_str(&format!("Content-Length: {}\r\n", body.len()));
    }
    req.push_str("\r\n");
    stream.write_all(req.as_bytes()).await.unwrap();
    if !body.is_empty() {
        stream.write_all(body).await.unwrap();
    }
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).await.unwrap();
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
    let head = String::from_utf8_lossy(&raw[..split]);
    let mut lines = head.split("\r\n");
    let status: u16 = lines
        .next()
        .unwrap()
        .split_whitespace()
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    let mut hdr_map = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            hdr_map.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    (status, hdr_map, raw[split + 4..].to_vec())
}

#[test]
fn test_official_jdownloader_cnl2_vector() {
    assert_eq!(
        decrypt_cnl2(OFFICIAL_JD_CRYPTED, Some(OFFICIAL_JD_JK), None).unwrap(),
        OFFICIAL_JD_URL
    );
    let corrupted = OFFICIAL_JD_CRYPTED.replace('+', " ");
    assert_eq!(
        decrypt_cnl2(&corrupted, Some(OFFICIAL_JD_JK), None).unwrap(),
        OFFICIAL_JD_URL
    );
}

#[test]
fn test_cnl2_pkcs7_raw_k_and_obfuscated_jk() {
    let hex_key = "00112233445566778899aabbccddeeff";
    let expected = hex_bytes(hex_key);
    let body = "https://example.org/file1.rar\r\nhttps://example.org/file2.rar";
    let crypted = encrypt_cnl2_pkcs7(body, hex_key);

    assert_eq!(decrypt_cnl2(&crypted, None, Some(hex_key)).unwrap(), body);
    assert_eq!(
        extract_cnl_key(
            Some("function f(){ var a='00112233'; var b='44556677'; return a + b + '8899aabbccddeeff'; }"),
            None
        )
        .unwrap(),
        expected
    );
    let rev_hex: String = hex_key.chars().rev().collect();
    assert_eq!(
        extract_cnl_key(
            Some(&format!("function f(){{ return '{rev_hex}'.split('').reverse().join(''); }}")),
            None
        )
        .unwrap(),
        expected
    );
    let b64_hex = base64::engine::general_purpose::STANDARD.encode(hex_key.as_bytes());
    assert_eq!(
        extract_cnl_key(Some(&format!("function f(){{ return atob('{b64_hex}'); }}")), None)
            .unwrap(),
        expected
    );
    let codes = hex_key
        .bytes()
        .map(|b| b.to_string())
        .collect::<Vec<_>>()
        .join(",");
    assert_eq!(
        extract_cnl_key(
            Some(&format!("function f(){{ return String.fromCharCode({codes}); }}")),
            None
        )
        .unwrap(),
        expected
    );
}

#[test]
fn test_hostile_or_invalid_jk_rejected() {
    let huge = "x".repeat(9000);
    for bad_jk in [
        "function f(){ while(true){} return '31323334353637383930393837363534'; }",
        "function f(){ return require('child_process').execSync('calc'); }",
        "function f(){ return 'not-a-hex-key'; }",
        huge.as_str(),
    ] {
        assert!(extract_cnl_key(Some(bad_jk), None).is_err());
    }
}

#[test]
fn test_url_package_and_password_sanitizers() {
    let raw = [
        "https://cdn.example.com/archive.part1.rar",
        "file:///C:/Windows/System32/cmd.exe",
        "http://127.0.0.1:8787/rpc",
        "http://localhost:9666/flash/add",
        "http://169.254.169.254/latest/meta-data/",
        "javascript:alert(1)",
        "https://user:pass@example.com/secret.zip",
        "# comment line",
        "https://cdn.example.com/archive.part2.rar",
    ]
    .join("\n");
    let (urls, skipped) = extract_safe_urls(&raw, MAX_URLS_PER_BATCH);
    assert_eq!(
        urls,
        vec![
            "https://cdn.example.com/archive.part1.rar",
            "https://cdn.example.com/archive.part2.rar",
        ]
    );
    assert!(skipped >= 6);

    assert_eq!(
        sanitize_package_name(Some("..\\..\\Startup\\evil")).as_deref(),
        Some("Startup evil")
    );
    assert_eq!(
        sanitize_package_name(Some("\\\\evil.com\\share")).as_deref(),
        Some("evil.com share")
    );
    assert_eq!(sanitize_package_name(Some("CON")).as_deref(), Some("_CON"));
    assert_eq!(
        sanitize_package_name(Some("My Release (2026)")).as_deref(),
        Some("My Release (2026)")
    );
    assert_eq!(
        sanitize_http_url(Some("https://filecrypt.cc/Container/ABC.html")).as_deref(),
        Some("https://filecrypt.cc/Container/ABC.html")
    );
    assert_eq!(sanitize_http_url(Some("http://127.0.0.1:9666/")), None);
    assert_eq!(
        parse_passwords(&[
            r#"["pw1", "pw2"]"#.to_string(),
            "null".to_string(),
            "undefined".to_string(),
            "pw2\npw3".to_string(),
        ]),
        vec!["pw1", "pw2", "pw3"]
    );
}

#[tokio::test]
async fn test_cnl_http_server_endpoints_security_and_port_collision() {
    let received: Arc<Mutex<Vec<CnlBatch>>> = Arc::new(Mutex::new(Vec::new()));
    let rec_cb = Arc::clone(&received);
    let server = CnlServer::new(
        "127.0.0.1",
        0,
        Arc::new(move |b| rec_cb.lock().unwrap().push(b)),
    );
    let status = server.start();
    assert_eq!(status["running"], true);
    assert_eq!(status["state"], "listening");
    let port = server.bound_port();
    assert_ne!(port, 0);

    let (code, hdrs, body) = http_request(port, "GET", "/jdcheck.js?_=12345", &[], b"").await;
    assert_eq!(code, 200);
    assert!(String::from_utf8_lossy(&body).contains("jdownloader=true;"));
    assert_eq!(hdrs.get("access-control-allow-private-network").map(String::as_str), Some("true"));
    assert_eq!(hdrs.get("cross-origin-resource-policy").map(String::as_str), Some("cross-origin"));

    let (code, _, body) = http_request(port, "GET", "/crossdomain.xml", &[], b"").await;
    assert_eq!(code, 200);
    assert!(String::from_utf8_lossy(&body).contains("cross-domain-policy"));

    let (code, _, body) = http_request(port, "GET", "/flash/", &[], b"").await;
    assert_eq!(code, 200);
    assert_eq!(body, b"JDownloader\r\n");

    let (code, hdrs, _) = http_request(
        port,
        "OPTIONS",
        "/flash/addcrypted2",
        &[
            ("Origin", "https://filecrypt.cc"),
            ("Access-Control-Request-Private-Network", "true"),
        ],
        b"",
    )
    .await;
    assert_eq!(code, 204);
    assert_eq!(hdrs.get("access-control-allow-origin").map(String::as_str), Some("https://filecrypt.cc"));
    assert_eq!(hdrs.get("access-control-allow-private-network").map(String::as_str), Some("true"));

    let (code, _, _) = http_request(port, "GET", "/flash/add?urls=https://example.com/a.zip", &[], b"").await;
    assert_eq!(code, 405);

    let bad_host = format!("evil.com:{port}");
    let (code, _, _) = http_request(port, "GET", "/jdcheck.js", &[("Host", &bad_host)], b"").await;
    assert_eq!(code, 403);

    let form = url::form_urlencoded::Serializer::new(String::new())
        .append_pair("crypted", OFFICIAL_JD_CRYPTED)
        .append_pair("jk", OFFICIAL_JD_JK)
        .append_pair("passwords", "myPassword")
        .append_pair("source", "https://filecrypt.cc/Container/ABC.html")
        .append_pair("package", "Game Release")
        .append_pair("dir", "\\\\evil.com\\smb-leak")
        .finish();
    let (code, _, body) = http_request(
        port,
        "POST",
        "/flash/addcrypted2",
        &[
            ("Content-Type", "application/x-www-form-urlencoded"),
            ("Origin", "https://filecrypt.cc"),
        ],
        form.as_bytes(),
    )
    .await;
    assert_eq!(code, 200);
    assert_eq!(body, b"success\r\n");
    {
        let batches = received.lock().unwrap();
        assert_eq!(batches.len(), 1);
        assert_eq!(batches[0].urls, vec![OFFICIAL_JD_URL]);
        assert_eq!(batches[0].package.as_deref(), Some("Game Release"));
        assert_eq!(batches[0].origin.as_deref(), Some("https://filecrypt.cc"));
        assert_eq!(batches[0].passwords, vec!["myPassword"]);
        assert_eq!(batches[0].protocol, "cnl2");
    }

    // Immediate duplicate click returns 200 idempotently without re-delivering
    let (code, _, _) = http_request(
        port,
        "POST",
        "/flash/addcrypted2",
        &[
            ("Content-Type", "application/x-www-form-urlencoded"),
            ("Origin", "https://filecrypt.cc"),
        ],
        form.as_bytes(),
    )
    .await;
    assert_eq!(code, 200);
    assert_eq!(received.lock().unwrap().len(), 1);

    // Multipart CNL1 POST /flash/add
    let mp_body = concat!(
        "--BOUND\r\n",
        "Content-Disposition: form-data; name=\"urls\"\r\n\r\n",
        "https://cdn.example.org/file.zip\r\n",
        "--BOUND\r\n",
        "Content-Disposition: form-data; name=\"package\"\r\n\r\n",
        "Multipart Pack\r\n",
        "--BOUND--\r\n"
    );
    let (code, _, body) = http_request(
        port,
        "POST",
        "/flash/add",
        &[("Content-Type", "multipart/form-data; boundary=BOUND")],
        mp_body.as_bytes(),
    )
    .await;
    assert_eq!(code, 200);
    assert_eq!(body, b"success\r\n");
    {
        let batches = received.lock().unwrap();
        assert_eq!(batches.len(), 2);
        assert_eq!(batches[1].protocol, "cnl1");
        assert_eq!(batches[1].package.as_deref(), Some("Multipart Pack"));
    }

    // Missing Content-Length -> 411, oversized -> 413
    let (code, _, _) = http_request(port, "POST", "/flash/add", &[], b"").await;
    assert_eq!(code, 411);
    let (code, _, _) = http_request(
        port,
        "POST",
        "/flash/add",
        &[("Content-Length", "2000000")],
        b"",
    )
    .await;
    assert_eq!(code, 413);

    // Second server on same port fails cleanly with port_in_use
    let second = CnlServer::new("127.0.0.1", port, Arc::new(|_| {}));
    let second_status = second.start();
    assert_eq!(second_status["running"], false);
    assert_eq!(second_status["state"], "port_in_use");
    second.stop();

    let st = server.status();
    assert_eq!(st["received_batches"], 2);
    assert_eq!(st["received_links"], 2);

    server.stop();
    assert_eq!(server.status()["running"], false);
    assert_eq!(server.status()["state"], "stopped");
}

#[tokio::test]
async fn test_cnl_rate_limit() {
    let server = CnlServer::new("127.0.0.1", 0, Arc::new(|_| {}));
    server.start();
    let port = server.bound_port();

    for i in 0..15 {
        let body = format!("urls=https://example.org/item{i}.zip");
        let (code, _, _) = http_request(
            port,
            "POST",
            "/flash/add",
            &[("Content-Type", "application/x-www-form-urlencoded")],
            body.as_bytes(),
        )
        .await;
        assert_eq!(code, 200);
    }
    let (code, _, body) = http_request(
        port,
        "POST",
        "/flash/add",
        &[("Content-Type", "application/x-www-form-urlencoded")],
        b"urls=https://example.org/item16.zip",
    )
    .await;
    assert_eq!(code, 429);
    assert_eq!(body, b"rate limited\r\n");
    server.stop();
}
