//! Pure-Rust native-messaging host registration for Chrome, Edge, Brave,
//! Chromium, Vivaldi, Opera, and Firefox (plus forks).
//!
//! Writes browser-specific manifests (`allowed_origins` for Chromium browsers,
//! `allowed_extensions` for Firefox) into `<registration_root>` and registers
//! them with the OS so browser extensions connect to `mossdl-native-host`
//! without requiring Python or manual setup.

#![allow(dead_code)]

use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

pub const HOST_NAME: &str = "ai.transfer.manager.browser";
pub const PROTOCOL_VERSION: &str = "browser-capture/1";
pub const CHROME_STORE_EXT_ID: &str = "dknlgnaknfaoflbmobdknjfjdagieccm";
pub const FIREFOX_EXT_ID: &str = "capture@mossdl.com";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum BrowserKind {
    Chromium,
    Firefox,
}

pub fn is_valid_chromium_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|b| matches!(b, b'a'..=b'p'))
}

pub fn collect_allowed_origins(extra_extension_ids: &[String]) -> Vec<String> {
    let mut ids: Vec<String> = vec![CHROME_STORE_EXT_ID.to_string()];

    let mut push_if_valid = |raw: &str| {
        let trimmed = raw.trim().to_ascii_lowercase();
        if is_valid_chromium_id(&trimmed) && !ids.iter().any(|existing| existing == &trimmed) {
            ids.push(trimmed);
        }
    };

    for id in extra_extension_ids {
        push_if_valid(id);
    }
    if let Ok(env_ids) = env::var("MOSSDL_EXTRA_EXTENSION_IDS") {
        for part in env_ids.split(',') {
            push_if_valid(part);
        }
    }

    ids.into_iter()
        .map(|id| format!("chrome-extension://{id}/"))
        .collect()
}

pub fn chromium_manifest(host_path: &Path, extra_extension_ids: &[String]) -> Value {
    json!({
        "name": HOST_NAME,
        "description": "MossDL browser capture native host",
        "path": host_path.to_string_lossy(),
        "type": "stdio",
        "allowed_origins": collect_allowed_origins(extra_extension_ids),
    })
}

pub fn firefox_manifest(host_path: &Path) -> Value {
    json!({
        "name": HOST_NAME,
        "description": "MossDL browser capture native host",
        "path": host_path.to_string_lossy(),
        "type": "stdio",
        "allowed_extensions": [FIREFOX_EXT_ID],
    })
}

fn write_json_pretty(path: &Path, value: &Value) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("create {}: {e}", parent.display()))?;
    }
    let mut body = serde_json::to_string_pretty(value)
        .map_err(|e| format!("serialize {}: {e}", path.display()))?;
    body.push('\n');
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, body.as_bytes()).map_err(|e| format!("write {}: {e}", tmp.display()))?;
    fs::rename(&tmp, path).map_err(|e| format!("replace {}: {e}", path.display()))?;
    Ok(())
}

fn normalize_host_path(host_path: &Path) -> Result<PathBuf, String> {
    let candidate = if host_path.is_absolute() {
        host_path.to_path_buf()
    } else {
        env::current_dir()
            .map_err(|e| format!("resolve cwd: {e}"))?
            .join(host_path)
    };
    let canonical = fs::canonicalize(&candidate).unwrap_or(candidate);
    if !canonical.is_file() {
        return Err(format!(
            "native host executable does not exist: {}",
            canonical.display()
        ));
    }
    #[cfg(windows)]
    {
        // Strip Windows \\?\ verbatim prefix so Chrome/Firefox native host launchers
        // never choke on extended-length paths in manifest JSON.
        let text = canonical.to_string_lossy();
        if let Some(stripped) = text.strip_prefix(r"\\?\") {
            return Ok(PathBuf::from(stripped));
        }
    }
    Ok(canonical)
}

#[cfg(windows)]
mod platform {
    use super::*;
    use std::ptr;
    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS};
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegCreateKeyExW, RegDeleteKeyW, RegOpenKeyExW, RegQueryValueExW,
        RegSetValueExW, HKEY, HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE,
        REG_OPTION_NON_VOLATILE, REG_SZ,
    };

    const TARGETS: &[(&str, BrowserKind, &str, bool)] = &[
        (
            "chrome",
            BrowserKind::Chromium,
            r"Software\Google\Chrome\NativeMessagingHosts",
            true,
        ),
        (
            "edge",
            BrowserKind::Chromium,
            r"Software\Microsoft\Edge\NativeMessagingHosts",
            true,
        ),
        (
            "brave",
            BrowserKind::Chromium,
            r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
            true,
        ),
        (
            "chromium",
            BrowserKind::Chromium,
            r"Software\Chromium\NativeMessagingHosts",
            true,
        ),
        (
            "vivaldi",
            BrowserKind::Chromium,
            r"Software\Vivaldi\NativeMessagingHosts",
            true,
        ),
        (
            "opera",
            BrowserKind::Chromium,
            r"Software\Opera Software\NativeMessagingHosts",
            true,
        ),
        (
            "firefox",
            BrowserKind::Firefox,
            r"Software\Mozilla\NativeMessagingHosts",
            true,
        ),
        (
            "librewolf",
            BrowserKind::Firefox,
            r"Software\LibreWolf\NativeMessagingHosts",
            false,
        ),
    ];

    fn to_wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn key_exists(subkey: &str) -> bool {
        let wide = to_wide(subkey);
        let mut hkey: HKEY = ptr::null_mut();
        let rc = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, wide.as_ptr(), 0, KEY_READ, &mut hkey) };
        if rc == ERROR_SUCCESS {
            unsafe { RegCloseKey(hkey) };
            true
        } else {
            false
        }
    }

    fn set_default_reg_sz(subkey: &str, value: &str) -> Result<(), String> {
        let wide_key = to_wide(subkey);
        let wide_val = to_wide(value);
        let mut hkey: HKEY = ptr::null_mut();
        let mut disp = 0u32;
        let rc = unsafe {
            RegCreateKeyExW(
                HKEY_CURRENT_USER,
                wide_key.as_ptr(),
                0,
                ptr::null(),
                REG_OPTION_NON_VOLATILE,
                KEY_SET_VALUE,
                ptr::null(),
                &mut hkey,
                &mut disp,
            )
        };
        if rc != ERROR_SUCCESS {
            return Err(format!("RegCreateKeyExW({subkey}) failed with code {rc}"));
        }
        let empty = [0u16; 1];
        let byte_len = (wide_val.len() * std::mem::size_of::<u16>()) as u32;
        let rc2 = unsafe {
            RegSetValueExW(
                hkey,
                empty.as_ptr(),
                0,
                REG_SZ,
                wide_val.as_ptr() as *const u8,
                byte_len,
            )
        };
        unsafe { RegCloseKey(hkey) };
        if rc2 != ERROR_SUCCESS {
            return Err(format!("RegSetValueExW({subkey}) failed with code {rc2}"));
        }
        Ok(())
    }

    fn read_default_reg_sz(subkey: &str) -> Option<String> {
        let wide_key = to_wide(subkey);
        let mut hkey: HKEY = ptr::null_mut();
        let rc = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, wide_key.as_ptr(), 0, KEY_READ, &mut hkey) };
        if rc != ERROR_SUCCESS {
            return None;
        }
        let empty = [0u16; 1];
        let mut val_type = 0u32;
        let mut byte_len = 0u32;
        let rc_len = unsafe {
            RegQueryValueExW(
                hkey,
                empty.as_ptr(),
                ptr::null(),
                &mut val_type,
                ptr::null_mut(),
                &mut byte_len,
            )
        };
        if rc_len != ERROR_SUCCESS || val_type != REG_SZ || byte_len < 2 {
            unsafe { RegCloseKey(hkey) };
            return None;
        }
        let mut buf = vec![0u16; (byte_len as usize).div_ceil(2)];
        let rc_val = unsafe {
            RegQueryValueExW(
                hkey,
                empty.as_ptr(),
                ptr::null(),
                &mut val_type,
                buf.as_mut_ptr() as *mut u8,
                &mut byte_len,
            )
        };
        unsafe { RegCloseKey(hkey) };
        if rc_val != ERROR_SUCCESS {
            return None;
        }
        let len_units = (byte_len as usize) / 2;
        let trimmed = buf[..len_units.min(buf.len())]
            .iter()
            .copied()
            .take_while(|&c| c != 0)
            .collect::<Vec<u16>>();
        Some(String::from_utf16_lossy(&trimmed))
    }

    fn delete_reg_key(subkey: &str) -> Result<(), String> {
        let wide_key = to_wide(subkey);
        let rc = unsafe { RegDeleteKeyW(HKEY_CURRENT_USER, wide_key.as_ptr()) };
        if rc == ERROR_SUCCESS || rc == ERROR_FILE_NOT_FOUND {
            Ok(())
        } else {
            Err(format!("RegDeleteKeyW({subkey}) failed with code {rc}"))
        }
    }

    pub fn register(chromium_manifest_path: &Path, firefox_manifest_path: &Path) -> BTreeMap<String, bool> {
        let mut results = BTreeMap::new();
        for &(name, kind, parent, always) in TARGETS {
            if !always {
                let vendor = parent.trim_end_matches(r"\NativeMessagingHosts");
                if !key_exists(vendor) {
                    continue;
                }
            }
            let manifest_path = match kind {
                BrowserKind::Chromium => chromium_manifest_path,
                BrowserKind::Firefox => firefox_manifest_path,
            };
            let full_key = format!(r"{parent}\{HOST_NAME}");
            let ok = set_default_reg_sz(&full_key, &manifest_path.to_string_lossy()).is_ok();
            results.insert(name.to_string(), ok);
        }
        results
    }

    pub fn unregister() -> Vec<String> {
        let mut removed = Vec::new();
        for &(_name, _kind, parent, _always) in TARGETS {
            let full_key = format!(r"{parent}\{HOST_NAME}");
            if read_default_reg_sz(&full_key).is_some() && delete_reg_key(&full_key).is_ok() {
                removed.push(format!(r"HKCU\{full_key}"));
            }
        }
        removed
    }

    pub fn inspect_targets() -> Vec<(&'static str, BrowserKind, Option<PathBuf>)> {
        TARGETS
            .iter()
            .filter_map(|&(name, kind, parent, always)| {
                if !always {
                    let vendor = parent.trim_end_matches(r"\NativeMessagingHosts");
                    if !key_exists(vendor) {
                        return None;
                    }
                }
                let full_key = format!(r"{parent}\{HOST_NAME}");
                let path = read_default_reg_sz(&full_key).map(PathBuf::from);
                Some((name, kind, path))
            })
            .collect()
    }
}

#[cfg(not(windows))]
mod platform {
    use super::*;

    struct PosixTarget {
        name: &'static str,
        kind: BrowserKind,
        dir: PathBuf,
        always: bool,
    }

    fn posix_targets() -> Vec<PosixTarget> {
        let home = env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        #[cfg(target_os = "macos")]
        {
            let app_support = home.join("Library").join("Application Support");
            vec![
                PosixTarget { name: "chrome", kind: BrowserKind::Chromium, dir: app_support.join("Google").join("Chrome").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "edge", kind: BrowserKind::Chromium, dir: app_support.join("Microsoft Edge").join("NativeMessagingHosts"), always: Path::new("/Applications/Microsoft Edge.app").exists() },
                PosixTarget { name: "brave", kind: BrowserKind::Chromium, dir: app_support.join("BraveSoftware").join("Brave-Browser").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "chromium", kind: BrowserKind::Chromium, dir: app_support.join("Chromium").join("NativeMessagingHosts"), always: false },
                PosixTarget { name: "vivaldi", kind: BrowserKind::Chromium, dir: app_support.join("Vivaldi").join("NativeMessagingHosts"), always: false },
                PosixTarget { name: "opera", kind: BrowserKind::Chromium, dir: app_support.join("com.operasoftware.Opera").join("NativeMessagingHosts"), always: false },
                PosixTarget { name: "firefox", kind: BrowserKind::Firefox, dir: app_support.join("Mozilla").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "librewolf", kind: BrowserKind::Firefox, dir: app_support.join("LibreWolf").join("NativeMessagingHosts"), always: false },
            ]
        }
        #[cfg(not(target_os = "macos"))]
        {
            let xdg = env::var_os("XDG_CONFIG_HOME")
                .filter(|v| !v.is_empty())
                .map(PathBuf::from)
                .unwrap_or_else(|| home.join(".config"));
            vec![
                PosixTarget { name: "chrome", kind: BrowserKind::Chromium, dir: xdg.join("google-chrome").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "chromium", kind: BrowserKind::Chromium, dir: xdg.join("chromium").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "edge", kind: BrowserKind::Chromium, dir: xdg.join("microsoft-edge").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "brave", kind: BrowserKind::Chromium, dir: xdg.join("BraveSoftware").join("Brave-Browser").join("NativeMessagingHosts"), always: true },
                PosixTarget { name: "vivaldi", kind: BrowserKind::Chromium, dir: xdg.join("vivaldi").join("NativeMessagingHosts"), always: false },
                PosixTarget { name: "opera", kind: BrowserKind::Chromium, dir: xdg.join("opera").join("NativeMessagingHosts"), always: false },
                PosixTarget { name: "firefox", kind: BrowserKind::Firefox, dir: home.join(".mozilla").join("native-messaging-hosts"), always: true },
                // Firefox 147+ on Linux checks $XDG_CONFIG_HOME/mozilla before ~/.mozilla.
                PosixTarget { name: "firefox", kind: BrowserKind::Firefox, dir: xdg.join("mozilla").join("native-messaging-hosts"), always: false },
                PosixTarget { name: "librewolf", kind: BrowserKind::Firefox, dir: home.join(".librewolf").join("native-messaging-hosts"), always: false },
            ]
        }
    }

    pub fn register(chromium_manifest_path: &Path, firefox_manifest_path: &Path) -> BTreeMap<String, bool> {
        let mut results = BTreeMap::new();
        for target in posix_targets() {
            if !target.always && !target.dir.parent().is_some_and(|p| p.exists()) {
                continue;
            }
            let src = match target.kind {
                BrowserKind::Chromium => chromium_manifest_path,
                BrowserKind::Firefox => firefox_manifest_path,
            };
            let dest = target.dir.join(format!("{HOST_NAME}.json"));
            let ok = fs::create_dir_all(&target.dir)
                .and_then(|()| fs::copy(src, &dest).map(|_| ()))
                .is_ok();
            results
                .entry(target.name.to_string())
                .and_modify(|prev| *prev = *prev && ok)
                .or_insert(ok);
        }
        results
    }

    pub fn unregister() -> Vec<String> {
        let mut removed = Vec::new();
        for target in posix_targets() {
            let dest = target.dir.join(format!("{HOST_NAME}.json"));
            if dest.is_file() && fs::remove_file(&dest).is_ok() {
                removed.push(dest.to_string_lossy().into_owned());
            }
        }
        removed
    }

    pub fn inspect_targets() -> Vec<(&'static str, BrowserKind, Option<PathBuf>)> {
        posix_targets()
            .into_iter()
            .filter(|t| t.always || t.dir.parent().is_some_and(|p| p.exists()))
            .map(|t| {
                let dest = t.dir.join(format!("{HOST_NAME}.json"));
                let path = if dest.is_file() { Some(dest) } else { None };
                (t.name, t.kind, path)
            })
            .collect()
    }
}

/// Keep IDs explicitly registered for local unpacked builds across desktop
/// launches. Manual registration still replaces the list, including with [].
pub fn refresh_registration(
    root: &Path,
    host: &Path,
    register_system: bool,
) -> Result<Value, String> {
    let ids = match fs::read(root.join("registration.json")) {
        Ok(bytes) => match serde_json::from_slice::<Value>(&bytes) {
            Ok(state) => state["extra_extension_ids"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .filter(|id| is_valid_chromium_id(id))
                .map(String::from)
                .collect(),
            Err(error) => {
                eprintln!("[BrowserBridge] Rebuilding malformed registration: {error}");
                Vec::new()
            }
        },
        Err(error) if error.kind() == io::ErrorKind::NotFound => Vec::new(),
        Err(error) => return Err(format!("read browser registration: {error}")),
    };
    install(root, host, &ids, register_system)
}

pub fn install(
    registration_root: &Path,
    host_path: &Path,
    extra_extension_ids: &[String],
    register_system: bool,
) -> Result<Value, String> {
    let host = normalize_host_path(host_path)?;
    let root = if registration_root.is_absolute() {
        registration_root.to_path_buf()
    } else {
        env::current_dir()
            .map_err(|e| format!("resolve cwd: {e}"))?
            .join(registration_root)
    };
    fs::create_dir_all(&root).map_err(|e| format!("create {}: {e}", root.display()))?;

    let chrome_manifest = chromium_manifest(&host, extra_extension_ids);
    let firefox_json = firefox_manifest(&host);

    let chromium_path = root.join("chromium").join(format!("{HOST_NAME}.json"));
    let chrome_compat_path = root.join("chrome").join(format!("{HOST_NAME}.json"));
    let edge_compat_path = root.join("edge").join(format!("{HOST_NAME}.json"));
    let firefox_path = root.join("firefox").join(format!("{HOST_NAME}.json"));

    write_json_pretty(&chromium_path, &chrome_manifest)?;
    write_json_pretty(&chrome_compat_path, &chrome_manifest)?;
    write_json_pretty(&edge_compat_path, &chrome_manifest)?;
    write_json_pretty(&firefox_path, &firefox_json)?;

    let system_registered = if register_system {
        Value::Object(
            platform::register(&chromium_path, &firefox_path)
                .into_iter()
                .map(|(k, v)| (k, Value::Bool(v)))
                .collect(),
        )
    } else {
        Value::Bool(false)
    };

    let state = json!({
        "schema": 1,
        "installed": true,
        "idempotent": true,
        "native_host_name": HOST_NAME,
        "protocol_version": PROTOCOL_VERSION,
        "host_path": host.to_string_lossy(),
        "registration_root": root.to_string_lossy(),
        "files": {
            "chromium": chromium_path.to_string_lossy(),
            "chrome": chrome_compat_path.to_string_lossy(),
            "edge": edge_compat_path.to_string_lossy(),
            "firefox": firefox_path.to_string_lossy(),
        },
        "extra_extension_ids": extra_extension_ids.iter()
            .map(|id| id.trim().to_ascii_lowercase())
            .filter(|id| is_valid_chromium_id(id)).collect::<Vec<_>>(),
        "allowed_origins": chrome_manifest["allowed_origins"],
        "allowed_extensions": firefox_json["allowed_extensions"],
        "system_registered": system_registered,
    });
    write_json_pretty(&root.join("registration.json"), &state)?;
    Ok(state)
}

fn validate_registered_manifest(
    browser: &str,
    kind: BrowserKind,
    manifest_path: &Path,
    expected_host: Option<&Path>,
    issues: &mut Vec<String>,
) -> bool {
    let Ok(raw) = fs::read_to_string(manifest_path) else {
        issues.push(format!("{browser}: missing manifest file {}", manifest_path.display()));
        return false;
    };
    let Ok(parsed) = serde_json::from_str::<Value>(&raw) else {
        issues.push(format!("{browser}: invalid manifest JSON {}", manifest_path.display()));
        return false;
    };
    let Some(obj) = parsed.as_object() else {
        issues.push(format!("{browser}: manifest must be a JSON object {}", manifest_path.display()));
        return false;
    };
    let allowed_keys: &[&str] = match kind {
        BrowserKind::Chromium => &["name", "description", "path", "type", "allowed_origins"],
        BrowserKind::Firefox => &["name", "description", "path", "type", "allowed_extensions"],
    };
    for key in obj.keys() {
        if !allowed_keys.contains(&key.as_str()) {
            issues.push(format!(
                "{browser}: manifest contains unexpected key {key} ({})",
                manifest_path.display()
            ));
            return false;
        }
    }
    let Some(path_str) = parsed.get("path").and_then(Value::as_str) else {
        issues.push(format!("{browser}: manifest missing path"));
        return false;
    };
    let declared_host = Path::new(path_str);
    if !declared_host.is_file() {
        issues.push(format!("{browser}: host binary missing ({path_str})"));
        return false;
    }
    if let Some(expected) = expected_host {
        let same_host = fs::canonicalize(declared_host).ok() == fs::canonicalize(expected).ok();
        if !same_host {
            issues.push(format!(
                "{browser}: points to outdated host {path_str} instead of {}",
                expected.display()
            ));
            return false;
        }
    }
    match kind {
        BrowserKind::Chromium => {
            let expected_origin = format!("chrome-extension://{CHROME_STORE_EXT_ID}/");
            let origins = parsed
                .get("allowed_origins")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<&str>>()
                })
                .unwrap_or_default();
            if !origins.iter().any(|o| *o == expected_origin) {
                issues.push(format!(
                    "{browser}: allowed_origins missing store extension {CHROME_STORE_EXT_ID}"
                ));
                return false;
            }
        }
        BrowserKind::Firefox => {
            let exts = parsed
                .get("allowed_extensions")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<&str>>()
                })
                .unwrap_or_default();
            if !exts.iter().any(|e| *e == FIREFOX_EXT_ID) {
                issues.push(format!(
                    "{browser}: allowed_extensions missing {FIREFOX_EXT_ID}"
                ));
                return false;
            }
        }
    }
    true
}

fn check_bridge_active(data_dir: Option<&Path>) -> bool {
    let Some(dir) = data_dir else {
        return false;
    };
    let info_path = dir.join("browser_bridge.json");
    let Ok(raw) = fs::read_to_string(info_path) else {
        return false;
    };
    let Ok(parsed) = serde_json::from_str::<Value>(&raw) else {
        return false;
    };
    let Some(port) = parsed.get("port").and_then(Value::as_u64).and_then(|p| u16::try_from(p).ok()) else {
        return false;
    };
    if port == 0 {
        return false;
    }
    let addr: SocketAddr = ([127, 0, 0, 1], port).into();
    TcpStream::connect_timeout(&addr, Duration::from_millis(75)).is_ok()
}

pub fn status(
    registration_root: &Path,
    expected_host: Option<&Path>,
    data_dir: Option<&Path>,
) -> Value {
    let normalized_expected = expected_host.and_then(|p| normalize_host_path(p).ok());
    let mut browsers = Map::new();
    let mut issues: Vec<String> = Vec::new();
    let mut active_host_path: Option<String> = None;
    let mut allowed_origins: Vec<String> = Vec::new();
    let mut allowed_extensions: Vec<String> = Vec::new();

    for (name, kind, maybe_path) in platform::inspect_targets() {
        let ok = match maybe_path {
            Some(ref manifest_path) => {
                let need_origins = kind == BrowserKind::Chromium && allowed_origins.is_empty();
                let need_exts = kind == BrowserKind::Firefox && allowed_extensions.is_empty();
                if active_host_path.is_none() || need_origins || need_exts {
                    if let Ok(raw) = fs::read_to_string(manifest_path) {
                        if let Ok(parsed) = serde_json::from_str::<Value>(&raw) {
                            if active_host_path.is_none() {
                                if let Some(p) = parsed.get("path").and_then(Value::as_str) {
                                    active_host_path = Some(p.to_string());
                                }
                            }
                            if need_origins {
                                if let Some(arr) = parsed.get("allowed_origins").and_then(Value::as_array) {
                                    allowed_origins = arr.iter().filter_map(Value::as_str).map(String::from).collect();
                                }
                            }
                            if need_exts {
                                if let Some(arr) = parsed.get("allowed_extensions").and_then(Value::as_array) {
                                    allowed_extensions = arr.iter().filter_map(Value::as_str).map(String::from).collect();
                                }
                            }
                        }
                    }
                }
                validate_registered_manifest(
                    name,
                    kind,
                    manifest_path,
                    normalized_expected.as_deref(),
                    &mut issues,
                )
            }
            None => {
                issues.push(format!("{name}: native host not registered"));
                false
            }
        };
        match browsers.get_mut(name) {
            Some(Value::Bool(prev)) => *prev = *prev && ok,
            _ => {
                browsers.insert(name.to_string(), Value::Bool(ok));
            }
        }
    }

    // Check registration_root fallback for environments with register_system = false
    let state_path = registration_root.join("registration.json");
    let local_files_ok = fs::read_to_string(&state_path)
        .ok()
        .and_then(|raw| serde_json::from_str::<Value>(&raw).ok())
        .and_then(|state| {
            let files = state.get("files")?.as_object()?;
            Some(files.values().all(|v| v.as_str().is_some_and(|p| Path::new(p).is_file())))
        })
        .unwrap_or(false);

    let all_browsers_ok = !browsers.is_empty() && browsers.values().all(|v| v.as_bool() == Some(true));
    let host_path_str = normalized_expected
        .as_ref()
        .map(|p| p.to_string_lossy().into_owned())
        .or(active_host_path);
    let host_exists = host_path_str
        .as_deref()
        .is_some_and(|p| Path::new(p).is_file());

    json!({
        "installed": all_browsers_ok,
        "local_files_installed": local_files_ok,
        "host_path": host_path_str,
        "host_exists": host_exists,
        "bridge_active": check_bridge_active(data_dir),
        "registration_root": registration_root.to_string_lossy(),
        "native_host_name": HOST_NAME,
        "protocol_version": PROTOCOL_VERSION,
        "browsers": browsers,
        "allowed_origins": allowed_origins,
        "allowed_extensions": allowed_extensions,
        "issues": issues,
    })
}

pub fn uninstall(registration_root: &Path, unregister_system: bool) -> Result<Value, String> {
    let mut removed: Vec<String> = Vec::new();
    let state_path = registration_root.join("registration.json");
    if let Ok(raw) = fs::read_to_string(&state_path) {
        if let Ok(state) = serde_json::from_str::<Value>(&raw) {
            if let Some(files) = state.get("files").and_then(Value::as_object) {
                for raw_path in files.values().filter_map(Value::as_str) {
                    let path = Path::new(raw_path);
                    if path.is_file() && path.starts_with(registration_root) && fs::remove_file(path).is_ok() {
                        removed.push(raw_path.to_string());
                    }
                }
            }
        }
        if fs::remove_file(&state_path).is_ok() {
            removed.push(state_path.to_string_lossy().into_owned());
        }
    }
    for sub in ["chromium", "chrome", "edge", "firefox"] {
        let dir = registration_root.join(sub);
        if dir.is_dir() && fs::read_dir(&dir).is_ok_and(|mut it| it.next().is_none()) {
            let _ = fs::remove_dir(&dir);
        }
    }
    if unregister_system {
        removed.extend(platform::unregister());
    }
    Ok(json!({
        "installed": false,
        "removed": removed,
        "registration_root": registration_root.to_string_lossy(),
    }))
}

pub fn io_err(msg: String) -> io::Error {
    io::Error::other(msg)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(label: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!(
            "mossdl-native-host-test-{label}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn automatic_registration_preserves_explicit_ids_until_reset() {
        let root = temp_dir("refresh");
        let host = root.join("mossdl-native-host");
        fs::write(&host, b"stub").unwrap();
        let id = "efcibeidamfecgiepookfdckcogkagko";
        install(&root, &host, &[id.into(), "*".into()], false).unwrap();
        let state = refresh_registration(&root, &host, false).unwrap();
        assert_eq!(state["extra_extension_ids"], json!([id]));
        assert!(state["allowed_origins"].as_array().unwrap().contains(&json!(format!("chrome-extension://{id}/"))));
        install(&root, &host, &[], false).unwrap();
        assert_eq!(refresh_registration(&root, &host, false).unwrap()["extra_extension_ids"], json!([]));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn manifests_include_store_ids_and_forbid_wildcards() {
        let host = Path::new("/tmp/mossdl-native-host");
        let extra = vec![
            "efcibeidamfecgiepookfdckcogkagko".to_string(),
            "not-valid".to_string(),
        ];
        let chrome = chromium_manifest(host, &extra);
        let origins = chrome["allowed_origins"].as_array().unwrap();
        let origin_strs: Vec<&str> = origins.iter().filter_map(Value::as_str).collect();
        assert!(origin_strs.contains(&"chrome-extension://dknlgnaknfaoflbmobdknjfjdagieccm/"));
        assert!(origin_strs.contains(&"chrome-extension://efcibeidamfecgiepookfdckcogkagko/"));
        assert!(!origin_strs.iter().any(|o| o.contains("not-valid")));
        assert!(origin_strs.iter().all(|o| !o.contains('*')));

        let ff = firefox_manifest(host);
        assert_eq!(ff["allowed_extensions"], json!(["capture@mossdl.com"]));

        // Firefox's native_manifest.json schema rejects any unrecognized top-level keys.
        let mut chrome_keys: Vec<&str> = chrome.as_object().unwrap().keys().map(String::as_str).collect();
        chrome_keys.sort();
        assert_eq!(chrome_keys, vec!["allowed_origins", "description", "name", "path", "type"]);

        let mut ff_keys: Vec<&str> = ff.as_object().unwrap().keys().map(String::as_str).collect();
        ff_keys.sort();
        assert_eq!(ff_keys, vec!["allowed_extensions", "description", "name", "path", "type"]);
    }

    #[test]
    fn validator_rejects_unexpected_keys_in_firefox_manifest() {
        let root = temp_dir("unexpected-key");
        let fake_host = root.join("mossdl-native-host");
        fs::write(&fake_host, b"stub").unwrap();
        let manifest_path = root.join(format!("{HOST_NAME}.json"));

        let mut bad = firefox_manifest(&fake_host);
        bad.as_object_mut()
            .unwrap()
            .insert("x-transfer-protocol-version".into(), json!(PROTOCOL_VERSION));
        write_json_pretty(&manifest_path, &bad).unwrap();

        let mut issues = Vec::new();
        assert!(!validate_registered_manifest(
            "firefox",
            BrowserKind::Firefox,
            &manifest_path,
            Some(&fake_host),
            &mut issues,
        ));
        assert!(issues.iter().any(|i| i.contains("unexpected key x-transfer-protocol-version")));

        let clean = firefox_manifest(&fake_host);
        write_json_pretty(&manifest_path, &clean).unwrap();
        issues.clear();
        assert!(validate_registered_manifest(
            "firefox",
            BrowserKind::Firefox,
            &manifest_path,
            Some(&fake_host),
            &mut issues,
        ));
        assert!(issues.is_empty());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn install_and_uninstall_local_registration_is_idempotent() {
        let root = temp_dir("idempotent");
        let reg_root = root.join("reg");
        let fake_host = root.join("mossdl-native-host.exe");
        fs::write(&fake_host, b"stub").unwrap();

        let first = install(&reg_root, &fake_host, &[], false).unwrap();
        assert_eq!(first["installed"], Value::Bool(true));
        assert!(reg_root.join("chromium").join(format!("{HOST_NAME}.json")).is_file());
        assert!(reg_root.join("firefox").join(format!("{HOST_NAME}.json")).is_file());
        assert!(reg_root.join("registration.json").is_file());

        let second = install(&reg_root, &fake_host, &[], false).unwrap();
        assert_eq!(first["files"], second["files"]);

        let removed = uninstall(&reg_root, false).unwrap();
        assert_eq!(removed["installed"], Value::Bool(false));
        assert!(!reg_root.join("registration.json").exists());
        let _ = fs::remove_dir_all(&root);
    }
}
