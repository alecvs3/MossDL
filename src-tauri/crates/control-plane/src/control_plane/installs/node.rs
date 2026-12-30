//! The Node program that Python's browser libraries start. One that is there already is used.

use super::fetch::{self, slim_message};
use super::{Notify, Site};
use crate::archive::slim_zip::{self, NotUnpacked, Slim};
use crate::control_plane::vpn::api::place;
use crate::control_plane::vpn::program;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

const VERSION: &str = "v22.14.0";
/// From nodejs.org/dist/v22.14.0/SHASUMS256.txt, as in `engine/node_driver_manager.py`. Change them together with the version.
const CHECKSUMS: [(&str, &str); 8] = [
    ("darwin-arm64.tar.xz", "4e845cb71b4e897289312743b2e31c405a8a48720655404d82a4dce23fc43527"),
    ("darwin-x64.tar.xz", "deb5b211c25f3f803cd49c1c3fc3964e6c3725546d7d9608d994270388dcbf02"),
    ("linux-arm64.tar.xz", "08bfbf538bad0e8cbb0269f0173cca28d705874a67a22f60b57d99dc99e30050"),
    ("linux-x64.tar.xz", "69b09dba5c8dcb05c4e4273a4340db1005abeafe3927efda2bc5b249e80437ec"),
    ("win-arm64.zip", "2d71f5f9b2fffa33baa108c07d74b0d24e0c3dd8f441d567772ae0e3dd4b1a22"),
    ("win-x64.zip", "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217"),
    ("win-arm64/node.exe", "b37c6950508f266d066deb91abe2050fcd3f19e34c86ca89eed72efb40090b57"),
    ("win-x64/node.exe", "33b1bc1a8aca11fd5a4f2699e51019c63c0af30cf437701d07af69be7706771b"),
];
const OLDEST: u32 = 20;
pub(super) const PROGRAM: &str = if cfg!(windows) { "node.exe" } else { "node" };

fn checksum(name: &str) -> Option<&'static str> {
    CHECKSUMS.iter().find(|(known, _)| *known == name).map(|(_, sum)| *sum)
}

/// `v22.14.0` when it runs and is new enough.
fn version(exe: &Path) -> Option<String> {
    let said = program::run(exe, &["--version"], Duration::from_secs(5)).ok().filter(|said| said.code == 0)?;
    let mut numbers = said.out.trim().trim_start_matches('v').split('.').map(|part| part.parse::<u32>());
    let mut next = || numbers.next()?.ok();
    let (major, minor, patch) = (next()?, next()?, next()?);
    (major >= OLDEST).then(|| format!("v{major}.{minor}.{patch}"))
}

/// The program, its version and where it is from.
fn find(root: &Path, sandbox: bool) -> Option<(PathBuf, String, &'static str)> {
    let known = |path: PathBuf, from: &'static str| path.is_file().then(|| version(&path)).flatten().map(|version| (path, version, from));
    let own = root.join("node").join(PROGRAM);
    if sandbox {
        return known(own, "sandbox");
    }
    let given = std::env::var_os("PLAYWRIGHT_NODEJS_PATH").filter(|v| !v.is_empty()).map(PathBuf::from);
    given.and_then(|path| known(path, "env")).or_else(|| known(own, "managed")).or_else(|| known(program::on_path("node")?, "system"))
}

pub(super) fn status(root: &Path, sandbox: bool) -> Value {
    let Some((path, version, from)) = find(root, sandbox) else {
        return json!({ "installed": false, "executable": null, "version": null, "source": "missing", "size_mb": 0.0, "can_run": false });
    };
    let size = std::fs::metadata(&path).map_or(0, |m| m.len()) as f64 / f64::from(1 << 20);
    json!({ "installed": true, "executable": path, "version": version, "source": from, "size_mb": (size * 10.0).round() / 10.0, "can_run": true })
}

pub(super) fn install(site: &Site, notify: Notify) -> Result<Value, String> {
    static ONE: Mutex<()> = Mutex::new(()); // Both browsers may ask for it at once.
    let _one = super::lock(&ONE);
    if let Some((_, version, from)) = find(&site.root, site.sandbox) {
        notify(100, &format!("Using existing Node.js {version} ({from})"));
        return Ok(status(&site.root, site.sandbox));
    }
    let folder = site.folder(super::Kind::Node);
    std::fs::create_dir_all(&folder).map_err(|e| e.to_string())?;
    let arch = if cfg!(target_arch = "aarch64") { "arm64" } else { "x64" };
    let (system, packing) = match std::env::consts::OS {
        "windows" => ("win", "zip"),
        "macos" => ("darwin", "tar.xz"),
        _ => ("linux", "tar.xz"),
    };
    let archive = format!("{system}-{arch}.{packing}");
    let expected = checksum(&archive).ok_or_else(|| format!("No checksum is published for {archive}"))?;
    let url = format!("https://nodejs.org/dist/{VERSION}/node-{VERSION}-{archive}");
    let exe = folder.join(PROGRAM);
    let temp = folder.join(format!("node.tmp.{packing}"));
    let own = checksum(&format!("{system}-{arch}/{PROGRAM}"));
    let unpacked = match own {
        Some(own) => only_the_program(site, &url, &folder, own, notify)?,
        None => false,
    };
    if !unpacked {
        fetch::verified(&site.way, &url, &temp, Some(expected), "Node runtime", notify)?;
        notify(88, &format!("Extracting {PROGRAM} from {archive}..."));
        let done = super::clearcote::unpack(&temp, &folder, &skip, Some(PROGRAM));
        std::fs::remove_file(&temp).map_err(|e| e.to_string())?;
        done?;
    }
    let Some(version) = version(&exe) else {
        let _ = std::fs::remove_file(&exe); // It cannot run; the error says so.
        return Err(format!("Downloaded Node binary failed verification: {}", exe.display()));
    };
    notify(100, &format!("Node.js {version} ready"));
    Ok(status(&site.root, site.sandbox))
}

fn skip(name: &str) -> bool {
    let wanted = if cfg!(windows) { "/node.exe" } else { "/bin/node" };
    !name.replace('\\', "/").ends_with(wanted)
}

/// Only the program out of the ZIP; false when the server sends whole files only.
fn only_the_program(site: &Site, url: &str, folder: &Path, expected: &str, notify: Notify) -> Result<bool, String> {
    notify(12, &format!("Fetching only {PROGRAM} via HTTP Range..."));
    let progress = |fetched, planned, kept, skipped| {
        let (percent, message) = slim_message(fetched, planned, kept, skipped);
        notify(percent, &message);
    };
    match slim_zip::from_web(&site.way, &place(url), folder, &Slim { skip: &skip, rename: Some(PROGRAM), progress: &progress }) {
        Ok(found) if found.kept == 0 => Ok(false),
        Ok(_) => {
            let exe = folder.join(PROGRAM);
            if fetch::sha256(&std::fs::read(&exe).map_err(|e| e.to_string())?) != expected {
                std::fs::remove_file(&exe).map_err(|e| e.to_string())?;
                return Err(format!("SHA-256 mismatch for {PROGRAM} from {url}"));
            }
            Ok(true)
        }
        Err(NotUnpacked::NoParts(why)) => {
            super::log(&site.log, "INFO", "[NODE_WHOLE_ARCHIVE] The server does not send parts", json!({ "reason": why }));
            Ok(false)
        }
        Err(NotUnpacked::Failed(why)) => Err(why),
    }
}
