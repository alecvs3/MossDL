//! Release lists from GitHub and downloads that are compared with a published checksum.

use super::Notify;
use crate::archive::ranges::{Way, Web};
use crate::control_plane::vpn::api::{place, Api};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::Write;
use std::path::Path;
use std::time::Duration;

pub(super) struct Asset {
    pub url: String,
    pub name: String,
    /// `sha256:…`, or nothing when GitHub has none.
    pub digest: String,
}

pub(super) fn github(way: &Way, path: &str) -> Result<Value, String> {
    let web = Web::new(way.clone())?;
    Api(&web).get("GitHub", &format!("https://api.github.com/repos/{path}"), &[("User-Agent", "Mozilla/5.0 TransferManager/1.0")])
}

/// The first file of a release whose name has one of the words and one of the endings.
pub(super) fn asset(release: &Value, words: &[&str], endings: &[&str]) -> Option<Asset> {
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    release["assets"].as_array()?.iter().find_map(|asset| {
        let name = text(&asset["name"]).to_lowercase();
        let fits = words.iter().any(|word| name.contains(word)) && endings.iter().any(|ending| name.ends_with(ending));
        fits.then(|| Asset { url: text(&asset["browser_download_url"]), name: text(&asset["name"]), digest: text(&asset["digest"]) })
    })
}

pub(super) fn sha256(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn mb(bytes: u64) -> f64 {
    bytes as f64 / f64::from(1 << 20)
}

/// A whole file. It is removed again when it is not what was published; no checksum means nothing to compare.
pub(super) fn verified(way: &Way, url: &str, to: &Path, expected: Option<&str>, label: &str, notify: Notify) -> Result<(), String> {
    let web = Web::new(way.clone())?;
    let (mut sum, mut done, mut shown) = (Sha256::new(), 0u64, -1);
    let mut file = File::create(to).map_err(|e| format!("{}: {e}", to.display()))?;
    let got = web.stream(&place(url), Duration::from_secs(45), |piece, size| {
        file.write_all(piece).map_err(|e| e.to_string())?;
        sum.update(piece);
        done += piece.len() as u64;
        if let Some(size) = size.filter(|size| *size > 0) {
            let percent = 15 + (done as f64 / size as f64 * 70.0) as i64;
            if percent != shown {
                shown = percent;
                notify(percent, &format!("Downloading {label}: {:.1} / {:.1} MB", mb(done), mb(size)));
            }
        }
        Ok(())
    });
    drop(file);
    let fits = got.and_then(|()| match expected {
        Some(expected) if !hex(&sum.finalize()).eq_ignore_ascii_case(expected) => Err(format!("SHA-256 mismatch downloading {url}")),
        _ => Ok(()),
    });
    if fits.is_err() {
        let _ = std::fs::remove_file(to); // The error that counts is told.
    }
    fits
}

pub(super) fn slim_message(fetched: u64, planned: u64, kept: usize, skipped: usize) -> (i64, String) {
    let percent = 15 + (fetched as f64 / planned as f64 * 75.0) as i64;
    (percent.min(90), format!("Downloading slim files: {:.1} / {:.1} MB ({kept} kept, {skipped} skipped)", mb(fetched), mb(planned)))
}
