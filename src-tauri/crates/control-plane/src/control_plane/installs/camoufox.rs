//! Camoufox, a Firefox for sites that turn Chromium away. Its archive is mostly fonts for other systems, so only the
//! wanted files are fetched where the server allows it; each has its own checksum in the ZIP.

use super::clearcote::{fresh, settle, unpack};
use super::fetch::{self, slim_message, Asset};
use super::{node, Kind, Notify, Site};
use crate::archive::slim_zip::{self, NotUnpacked, Slim};
use crate::control_plane::browser_status::{camoufox_status_from_dir, file_fingerprint};
use crate::control_plane::vpn::api::place;
use crate::control_plane::wave4_rpc::now_secs;
use crate::orchestrator::job_object::ChildContainment;
use serde_json::{json, Value};
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const REPO: &str = "daijro/camoufox";
const FOLDERS: &[&str] = &["fonts/", "addons/", "desktop-launcher/", "gmp-clearkey/"];
const FILES: &[&str] = &[
    "onnxruntime.dll", "mozinference.dll", "notification-helper.exe", "notificationserver.dll", "nmhproxy.exe", "private_browsing.exe",
    "private_browsing.visualelementsmanifest.xml", "firefox.visualelementsmanifest.xml",
];

/// Fonts of other systems, add-ons and helpers that a hidden browser does not use.
fn left_out(name: &str) -> bool {
    let name = name.replace('\\', "/").to_lowercase();
    let parts: Vec<&str> = name.split('/').filter(|part| !part.is_empty()).collect();
    let Some(last) = parts.last() else { return true };
    // At the top, or in the one folder that holds everything.
    let below = |start: usize| parts.get(start..).map(|rest| rest.join("/")).unwrap_or_default();
    [below(0), below(1)].iter().any(|path| FOLDERS.iter().any(|folder| path.starts_with(folder))) || FILES.contains(last)
}

fn build(os: &str, arch: &str) -> (&'static str, String) {
    let arm = arch == "aarch64";
    match os {
        "windows" => ("win.x86_64", "Windows x86_64".into()),
        "macos" => (if arm { "mac.arm64" } else { "mac.x86_64" }, format!("macOS {arch}")),
        _ => (if arm { "lin.arm64" } else { "lin.x86_64" }, format!("Linux {arch}")),
    }
}

pub(super) fn install(site: &Site, notify: Notify) -> Result<Value, String> {
    let given = std::env::var("CAMOUFOX_RELEASE_URL").ok().filter(|url| !url.is_empty());
    let asset = match given {
        Some(url) => Asset { url, name: "camoufox-slim-win-x64.zip".into(), digest: String::new() },
        None => {
            notify(5, "Fetching latest Camoufox release metadata...");
            let (word, label) = build(std::env::consts::OS, std::env::consts::ARCH);
            fetch::asset(&fetch::github(&site.way, &format!("{REPO}/releases/latest"))?, &[word], &[".zip"])
                .ok_or_else(|| format!("No {label} release asset found in latest Camoufox release"))?
        }
    };
    let folder = site.folder(Kind::Camoufox);
    let new = fresh(&folder)?;
    let done = get(site, &asset, &new, notify);
    settle(&new, &folder, done)?;
    if node::status(&site.root, site.sandbox)["installed"] != true {
        notify(93, "Preparing stealth browser Node driver...");
        node::install(site, &|_, _| {})?;
    }
    notify(95, "Verifying Camoufox execution...");
    let status = camoufox_status_from_dir(Some(&folder), false);
    let exe = status["executable"].as_str().ok_or("Camoufox was unpacked, but its program is missing")?.to_owned();
    let works = verify(Path::new(&exe));
    keep(Path::new(&exe), &status, works.is_ok())?;
    works.map_err(|why| format!("Camoufox verification launch failed after extraction: {why}"))?;
    notify(100, "Camoufox Gecko installed successfully!");
    Ok(site.status(Kind::Camoufox))
}

fn get(site: &Site, asset: &Asset, new: &Path, notify: Notify) -> Result<(), String> {
    notify(12, &format!("Inspecting {} index via HTTP Range (skipping cross-OS fonts)...", asset.name));
    let progress = |fetched, planned, kept, skipped| {
        let (percent, message) = slim_message(fetched, planned, kept, skipped);
        notify(percent, &message);
    };
    match slim_zip::from_web(&site.way, &place(&asset.url), new, &Slim { skip: &left_out, rename: None, progress: &progress }) {
        Ok(done) if done.kept == 0 => return Err("the archive has none of the expected files".into()),
        Ok(done) => {
            let context = json!({ "kept": done.kept, "skipped": done.skipped, "fetched_bytes": done.fetched, "archive_bytes": done.whole });
            super::log(&site.log, "INFO", "[CAMOUFOX_INSTALL] Only the needed parts were fetched", context);
            return Ok(());
        }
        Err(NotUnpacked::Failed(why)) => return Err(why),
        Err(NotUnpacked::NoParts(why)) => {
            super::log(&site.log, "INFO", "[CAMOUFOX_INSTALL] The server sends whole files only", json!({ "reason": why }));
        }
    }
    let temp = new.with_extension("download.zip");
    let done = fetch::verified(&site.way, &asset.url, &temp, asset.digest.strip_prefix("sha256:"), &asset.name, notify).and_then(|()| {
        notify(87, "Unpacking slim Camoufox (stripping cross-OS fonts, addons, and ML DLLs)...");
        unpack(&temp, new, &left_out, None)
    });
    if temp.exists() {
        std::fs::remove_file(&temp).map_err(|e| e.to_string())?;
    }
    done
}

/// Lets it draw an empty page into a file, out of sight.
fn verify(exe: &Path) -> Result<(), String> {
    let folder = std::env::temp_dir().join(format!("mossdl-camoufox-check-{}", crate::control_plane::wave4_rpc::new_uuid_v4()?));
    std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
    let done = draw(exe, &folder);
    // Its helpers let go of their files a moment later.
    for _ in 0..20 {
        if std::fs::remove_dir_all(&folder).is_ok() {
            return done;
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    eprintln!("[INSTALL_FILES_LEFT] {}", folder.display());
    done
}

fn draw(exe: &Path, folder: &Path) -> Result<(), String> {
    let picture = folder.join("page.png");
    let system = match std::env::consts::OS {
        "windows" => json!({ "navigator.platform": "Win32", "navigator.oscpu": "Windows NT 10.0; Win64; x64" }),
        "macos" => json!({ "navigator.platform": "MacIntel", "navigator.oscpu": "Intel Mac OS X 10.15" }),
        _ => json!({ "navigator.platform": "Linux x86_64", "navigator.oscpu": "Linux x86_64" }),
    };
    let mut command = Command::new(exe);
    command.args(["-no-remote", "-wait-for-browser", "-headless", "-profile"]).arg(folder.join("profile"));
    std::fs::create_dir_all(folder.join("profile")).map_err(|e| e.to_string())?;
    command.arg("-screenshot").arg(&picture).arg("data:text/html,<p>MossDL</p>").env("CAMOU_CONFIG_1", system.to_string());
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
    let mut child = command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(|e| e.to_string())?;
    let _contained = ChildContainment::attach(&child);
    let until = Instant::now() + Duration::from_secs(60);
    let drawn = || std::fs::metadata(&picture).is_ok_and(|m| m.len() > 0);
    let ended = loop {
        match child.try_wait().map_err(|e| e.to_string())? {
            Some(status) => break Some(status),
            None if drawn() || Instant::now() > until => break None,
            None => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    if ended.is_none() {
        std::thread::sleep(Duration::from_millis(300)); // It ends by itself after drawing.
        let _ = child.kill(); // It may just have.
        let _ = child.wait();
    }
    match (drawn(), ended) {
        (true, _) => Ok(()),
        (false, Some(status)) => Err(format!("it ended without drawing a page ({status})")),
        (false, None) => Err("it did not draw a page in time".into()),
    }
}

/// What both sides read later instead of starting it again.
fn keep(exe: &Path, status: &Value, works: bool) -> Result<(), String> {
    let (path, size, time) = file_fingerprint(exe).ok_or("the program is gone")?;
    let kept = json!({
        "exe_path": path, "exe_size": size, "exe_mtime_ns": time as u64, "version": status["version"], "size_mb": status["size_mb"],
        "can_run": works, "verified_at": now_secs(),
    });
    std::fs::write(exe.with_file_name(".mossdl-camoufox.json"), kept.to_string()).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    #[test]
    fn fonts_and_helpers_stay_away() {
        for name in ["fonts/a.ttf", "camoufox/fonts/b.ttf", r"addons\ubo.xpi", "NotificationServer.dll", "x/nmhproxy.exe", ""] {
            assert!(super::left_out(name), "{name}");
        }
        for name in ["camoucat.exe", "xul.dll", "browser/omni.ja", "a/b/fonts/c.ttf", "version.json"] {
            assert!(!super::left_out(name), "{name}");
        }
    }
}
