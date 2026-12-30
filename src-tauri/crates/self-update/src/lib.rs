//! In-app updates, from the same feed and with the same key as the Tauri shell.
//!
//! The feed is not signed, only the installer is. So nothing of the feed is believed beyond "this may
//! be newer": the installer must carry a valid signature, made for exactly the announced version.

mod installer;

use std::path::{Path, PathBuf};
use std::time::Duration;

use base64::{engine::general_purpose::STANDARD, Engine as _};
use minisign_verify::{PublicKey, Signature};
use semver::Version;
use serde::Deserialize;
use url::Url;

pub use installer::start_installer;

/// Whether this system's installer can be started from here.
pub const CAN_INSTALL: bool = cfg!(windows);
const LARGEST_FEED: usize = 1024 * 1024;
const LARGEST_INSTALLER: usize = 1024 * 1024 * 1024;

/// Where updates come from, and the public half of the key that signs them.
#[derive(Clone, Debug)]
pub struct Source {
    pub feed: String,
    pub public_key: String,
    /// For checks against a server on this computer.
    pub allow_http: bool,
}

impl Source {
    /// What the release build put in. Other builds have no updates.
    pub fn built_in() -> Option<Self> {
        let (feed, key) = (option_env!("MOSSDL_UPDATE_URL")?.trim(), option_env!("MOSSDL_UPDATER_PUBKEY")?.trim());
        (!feed.is_empty() && !key.is_empty()).then(|| Self { feed: feed.into(), public_key: key.into(), allow_http: false })
    }

    fn address(&self, address: &str) -> Result<Url, String> {
        let url = Url::parse(address).map_err(|e| format!("bad update address: {e}"))?;
        match url.scheme() {
            "https" => Ok(url),
            "http" if self.allow_http => Ok(url),
            other => Err(format!("updates are not loaded over {other}")),
        }
    }

    fn client(&self) -> Result<reqwest::Client, String> {
        reqwest::Client::builder()
            .user_agent("MossDL")
            .https_only(!self.allow_http)
            .connect_timeout(Duration::from_secs(20))
            .read_timeout(Duration::from_secs(60))
            .build()
            .map_err(text)
    }
}

/// A newer version. Its installer is not checked before [`download`].
#[derive(Clone, Debug, PartialEq)]
pub struct Release {
    pub version: String,
    pub notes: String,
    url: String,
    signature: String,
}

#[derive(Deserialize)]
struct Feed {
    version: String,
    #[serde(default)]
    notes: Option<String>,
    platforms: std::collections::HashMap<String, Installer>,
}

#[derive(Deserialize)]
struct Installer {
    signature: String,
    url: String,
}

fn text(error: reqwest::Error) -> String {
    let mut said = error.to_string();
    let mut cause = std::error::Error::source(&error);
    while let Some(inner) = cause {
        said = format!("{said}: {inner}");
        cause = inner.source();
    }
    said
}

fn platform() -> String {
    let system = if cfg!(target_os = "macos") { "darwin" } else { std::env::consts::OS };
    format!("{system}-{}", std::env::consts::ARCH)
}

/// The feed's release when it is newer than `current` and made for this system.
fn newer(feed: &[u8], current: &str) -> Result<Option<Release>, String> {
    let feed = feed.strip_prefix(b"\xef\xbb\xbf").unwrap_or(feed);
    let mut feed: Feed = serde_json::from_slice(feed).map_err(|e| format!("the update list cannot be read: {e}"))?;
    let offered = Version::parse(feed.version.trim_start_matches('v')).map_err(|e| format!("bad version in the update list: {e}"))?;
    let current = Version::parse(current).map_err(|e| e.to_string())?;
    if offered <= current {
        return Ok(None);
    }
    let platform = platform();
    let installer = feed.platforms.remove(&platform).ok_or_else(|| format!("version {offered} has no installer for {platform}"))?;
    Ok(Some(Release { version: offered.to_string(), notes: feed.notes.unwrap_or_default(), url: installer.url, signature: installer.signature }))
}

/// Blocks until the feed answered.
pub fn check(source: &Source, current: &str) -> Result<Option<Release>, String> {
    let address = source.address(&source.feed)?;
    newer(&fetch(source, address, LARGEST_FEED, &|_, _| {})?, current)
}

/// Blocks until the installer is loaded and verified, and returns where it was saved. `progress` gets
/// the bytes so far and the whole size, if the server tells it.
pub fn download(source: &Source, release: &Release, progress: &dyn Fn(u64, Option<u64>)) -> Result<PathBuf, String> {
    let data = fetch(source, source.address(&release.url)?, LARGEST_INSTALLER, progress)?;
    verify(&data, &release.signature, &source.public_key, &release.version)?;
    save(&std::env::temp_dir().join(format!("mossdl-update-{}", std::process::id())), &data)
}

fn save(folder: &Path, data: &[u8]) -> Result<PathBuf, String> {
    // What an earlier try in this same process left.
    if let Err(error) = std::fs::remove_dir_all(folder) {
        if error.kind() != std::io::ErrorKind::NotFound {
            return Err(format!("could not clear {}: {error}", folder.display()));
        }
    }
    std::fs::create_dir(folder).map_err(|e| format!("could not create {}: {e}", folder.display()))?;
    let file = folder.join("MossDL-setup.exe");
    std::fs::write(&file, data).map_err(|e| format!("could not save the update: {e}"))?;
    Ok(file)
}

fn fetch(source: &Source, address: Url, largest: usize, progress: &dyn Fn(u64, Option<u64>)) -> Result<Vec<u8>, String> {
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(|e| e.to_string())?;
    runtime.block_on(async {
        let mut answer = source.client()?.get(address).send().await.and_then(reqwest::Response::error_for_status).map_err(text)?;
        let size = answer.content_length();
        let mut data = Vec::new();
        while let Some(part) = answer.chunk().await.map_err(text)? {
            if data.len() + part.len() > largest {
                return Err("the update is larger than expected".into());
            }
            data.extend_from_slice(&part);
            progress(data.len() as u64, size);
        }
        Ok(data)
    })
}

fn verify(data: &[u8], signature: &str, public_key: &str, version: &str) -> Result<(), String> {
    let decode = |what: &str, value: &str| {
        let bytes = STANDARD.decode(value.trim()).map_err(|e| format!("bad {what}: {e}"))?;
        String::from_utf8(bytes).map_err(|e| format!("bad {what}: {e}"))
    };
    let key = PublicKey::decode(&decode("update key", public_key)?).map_err(|e| format!("bad update key: {e}"))?;
    let signature = Signature::decode(&decode("signature", signature)?).map_err(|e| format!("bad signature: {e}"))?;
    key.verify(data, &signature, false).map_err(|e| format!("the update is not signed by MossDL: {e}"))?;
    // Signed too, so an old installer cannot be passed off as a new version.
    if signed_for(signature.trusted_comment(), version) {
        Ok(())
    } else {
        Err(format!("the update is signed, but not as version {version}"))
    }
}

/// `timestamp:… file:MossDL_0.6.0_x64-setup.exe`, with `version:0.6.0` from newer signing tools.
fn signed_for(comment: &str, version: &str) -> bool {
    let field = |name: &str| comment.split('\t').find_map(|part| part.trim().strip_prefix(name));
    match field("version:") {
        Some(signed) => signed.trim_start_matches('v') == version,
        None => field("file:").is_some_and(|file| file.split('_').any(|part| part == version)),
    }
}

#[cfg(test)]
mod tests;
