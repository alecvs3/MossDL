//! Safe Click'N'Load (CNL / CNL2) decryption, `jk` key extraction, and payload sanitizers.

use aes::cipher::{block_padding::NoPadding, BlockDecryptMut, KeyIvInit};
use base64::Engine as _;
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use url::Url;

type Aes128CbcDec = cbc::Decryptor<aes::Aes128>;

pub const MAX_JK_BYTES: usize = 8 * 1024;
pub const MAX_CIPHERTEXT_BYTES: usize = 1024 * 1024;
pub const MAX_URLS_PER_BATCH: usize = 500;
pub const MAX_PASSWORDS: usize = 20;
pub const MAX_PASSWORD_LEN: usize = 256;
pub const MAX_PACKAGE_LEN: usize = 120;

const WINDOWS_RESERVED: &[&str] = &[
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CnlCryptoError(pub String);

impl CnlCryptoError {
    pub fn new(msg: impl Into<String>) -> Self {
        Self(msg.into())
    }
}

impl fmt::Display for CnlCryptoError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for CnlCryptoError {}

fn is_hex32(s: &str) -> bool {
    s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn hex_to_key(s: &str) -> Result<[u8; 16], CnlCryptoError> {
    if !is_hex32(s) {
        return Err(CnlCryptoError::new("invalid 32-char hex key"));
    }
    let mut out = [0u8; 16];
    for i in 0..16 {
        out[i] = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16)
            .map_err(|_| CnlCryptoError::new("invalid hex byte"))?;
    }
    Ok(out)
}

fn is_safe_js_ident(s: &str) -> bool {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' || c == '$' => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '$')
}

fn strip_js_comments(code: &str) -> String {
    let bytes = code.as_bytes();
    let mut out = String::with_capacity(code.len());
    let (mut i, n) = (0, bytes.len());
    let mut quote: Option<u8> = None;
    while i < n {
        let ch = bytes[i];
        if let Some(q) = quote {
            out.push(ch as char);
            if ch == b'\\' && i + 1 < n {
                out.push(bytes[i + 1] as char);
                i += 2;
                continue;
            }
            if ch == q {
                quote = None;
            }
            i += 1;
            continue;
        }
        if ch == b'\'' || ch == b'"' {
            quote = Some(ch);
            out.push(ch as char);
            i += 1;
        } else if ch == b'/' && i + 1 < n && bytes[i + 1] == b'/' {
            i += 2;
            while i < n && bytes[i] != b'\r' && bytes[i] != b'\n' {
                i += 1;
            }
        } else if ch == b'/' && i + 1 < n && bytes[i + 1] == b'*' {
            i += 2;
            while i + 1 < n && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                i += 1;
            }
            i = (i + 2).min(n);
        } else {
            let c = code[i..].chars().next().unwrap();
            out.push(c);
            i += c.len_utf8();
        }
    }
    out
}

fn decode_js_string(literal: &str) -> Result<String, CnlCryptoError> {
    let body = &literal[1..literal.len() - 1];
    let chars: Vec<char> = body.chars().collect();
    let mut out = String::with_capacity(body.len());
    let (mut i, n) = (0, chars.len());
    while i < n {
        if chars[i] != '\\' || i + 1 >= n {
            out.push(chars[i]);
            i += 1;
            continue;
        }
        match chars[i + 1] {
            'x' if i + 3 < n => {
                let hex: String = chars[i + 2..i + 4].iter().collect();
                let v = u32::from_str_radix(&hex, 16)
                    .map_err(|_| CnlCryptoError::new("invalid \\x escape in jk"))?;
                out.push(char::from_u32(v).unwrap_or('\u{FFFD}'));
                i += 4;
            }
            'u' if i + 5 < n => {
                let hex: String = chars[i + 2..i + 6].iter().collect();
                let v = u32::from_str_radix(&hex, 16)
                    .map_err(|_| CnlCryptoError::new("invalid \\u escape in jk"))?;
                out.push(char::from_u32(v).unwrap_or('\u{FFFD}'));
                i += 6;
            }
            'n' => { out.push('\n'); i += 2; }
            'r' => { out.push('\r'); i += 2; }
            't' => { out.push('\t'); i += 2; }
            '\\' => { out.push('\\'); i += 2; }
            '\'' => { out.push('\''); i += 2; }
            '"' => { out.push('"'); i += 2; }
            other => { out.push(other); i += 2; }
        }
    }
    Ok(out)
}

fn split_top_level(expr: &str, sep: char) -> Result<Vec<String>, CnlCryptoError> {
    let mut parts = Vec::new();
    let mut buf = String::new();
    let mut depth: i32 = 0;
    let mut quote: Option<char> = None;
    let mut chars = expr.chars().peekable();
    while let Some(ch) = chars.next() {
        if let Some(q) = quote {
            buf.push(ch);
            if ch == '\\' {
                if let Some(next) = chars.next() {
                    buf.push(next);
                }
                continue;
            }
            if ch == q {
                quote = None;
            }
            continue;
        }
        match ch {
            '\'' | '"' => { quote = Some(ch); buf.push(ch); }
            '(' | '[' => { depth += 1; buf.push(ch); }
            ')' | ']' => {
                depth -= 1;
                if depth < 0 {
                    return Err(CnlCryptoError::new("unbalanced parentheses in jk"));
                }
                buf.push(ch);
            }
            c if c == sep && depth == 0 => {
                parts.push(buf.trim().to_string());
                buf.clear();
            }
            _ => buf.push(ch),
        }
    }
    if depth != 0 || quote.is_some() {
        return Err(CnlCryptoError::new("unterminated expression in jk"));
    }
    let tail = buf.trim();
    if !tail.is_empty() || !parts.is_empty() {
        parts.push(tail.to_string());
    }
    Ok(parts)
}

fn balanced_outer(text: &str) -> bool {
    let mut depth: i32 = 0;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let total = text.chars().count();
    for (i, ch) in text.chars().enumerate() {
        if let Some(q) = quote {
            if escaped { escaped = false; continue; }
            if ch == '\\' { escaped = true; continue; }
            if ch == q { quote = None; }
            continue;
        }
        match ch {
            '\'' | '"' => quote = Some(ch),
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 && i + 1 < total {
                    return false;
                }
            }
            _ => {}
        }
    }
    depth == 0
}

fn split_method_call(expr: &str) -> Option<(&str, &str, &str)> {
    if !expr.ends_with(')') {
        return None;
    }
    let bytes = expr.as_bytes();
    let (mut depth, mut quote) = (0i32, None::<u8>);
    let mut open_idx = None;
    for i in (0..bytes.len()).rev() {
        let ch = bytes[i];
        if let Some(q) = quote {
            if ch == q && (i == 0 || bytes[i - 1] != b'\\') {
                quote = None;
            }
            continue;
        }
        match ch {
            b'\'' | b'"' => quote = Some(ch),
            b')' => depth += 1,
            b'(' => {
                depth -= 1;
                if depth == 0 {
                    open_idx = Some(i);
                    break;
                }
            }
            _ => {}
        }
    }
    let open = open_idx?;
    if open == 0 {
        return None;
    }
    let prefix = &expr[..open];
    let dot = prefix.rfind('.')?;
    if dot == 0 {
        return None;
    }
    let method = prefix[dot + 1..].trim();
    let base = prefix[..dot].trim();
    if !is_safe_js_ident(method) || base.is_empty() {
        return None;
    }
    Some((base, method, expr[open + 1..expr.len() - 1].trim()))
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Ok(s), true) = (
                std::str::from_utf8(&bytes[i + 1..i + 3]),
                bytes[i + 1].is_ascii_hexdigit() && bytes[i + 2].is_ascii_hexdigit(),
            ) {
                if let Ok(v) = u8::from_str_radix(s, 16) {
                    out.push(v);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn js_unescape(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut intermediate = String::with_capacity(input.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 5 < bytes.len() && (bytes[i + 1] == b'u' || bytes[i + 1] == b'U')
        {
            if let Ok(hex) = std::str::from_utf8(&bytes[i + 2..i + 6]) {
                if let Ok(v) = u32::from_str_radix(hex, 16) {
                    intermediate.push(char::from_u32(v).unwrap_or('\u{FFFD}'));
                    i += 6;
                    continue;
                }
            }
        }
        let c = input[i..].chars().next().unwrap();
        intermediate.push(c);
        i += c.len_utf8();
    }
    percent_decode(&intermediate)
}

#[derive(Clone)]
enum JkVal {
    Str(String),
    Int(i64),
    List(Vec<String>),
}

impl JkVal {
    fn to_str_val(&self) -> String {
        match self {
            JkVal::Str(s) => s.clone(),
            JkVal::Int(n) => n.to_string(),
            JkVal::List(v) => v.join(","),
        }
    }
    fn to_int(&self) -> Result<i64, CnlCryptoError> {
        match self {
            JkVal::Int(n) => Ok(*n),
            JkVal::Str(s) => s.trim().parse::<i64>().map_err(|_| CnlCryptoError::new("expected int in jk")),
            JkVal::List(_) => Err(CnlCryptoError::new("expected int in jk")),
        }
    }
}

struct SafeJkEvaluator {
    env: HashMap<String, JkVal>,
    steps: usize,
}

impl SafeJkEvaluator {
    fn new() -> Self {
        Self { env: HashMap::new(), steps: 0 }
    }

    fn tick(&mut self) -> Result<(), CnlCryptoError> {
        self.steps += 1;
        if self.steps > 256 {
            return Err(CnlCryptoError::new("jk evaluation step budget exceeded"));
        }
        Ok(())
    }

    fn check_val(&self, val: JkVal) -> Result<JkVal, CnlCryptoError> {
        if let JkVal::Str(ref s) = val {
            if s.len() > 1024 {
                return Err(CnlCryptoError::new("jk intermediate string too large"));
            }
        }
        Ok(val)
    }

    fn run(&mut self, body: &str) -> Result<String, CnlCryptoError> {
        for stmt in split_top_level(body, ';')?.into_iter().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
            self.tick()?;
            if let Some(rest) = stmt.strip_prefix("return") {
                if rest.starts_with(char::is_whitespace) || rest.starts_with('(') || rest.starts_with('\'') || rest.starts_with('"') {
                    return Ok(self.eval_expr(rest.trim())?.to_str_val());
                }
            }
            let stripped = stmt
                .strip_prefix("var ")
                .or_else(|| stmt.strip_prefix("let "))
                .or_else(|| stmt.strip_prefix("const "))
                .unwrap_or(&stmt)
                .trim();
            if let Some((lhs, rhs)) = stripped.split_once('=') {
                let ident = lhs.trim();
                if is_safe_js_ident(ident) {
                    if self.env.len() >= 32 && !self.env.contains_key(ident) {
                        return Err(CnlCryptoError::new("too many variables in jk"));
                    }
                    let v = self.eval_expr(rhs.trim())?;
                    let v = self.check_val(v)?;
                    self.env.insert(ident.to_string(), v);
                    continue;
                }
            }
            return Err(CnlCryptoError::new("unsupported statement in jk"));
        }
        Err(CnlCryptoError::new("jk function did not return a value"))
    }

    fn eval_args(&mut self, raw: &str) -> Result<Vec<JkVal>, CnlCryptoError> {
        if raw.is_empty() {
            return Ok(Vec::new());
        }
        split_top_level(raw, ',')?
            .into_iter()
            .filter(|a| !a.is_empty())
            .map(|a| self.eval_expr(&a))
            .collect()
    }

    fn eval_expr(&mut self, expr: &str) -> Result<JkVal, CnlCryptoError> {
        self.tick()?;
        let expr = expr.trim();
        if expr.is_empty() {
            return Err(CnlCryptoError::new("empty jk expression"));
        }
        if expr.starts_with('(') && expr.ends_with(')') && balanced_outer(expr) {
            let inner = &expr[1..expr.len() - 1];
            if split_top_level(inner, ',')?.len() == 1 {
                return self.eval_expr(inner);
            }
        }
        let plus_parts = split_top_level(expr, '+')?;
        if plus_parts.len() > 1 {
            let vals: Vec<JkVal> = plus_parts.iter().map(|p| self.eval_expr(p)).collect::<Result<_, _>>()?;
            if vals.iter().all(|v| matches!(v, JkVal::Int(_))) {
                let sum: i64 = vals.iter().map(|v| match v { JkVal::Int(n) => *n, _ => 0 }).sum();
                return Ok(JkVal::Int(sum));
            }
            let joined: String = vals.iter().map(JkVal::to_str_val).collect();
            return self.check_val(JkVal::Str(joined));
        }
        if let Some((base, method, raw_args)) = split_method_call(expr) {
            return self.apply_method(base, method, raw_args);
        }
        if let Some(open) = expr.find('(') {
            let fn_name = &expr[..open];
            if expr.ends_with(')') && is_safe_js_ident(fn_name) && balanced_outer(&expr[open..]) {
                let args = self.eval_args(expr[open + 1..expr.len() - 1].trim())?;
                return self.call_builtin(fn_name, &args);
            }
        }
        if expr.len() >= 2 && ((expr.starts_with('\'') && expr.ends_with('\'')) || (expr.starts_with('"') && expr.ends_with('"'))) {
            return self.check_val(JkVal::Str(decode_js_string(expr)?));
        }
        if let Some(hex) = expr.strip_prefix("0x").or_else(|| expr.strip_prefix("0X")) {
            if !hex.is_empty() && hex.bytes().all(|b| b.is_ascii_hexdigit()) {
                return i64::from_str_radix(hex, 16).map(JkVal::Int).map_err(|_| CnlCryptoError::new("int overflow in jk"));
            }
        }
        if expr.bytes().all(|b| b.is_ascii_digit()) {
            return expr.parse::<i64>().map(JkVal::Int).map_err(|_| CnlCryptoError::new("int overflow in jk"));
        }
        if is_safe_js_ident(expr) {
            if let Some(v) = self.env.get(expr) {
                return Ok(v.clone());
            }
        }
        Err(CnlCryptoError::new(format!("unsupported jk expression: {}", &expr[..expr.len().min(40)])))
    }

    fn call_builtin(&self, name: &str, args: &[JkVal]) -> Result<JkVal, CnlCryptoError> {
        match (name, args.len()) {
            ("atob", 1) => {
                let decoded = base64::engine::general_purpose::STANDARD
                    .decode(args[0].to_str_val().trim())
                    .map_err(|_| CnlCryptoError::new("invalid atob input in jk"))?;
                let s: String = decoded.into_iter().map(|b| b as char).collect();
                self.check_val(JkVal::Str(s))
            }
            ("unescape", 1) => self.check_val(JkVal::Str(js_unescape(&args[0].to_str_val()))),
            ("parseInt", 1 | 2) => {
                let radix = if args.len() == 2 { args[1].to_int()? as u32 } else { 10 };
                let n = i64::from_str_radix(args[0].to_str_val().trim(), radix)
                    .map_err(|_| CnlCryptoError::new("invalid parseInt in jk"))?;
                Ok(JkVal::Int(n))
            }
            _ => Err(CnlCryptoError::new(format!("unsupported jk builtin: {name}"))),
        }
    }

    fn apply_method(&mut self, base: &str, method: &str, raw_args: &str) -> Result<JkVal, CnlCryptoError> {
        let args = self.eval_args(raw_args)?;
        if base == "String" && method == "fromCharCode" {
            let mut s = String::with_capacity(args.len());
            for a in &args {
                let code = (a.to_int()? & 0xFFFF) as u32;
                s.push(char::from_u32(code).unwrap_or('\u{FFFD}'));
            }
            return self.check_val(JkVal::Str(s));
        }
        match self.eval_expr(base)? {
            JkVal::Str(t) => match method {
                "split" => {
                    if let Some(sep_val) = args.first() {
                        let sep = sep_val.to_str_val();
                        let items = if sep.is_empty() {
                            t.chars().map(|c| c.to_string()).collect()
                        } else {
                            t.split(&sep).map(String::from).collect()
                        };
                        Ok(JkVal::List(items))
                    } else {
                        Ok(JkVal::List(vec![t]))
                    }
                }
                "toLowerCase" => Ok(JkVal::Str(t.to_lowercase())),
                "toUpperCase" => Ok(JkVal::Str(t.to_uppercase())),
                "trim" => Ok(JkVal::Str(t.trim().to_string())),
                "slice" | "substring" if !args.is_empty() && args.len() <= 2 => {
                    let chars: Vec<char> = t.chars().collect();
                    let len = chars.len() as i64;
                    let norm = |idx: i64| (if idx < 0 { (len + idx).max(0) } else { idx.min(len) }) as usize;
                    let start = norm(args[0].to_int()?);
                    let end = if args.len() == 2 { norm(args[1].to_int()?) } else { chars.len() };
                    Ok(JkVal::Str(if start <= end { chars[start..end].iter().collect() } else { String::new() }))
                }
                "substr" if !args.is_empty() && args.len() <= 2 => {
                    let chars: Vec<char> = t.chars().collect();
                    let len = chars.len() as i64;
                    let raw_start = args[0].to_int()?;
                    let start = (if raw_start < 0 { (len + raw_start).max(0) } else { raw_start.min(len) }) as usize;
                    let end = if args.len() == 2 {
                        (start + args[1].to_int()?.max(0) as usize).min(chars.len())
                    } else {
                        chars.len()
                    };
                    Ok(JkVal::Str(chars[start..end].iter().collect()))
                }
                _ => Err(CnlCryptoError::new(format!("unsupported jk method: {method}"))),
            },
            JkVal::List(mut items) => match method {
                "reverse" => { items.reverse(); Ok(JkVal::List(items)) }
                "join" => {
                    let sep = args.first().map(JkVal::to_str_val).unwrap_or_else(|| ",".to_string());
                    self.check_val(JkVal::Str(items.join(&sep)))
                }
                _ => Err(CnlCryptoError::new(format!("unsupported jk method: {method}"))),
            },
            JkVal::Int(_) => Err(CnlCryptoError::new(format!("unsupported jk method: {method}"))),
        }
    }
}

pub fn extract_cnl_key(jk: Option<&str>, k: Option<&str>) -> Result<[u8; 16], CnlCryptoError> {
    if let Some(raw_k) = k.map(str::trim).filter(|s| !s.is_empty()) {
        return hex_to_key(raw_k).map_err(|_| CnlCryptoError::new("invalid CNL2 raw hex key"));
    }
    let jk = jk.filter(|s| !s.is_empty()).ok_or_else(|| CnlCryptoError::new("missing jk key parameter"))?;
    if jk.len() > MAX_JK_BYTES {
        return Err(CnlCryptoError::new("jk parameter exceeds size limit"));
    }
    let cleaned = strip_js_comments(jk);
    let cleaned = cleaned.trim();
    if is_hex32(cleaned) {
        return hex_to_key(cleaned);
    }
    let body = if let Some(fn_pos) = cleaned.find("function") {
        let after_fn = &cleaned[fn_pos + 8..];
        if let (Some(open), Some(close)) = (after_fn.find('{'), after_fn.rfind('}')) {
            if open < close { &after_fn[open + 1..close] } else { cleaned }
        } else {
            cleaned
        }
    } else {
        cleaned
    };
    let result = SafeJkEvaluator::new().run(body)?;
    hex_to_key(result.trim()).map_err(|_| CnlCryptoError::new("jk did not evaluate to a 32-character hex key"))
}

fn unpad_cnl_bytes(raw: &[u8]) -> &[u8] {
    let mut s = raw;
    while s.last() == Some(&0) {
        s = &s[..s.len() - 1];
    }
    if let Some(&last) = s.last() {
        let pad = last as usize;
        if (1..=16).contains(&pad) && s.len() >= pad && s[s.len() - pad..].iter().all(|&b| b == last) {
            s = &s[..s.len() - pad];
        }
    }
    while s.last() == Some(&0) {
        s = &s[..s.len() - 1];
    }
    s
}

fn decode_b64_ciphertext(crypted: &str) -> Result<Vec<u8>, CnlCryptoError> {
    let mut text = crypted.trim().to_string();
    if text.is_empty() {
        return Err(CnlCryptoError::new("empty crypted payload"));
    }
    if text.contains('%') {
        text = percent_decode(&text);
    }
    let mut normalized = String::with_capacity(text.len() + 4);
    let mut in_ws = false;
    for ch in text.chars() {
        if ch.is_whitespace() {
            if !in_ws {
                normalized.push('+');
                in_ws = true;
            }
        } else {
            in_ws = false;
            normalized.push(ch);
        }
    }
    while normalized.len() % 4 != 0 {
        normalized.push('=');
    }
    let data = base64::engine::general_purpose::STANDARD
        .decode(&normalized)
        .or_else(|_| base64::engine::general_purpose::URL_SAFE.decode(&normalized))
        .map_err(|_| CnlCryptoError::new("invalid base64 crypted payload"))?;
    if data.is_empty() || data.len() > MAX_CIPHERTEXT_BYTES || data.len() % 16 != 0 {
        return Err(CnlCryptoError::new("invalid AES-128-CBC ciphertext length"));
    }
    Ok(data)
}

fn aes_cbc_decrypt(key: &[u8; 16], iv: &[u8; 16], ciphertext: &[u8]) -> Result<Vec<u8>, CnlCryptoError> {
    let mut buf = ciphertext.to_vec();
    Aes128CbcDec::new(key.into(), iv.into())
        .decrypt_padded_mut::<NoPadding>(&mut buf)
        .map_err(|_| CnlCryptoError::new("AES-128-CBC decryption failed"))?;
    Ok(buf)
}

pub fn decrypt_cnl2(crypted: &str, jk: Option<&str>, k: Option<&str>) -> Result<String, CnlCryptoError> {
    let key = extract_cnl_key(jk, k)?;
    let ciphertext = decode_b64_ciphertext(crypted)?;
    let decrypted = aes_cbc_decrypt(&key, &key, &ciphertext)?;
    let plain = unpad_cnl_bytes(&decrypted);
    if let Ok(s) = std::str::from_utf8(plain) {
        return Ok(s.to_string());
    }
    if ciphertext.len() >= 32 {
        let mut iv = [0u8; 16];
        iv.copy_from_slice(&ciphertext[..16]);
        if let Ok(alt_buf) = aes_cbc_decrypt(&key, &iv, &ciphertext[16..]) {
            if let Ok(s) = std::str::from_utf8(unpad_cnl_bytes(&alt_buf)) {
                return Ok(s.to_string());
            }
        }
    }
    Ok(plain.iter().map(|&b| b as char).collect())
}

fn is_blocked_ipv4(ip: Ipv4Addr) -> bool {
    ip.is_loopback() || ip.is_link_local() || ip.is_unspecified()
}

fn is_blocked_ipv6(ip: Ipv6Addr) -> bool {
    if let Some(v4) = ip.to_ipv4_mapped() {
        return is_blocked_ipv4(v4);
    }
    let seg0 = ip.segments()[0];
    ip.is_loopback() || ip.is_unspecified() || (seg0 & 0xffc0) == 0xfe80
}

fn is_blocked_host(hostname: &str) -> bool {
    let host = hostname.trim().trim_matches(|c| c == '[' || c == ']').to_ascii_lowercase();
    let host = host.trim_end_matches('.');
    if host.is_empty() || host == "localhost" || host.ends_with(".localhost") {
        return true;
    }
    match host.parse::<IpAddr>() {
        Ok(IpAddr::V4(v4)) => is_blocked_ipv4(v4),
        Ok(IpAddr::V6(v6)) => is_blocked_ipv6(v6),
        Err(_) => false,
    }
}

pub fn extract_safe_urls(text: &str, max_urls: usize) -> (Vec<String>, usize) {
    let mut urls = Vec::new();
    let mut seen = HashSet::new();
    let mut skipped = 0usize;
    let strip_ctrl = |c: char| matches!(c, '\x00'..='\x08' | '\x0b' | '\x0c' | '\x0e'..='\x10');
    for raw_line in text.replace("\r\n", "\n").replace('\r', "\n").split('\n') {
        for token in raw_line.split_whitespace() {
            let candidate = token.trim().trim_matches(strip_ctrl);
            if candidate.is_empty() {
                continue;
            }
            let Ok(parsed) = Url::parse(candidate) else {
                skipped += 1;
                continue;
            };
            let scheme = parsed.scheme();
            let Some(host) = parsed.host_str() else {
                skipped += 1;
                continue;
            };
            if (scheme != "http" && scheme != "https")
                || !parsed.username().is_empty()
                || parsed.password().is_some()
                || is_blocked_host(host)
            {
                skipped += 1;
                continue;
            }
            if seen.insert(candidate.to_string()) {
                if urls.len() >= max_urls {
                    skipped += 1;
                    continue;
                }
                urls.push(candidate.to_string());
            }
        }
    }
    (urls, skipped)
}

pub fn sanitize_package_name(raw: Option<&str>) -> Option<String> {
    let text = raw?.trim();
    if text.is_empty() {
        return None;
    }
    let replaced: String = text
        .chars()
        .map(|c| {
            if matches!(c, '\x00'..='\x1f' | '\x7f' | '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
                ' '
            } else {
                c
            }
        })
        .collect();
    let mut collapsed_dots = String::with_capacity(replaced.len());
    let mut prev_dot = false;
    for c in replaced.chars() {
        if c == '.' {
            if !prev_dot {
                collapsed_dots.push('.');
            }
            prev_dot = true;
        } else {
            prev_dot = false;
            collapsed_dots.push(c);
        }
    }
    let mut cleaned = collapsed_dots.split_whitespace().collect::<Vec<_>>().join(" ");
    cleaned = cleaned.trim_matches(|c| c == ' ' || c == '.').to_string();
    if cleaned.is_empty() {
        return None;
    }
    let stem = cleaned.split('.').next().unwrap_or("").to_ascii_uppercase();
    if WINDOWS_RESERVED.contains(&stem.as_str()) {
        cleaned.insert(0, '_');
    }
    let truncated: String = cleaned.chars().take(MAX_PACKAGE_LEN).collect();
    let final_str = truncated.trim_matches(|c| c == ' ' || c == '.');
    if final_str.is_empty() { None } else { Some(final_str.to_string()) }
}

pub fn sanitize_http_url(raw: Option<&str>) -> Option<String> {
    let text = raw?.trim();
    if text.is_empty() {
        return None;
    }
    let parsed = Url::parse(text).ok()?;
    let scheme = parsed.scheme();
    let host = parsed.host_str()?;
    if (scheme != "http" && scheme != "https")
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || is_blocked_host(host)
    {
        return None;
    }
    Some(text.chars().take(2048).collect())
}

pub fn parse_passwords(raw_values: &[String]) -> Vec<String> {
    let mut result = Vec::new();
    let mut seen = HashSet::new();
    for raw in raw_values {
        let text = raw.trim();
        if text.is_empty() || text.eq_ignore_ascii_case("null") || text.eq_ignore_ascii_case("undefined") {
            continue;
        }
        let candidates: Vec<String> = if text.starts_with('[') && text.ends_with(']') {
            match serde_json::from_str::<Vec<serde_json::Value>>(text) {
                Ok(arr) => arr
                    .into_iter()
                    .map(|v| match v {
                        serde_json::Value::String(s) => s,
                        other => other.to_string(),
                    })
                    .collect(),
                Err(_) => text.lines().map(String::from).collect(),
            }
        } else {
            text.lines().map(String::from).collect()
        };
        for pw in candidates {
            let pw = pw.trim();
            if pw.is_empty()
                || pw.eq_ignore_ascii_case("null")
                || pw.eq_ignore_ascii_case("undefined")
                || pw.len() > MAX_PASSWORD_LEN
            {
                continue;
            }
            if seen.insert(pw.to_string()) {
                result.push(pw.to_string());
                if result.len() >= MAX_PASSWORDS {
                    return result;
                }
            }
        }
    }
    result
}
