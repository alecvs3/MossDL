//! Clearcote, a Chromium that answers captchas. The whole file is fetched, because the published checksum covers it.

use super::fetch::{self, Asset};
use super::{node, Kind, Notify, Site};
use crate::archive::ranges::Way;
use crate::archive::slim_zip::{self, Slim};
use crate::control_plane::wave4_rpc::now_secs;
use mossdl_stealth_cdp::browser::{LaunchOptions, StealthBrowser};
use mossdl_stealth_cdp::manager;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

const REPO: &str = "clearcotelabs/clearcote-browser";
/// The last release known to have a build for Macs with Apple chips.
const MAC_TAG: &str = "v0.1.0-pre.24";
const ENDINGS: &[&str] = &[".zip", ".tar.xz", ".tar.gz"];
/// New files wait here until all are there.
pub(super) const NEW: &str = ".mossdl-new";

pub(super) fn supported() -> (bool, Option<String>) {
    manager::is_clearcote_platform_supported(std::env::consts::OS, std::env::consts::ARCH)
}

/// Words in the name of this computer's build, and its name for a message.
fn build(os: &str, arch: &str) -> (&'static [&'static str], &'static str) {
    match (os, arch) {
        ("windows", _) => (&["windows-x64", "win64", "win-x64"], "Windows x64"),
        ("macos", "aarch64") => (&["macos-arm64", "darwin-arm64", "mac-arm64", "osx-arm64"], "macOS arm64"),
        ("macos", _) => (&["macos-x64", "darwin-x64", "mac-x64", "macos-x86_64", "darwin-x86_64"], "macOS x64"),
        (_, "aarch64") => (&["linux-arm64", "linux-aarch64"], "Linux arm64"),
        _ => (&["linux-x64", "linux-x86_64", "linux64"], "Linux x64"),
    }
}

/// Some releases lack a system, so older ones are looked at too.
fn newest(way: &Way, os: &str, arch: &str) -> Result<Asset, String> {
    let (words, label) = build(os, arch);
    if let Some(found) = fetch::asset(&fetch::github(way, &format!("{REPO}/releases/latest"))?, words, ENDINGS) {
        return Ok(found);
    }
    let releases = fetch::github(way, &format!("{REPO}/releases?per_page=10"))?;
    let older = releases.as_array().into_iter().flatten().filter(|r| r["draft"] != true).find_map(|r| fetch::asset(r, words, ENDINGS));
    if let Some(found) = older {
        return Ok(found);
    }
    let pinned = match (os, arch) {
        ("macos", "aarch64") => fetch::asset(&fetch::github(way, &format!("{REPO}/releases/tags/{MAC_TAG}"))?, words, ENDINGS),
        _ => None,
    };
    pinned.ok_or_else(|| format!("No {label} release asset found in Clearcote releases"))
}

pub(super) fn install(site: &Site, notify: Notify) -> Result<Value, String> {
    if let (false, reason) = supported() {
        return Err(reason.unwrap_or_else(|| "Clearcote is not supported on this platform".into()));
    }
    let folder = site.folder(Kind::Clearcote);
    notify(5, "Fetching latest Clearcote release asset metadata...");
    let asset = newest(&site.way, std::env::consts::OS, std::env::consts::ARCH)?;
    let Some(expected) = asset.digest.strip_prefix("sha256:").filter(|sum| !sum.is_empty()) else {
        return Err(format!("GitHub published no checksum for {}, so it was not downloaded", asset.name));
    };
    let ending = ENDINGS.iter().find(|ending| asset.name.to_lowercase().ends_with(**ending)).unwrap_or(&ENDINGS[0]);
    let temp = folder.join(format!("download.tmp{ending}"));
    let new = fresh(&folder)?;
    let done = fetch::verified(&site.way, &asset.url, &temp, Some(expected), &asset.name, notify).and_then(|()| {
        notify(87, "Unpacking and stripping non-en locales and debug DLLs...");
        unpack(&temp, &new, &manager::is_clearcote_stripped_member, None)
    });
    if let Err(e) = std::fs::remove_file(&temp).or_else(|e| if e.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(e) }) {
        eprintln!("[INSTALL_FILES_LEFT] {}: {e}", temp.display());
    }
    if !site.sandbox {
        mossdl_stealth_cdp::pool::close_shared(); // An older one in use could not be replaced.
    }
    settle(&new, &folder, done)?;
    if node::status(&site.root, site.sandbox)["installed"] != true {
        notify(93, "Preparing stealth browser Node driver...");
        node::install(site, &|_, _| {})?;
    }
    notify(95, "Verifying browser execution...");
    let exe = manager::find_clearcote_executable_in(&folder).ok_or("Clearcote was unpacked, but its program is missing")?;
    if let Err(why) = verify(&exe) {
        return Err(format!("Clearcote verification launch failed after extraction: {why}"));
    }
    notify(100, "Clearcote Chromium installed successfully!");
    Ok(site.status(Kind::Clearcote))
}

/// An empty folder for the new files, without what an earlier try left.
pub(super) fn fresh(folder: &Path) -> Result<PathBuf, String> {
    let new = folder.join(NEW);
    super::remove(&new);
    std::fs::create_dir_all(&new).map_err(|e| format!("{}: {e}", new.display()))?;
    Ok(new)
}

/// Moves the new files over the old ones once all are there.
pub(super) fn settle(new: &Path, folder: &Path, done: Result<(), String>) -> Result<(), String> {
    let moved = done.and_then(|()| crate::archive::remote_zip::move_in(new, folder).map(drop));
    super::remove(new);
    moved
}

/// Any of the three packings; checks every name.
pub(super) fn unpack(archive: &Path, folder: &Path, skip: &dyn Fn(&str) -> bool, rename: Option<&str>) -> Result<(), String> {
    let name = archive.to_string_lossy().to_lowercase();
    if name.ends_with(".zip") {
        let done = slim_zip::from_file(archive, folder, &Slim { skip, rename, progress: &|_, _, _, _| {} })?;
        return if done.kept > 0 { Ok(()) } else { Err("the archive has none of the expected files".into()) };
    }
    #[cfg(any(test, not(windows)))]
    return super::tarball::unpack(archive, folder, skip, rename);
    #[cfg(not(any(test, not(windows))))]
    Err(format!("{} cannot be unpacked on Windows", archive.display()))
}

/// Starts it for real and asks its version; the result is kept next to it for both sides.
fn verify(exe: &Path) -> Result<(), String> {
    let runtime = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().map_err(|e| e.to_string())?;
    let version = runtime.block_on(async {
        let mut options = LaunchOptions::new(exe);
        options.startup_timeout = std::time::Duration::from_secs(45); // A virus scanner reads it all the first time.
        options.extra_args.push("--headless=new".into());
        let browser = StealthBrowser::launch(options).await?;
        let told = browser.transport().send("Browser.getVersion", json!({}), None).await;
        if let Err(e) = browser.close().await {
            eprintln!("[INSTALL_CHECK] {e}");
        }
        told.map(|told| told["product"].as_str().and_then(|p| p.rsplit('/').next()).map(String::from))
    });
    let (exe_path, exe_size, exe_mtime_ns) = manager::exe_fingerprint(exe)?;
    let size: u64 = crate::archive::remote_zip::files_in(exe.parent().unwrap_or(exe)).iter().filter_map(|f| f.metadata().ok()).map(|m| m.len()).sum();
    let works = version.is_ok();
    manager::write_status_manifest(exe, &manager::ClearcoteStatusManifest {
        exe_path, exe_size, exe_mtime_ns,
        version: version.as_ref().ok().cloned().flatten().or_else(|| manager::detect_chromium_version_fast(exe)),
        size_mb: (size as f64 / f64::from(1 << 20) * 10.0).round() / 10.0,
        can_run: works,
        verification: if works { "verified" } else { "failed" }.into(),
        verified_at: works.then(now_secs),
    })?;
    version.map(drop)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_system_has_its_own_build() {
        let release = json!({ "assets": [
            { "name": "clearcote-Windows-x64.exe", "browser_download_url": "no" }, { "name": "clearcote-linux-x64.tar.xz", "browser_download_url": "l" },
            { "name": "Clearcote-Windows-x64.zip", "browser_download_url": "w", "digest": "sha256:1" }, { "name": "clearcote-macos-arm64.tar.gz", "browser_download_url": "m" }] });
        let url = |os, arch| fetch::asset(&release, build(os, arch).0, ENDINGS).map(|a| a.url);
        assert_eq!(url("windows", "x86_64").as_deref(), Some("w"));
        assert_eq!(url("linux", "x86_64").as_deref(), Some("l"));
        assert_eq!(url("macos", "aarch64").as_deref(), Some("m"));
        assert_eq!(url("linux", "aarch64"), None);
    }
}
