//! The system keychain, under the names `engine/secrets.py` uses, so both sides read each other's secrets.
//!
//! On Windows every secret is a credential of its own, `transfer-manager/<name>`, as python-keyring writes it:
//! UTF-16, user name `<name>`. Copies from 0.4.2 and older are named `transfer-manager` or `<name>@<service>`.
//! macOS and Linux keep their secrets with the Python engine for now; calls that need one go there.

use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::sync::Mutex;

const SERVICE: &str = "transfer-manager";
#[cfg(any(windows, test))]
const MAX_BLOB: usize = 2560; // CRED_MAX_CREDENTIAL_BLOB_SIZE

enum Backend {
    #[cfg(windows)]
    Windows,
    /// Nothing is kept after the program ends. Tests, and `PYTHON_KEYRING_BACKEND` set to a null keyring.
    Memory(Mutex<HashMap<String, String>>),
    /// A file the live checks share with the engine. Not in released builds.
    #[cfg(debug_assertions)]
    File(std::path::PathBuf),
    #[cfg_attr(windows, allow(dead_code))]
    Unavailable,
}

pub struct Keychain {
    service: String,
    backend: Backend,
}

#[cfg(debug_assertions)]
fn in_file(file: &std::path::Path) -> Value {
    std::fs::read(file).ok().and_then(|bytes| serde_json::from_slice(&bytes).ok()).unwrap_or_else(|| json!({}))
}

impl Keychain {
    pub fn system() -> Self {
        let null = std::env::var("PYTHON_KEYRING_BACKEND")
            .is_ok_and(|name| ["null", "fail"].iter().any(|word| name.to_ascii_lowercase().contains(word)));
        if null || cfg!(test) {
            return Self::memory();
        }
        #[cfg(debug_assertions)]
        if let Some(file) = std::env::var_os("MOSSDL_TEST_KEYRING") {
            return Self { service: SERVICE.into(), backend: Backend::File(file.into()) };
        }
        #[cfg(windows)]
        let backend = Backend::Windows;
        #[cfg(not(windows))]
        let backend = Backend::Unavailable;
        Self { service: SERVICE.into(), backend }
    }

    pub fn memory() -> Self {
        Self { service: SERVICE.into(), backend: Backend::Memory(Mutex::default()) }
    }

    /// False where only the Python engine can reach the keychain.
    pub fn available(&self) -> bool {
        !matches!(self.backend, Backend::Unavailable)
    }

    /// Whether secrets are still there after a restart.
    pub fn persistent(&self) -> bool {
        !matches!(self.backend, Backend::Memory(_))
    }

    pub fn get(&self, name: &str) -> Result<Option<String>, String> {
        match &self.backend {
            #[cfg(windows)]
            Backend::Windows => {
                for target in windows::targets(&self.service, name) {
                    if let Some(found) = windows::read(&target)?.filter(|c| c.user == name) {
                        return Ok(Some(found.value));
                    }
                }
                Ok(None)
            }
            Backend::Memory(map) => Ok(map.lock().map_err(|_| "keychain poisoned")?.get(name).cloned()),
            #[cfg(debug_assertions)]
            Backend::File(file) => Ok(in_file(file)[name].as_str().map(String::from)),
            Backend::Unavailable => Err("the system keychain cannot be read here".into()),
        }
    }

    pub fn set(&self, name: &str, value: &str) -> Result<(), String> {
        match &self.backend {
            #[cfg(windows)]
            Backend::Windows => {
                let [own, older @ ..] = windows::targets(&self.service, name);
                windows::write(&own, name, value)?;
                // Older copies would be out of date.
                older.iter().try_for_each(|target| windows::delete(target, name))
            }
            Backend::Memory(map) => {
                map.lock().map_err(|_| "keychain poisoned")?.insert(name.into(), value.into());
                Ok(())
            }
            #[cfg(debug_assertions)]
            Backend::File(file) => {
                let mut all = in_file(file);
                all[name] = json!(value);
                std::fs::write(file, all.to_string()).map_err(|e| e.to_string())
            }
            Backend::Unavailable => Err("the system keychain cannot be written here".into()),
        }
    }

    pub fn delete(&self, name: &str) -> Result<(), String> {
        match &self.backend {
            #[cfg(windows)]
            Backend::Windows => {
                windows::targets(&self.service, name).iter().try_for_each(|target| windows::delete(target, name))
            }
            Backend::Memory(map) => {
                map.lock().map_err(|_| "keychain poisoned")?.remove(name);
                Ok(())
            }
            #[cfg(debug_assertions)]
            Backend::File(file) => {
                let mut all = in_file(file);
                all[name] = Value::Null;
                std::fs::write(file, all.to_string()).map_err(|e| e.to_string())
            }
            Backend::Unavailable => Err("the system keychain cannot be written here".into()),
        }
    }

    /// Keep a secret and get the reference to store in its place.
    pub fn put(&self, value: &str, kind: &str, name: Option<&str>) -> Result<String, String> {
        if value.is_empty() {
            return Err("secret value must be a non-empty string".into());
        }
        let name = match name.filter(|n| !n.is_empty()) {
            Some(name) => name.to_string(),
            None => format!("{kind}/{}", super::wave4_rpc::new_uuid_v4()?),
        };
        let reference = reference("keychain", &name)?;
        self.set(&name, value)?;
        Ok(reference)
    }

    /// The secret behind a reference; never store or log it.
    pub fn resolve(&self, reference: &str) -> Result<Option<String>, String> {
        self.get(&name_of(reference)?)
    }

    pub fn provider_secrets(&self, key: &str) -> Result<Map<String, Value>, String> {
        let raw = self.get(&format!("provider-secrets/{}", key.trim()))?.unwrap_or_default();
        Ok(serde_json::from_str::<Value>(&raw).ok().and_then(|v| v.as_object().cloned()).unwrap_or_default())
    }

    pub fn set_provider_secrets(&self, key: &str, secrets: &Map<String, Value>) -> Result<String, String> {
        let key = key.trim();
        if key.is_empty() {
            return Err("provider secret key must be a non-empty string".into());
        }
        self.put(&json!(secrets).to_string(), "provider-secrets", Some(&format!("provider-secrets/{key}")))
    }
}

fn reference(scheme: &str, name: &str) -> Result<String, String> {
    if name.is_empty() || name.contains(['\r', '\n']) {
        return Err("invalid secret reference".into());
    }
    let mut out = format!("{scheme}://");
    for byte in name.bytes() {
        if byte.is_ascii_alphanumeric() || b"/._-~".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    Ok(out)
}

/// The name inside `keychain://name`. The host part of such a reference is part of the name.
pub fn name_of(reference: &str) -> Result<String, String> {
    let (scheme, rest) = reference.split_once("://").unwrap_or(("", ""));
    if !matches!(scheme.to_ascii_lowercase().as_str(), "keychain" | "secret") {
        return Err("secret references must use keychain:// or secret://".into());
    }
    let rest = rest.split(['?', '#']).next().unwrap_or("");
    let (bytes, mut out, mut i) = (rest.as_bytes(), Vec::new(), 0);
    while i < bytes.len() {
        let hex = rest.get(i + 1..i + 3).and_then(|h| u8::from_str_radix(h, 16).ok());
        match (bytes[i], hex) {
            (b'%', Some(byte)) => {
                out.push(byte);
                i += 3;
            }
            (byte, _) => {
                out.push(byte);
                i += 1;
            }
        }
    }
    let name = String::from_utf8_lossy(&out).trim_start_matches('/').to_string();
    if name.is_empty() || name.contains(['\r', '\n']) {
        return Err("invalid secret reference".into());
    }
    Ok(name)
}

/// The reference in its one written form.
pub fn checked(reference_text: &str) -> Result<String, String> {
    let scheme = if reference_text.to_ascii_lowercase().starts_with("secret:") { "secret" } else { "keychain" };
    reference(scheme, &name_of(reference_text)?)
}

#[cfg(windows)]
mod windows {
    use windows_sys::Win32::Foundation::{GetLastError, ERROR_NOT_FOUND};
    use windows_sys::Win32::Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_ENTERPRISE, CRED_TYPE_GENERIC,
    };

    pub struct Found {
        pub user: String,
        pub value: String,
    }

    /// Where a secret is, then where older versions and python-keyring itself may have put it.
    pub fn targets(service: &str, name: &str) -> [String; 4] {
        let own = format!("{service}/{name}");
        [own.clone(), format!("{name}@{own}"), service.to_string(), format!("{name}@{service}")]
    }

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain([0]).collect()
    }

    fn failure(what: &str) -> String {
        format!("the Windows keychain could not {what} the secret (error {})", unsafe { GetLastError() })
    }

    pub fn read(target: &str) -> Result<Option<Found>, String> {
        let target = wide(target);
        let mut found: *mut CREDENTIALW = std::ptr::null_mut();
        // SAFETY: `target` ends in NUL and lives through the call; `found` is only read after success.
        if unsafe { CredReadW(target.as_ptr(), CRED_TYPE_GENERIC, 0, &mut found) } == 0 {
            return if unsafe { GetLastError() } == ERROR_NOT_FOUND { Ok(None) } else { Err(failure("read")) };
        }
        // SAFETY: Windows filled `found`; it is copied before `CredFree`.
        let copy = unsafe {
            let cred = &*found;
            let mut user = Vec::new();
            let mut at = cred.UserName;
            while !at.is_null() && *at != 0 {
                user.push(*at);
                at = at.add(1);
            }
            let blob = if cred.CredentialBlob.is_null() {
                Vec::new()
            } else {
                std::slice::from_raw_parts(cred.CredentialBlob, cred.CredentialBlobSize as usize).to_vec()
            };
            CredFree(found as *const _);
            Found { user: String::from_utf16_lossy(&user), value: super::decode(&blob) }
        };
        Ok(Some(copy))
    }

    pub fn write(target: &str, user: &str, value: &str) -> Result<(), String> {
        let blob: Vec<u8> = value.encode_utf16().flat_map(u16::to_le_bytes).collect();
        if blob.len() > super::MAX_BLOB {
            return Err("this secret is too long for the Windows keychain".into());
        }
        let (mut target, mut user) = (wide(target), wide(user));
        let mut comment = wide("Stored using python-keyring");
        // SAFETY: every field may be zero.
        let mut cred: CREDENTIALW = unsafe { std::mem::zeroed() };
        cred.Type = CRED_TYPE_GENERIC;
        cred.TargetName = target.as_mut_ptr();
        cred.UserName = user.as_mut_ptr();
        cred.Comment = comment.as_mut_ptr();
        cred.CredentialBlobSize = blob.len() as u32;
        cred.CredentialBlob = blob.as_ptr() as *mut u8;
        cred.Persist = CRED_PERSIST_ENTERPRISE;
        // SAFETY: all pointers in `cred` outlive the call, which only reads them.
        if unsafe { CredWriteW(&cred, 0) } == 0 { Err(failure("save")) } else { Ok(()) }
    }

    /// Delete the credential if it is `user`'s; the shared older name can belong to another secret.
    pub fn delete(target: &str, user: &str) -> Result<(), String> {
        if !read(target)?.is_some_and(|c| c.user == user) {
            return Ok(());
        }
        let target = wide(target);
        // SAFETY: `target` ends in NUL and lives through the call.
        if unsafe { CredDeleteW(target.as_ptr(), CRED_TYPE_GENERIC, 0) } == 0 && unsafe { GetLastError() } != ERROR_NOT_FOUND {
            return Err(failure("delete"));
        }
        Ok(())
    }
}

/// python-keyring writes UTF-16; other tools may have written UTF-8.
#[cfg(any(windows, test))]
fn decode(blob: &[u8]) -> String {
    let wide: Vec<u16> = blob.chunks_exact(2).map(|pair| u16::from_le_bytes([pair[0], pair[1]])).collect();
    match String::from_utf16(&wide) {
        Ok(text) if blob.len() % 2 == 0 => text.trim_start_matches('\u{feff}').to_string(),
        _ => String::from_utf8_lossy(blob).into_owned(),
    }
}

#[cfg(test)]
#[path = "keychain_tests.rs"]
mod tests;
