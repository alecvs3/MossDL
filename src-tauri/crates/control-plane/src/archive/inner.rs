//! Archives found inside an unpacked download. Follows `engine/inner_archives.py`.

use super::sets::{self, Kind};
use super::{ask, COMPLETE_PREFIX, STAGING_PREFIX};
use crate::control_plane::direct_transfer::direct_names as names;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

const MAX_ARCHIVES: usize = 20;
const MAX_LISTED: usize = 200;

#[derive(Debug, Clone)]
pub(super) struct Inner {
    /// The file that opens it.
    pub path: PathBuf,
    pub base: String,
    pub format: String,
    pub missing: Vec<u64>,
    pub size: u64,
    pub files: Vec<PathBuf>,
}

impl Inner {
    fn name(&self) -> String {
        self.path.file_name().unwrap_or_default().to_string_lossy().into_owned()
    }
}

fn plain_files(folder: &Path) -> std::io::Result<(Vec<PathBuf>, Vec<PathBuf>)> {
    let (mut files, mut folders) = (Vec::new(), Vec::new());
    for entry in fs::read_dir(folder)? {
        let entry = entry?;
        let name = entry.file_name();
        let name = name.to_string_lossy();
        let kind = entry.file_type()?;
        if name.starts_with(STAGING_PREFIX) || name.starts_with(COMPLETE_PREFIX) || kind.is_symlink() {
            continue;
        }
        if kind.is_dir() { &mut folders } else { &mut files }.push(entry.path());
    }
    Ok((files, folders))
}

/// One per archive or split set, in the output and the folders directly inside it; deeper ones belong to the
/// program itself.
pub(super) fn find(output: &Path) -> Result<Vec<Inner>, String> {
    let text = |e: std::io::Error| e.to_string();
    let (mut files, folders) = plain_files(output).map_err(text)?;
    for folder in folders {
        files.extend(plain_files(&folder).map_err(text)?.0);
    }
    let mut seen: HashSet<(PathBuf, String, Kind)> = HashSet::new();
    let (mut found, mut single) = (Vec::new(), Vec::new());
    let size = |files: &[PathBuf]| files.iter().filter_map(|f| f.metadata().ok()).map(|m| m.len()).sum();
    for path in files {
        let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let folder = path.parent().unwrap_or(output).to_path_buf();
        match sets::detect(&name) {
            Some((base, _, kind)) if kind != Kind::SplitBinary || sets::reads_as_one(&base) => {
                if !seen.insert((folder.clone(), base.to_lowercase(), kind)) {
                    continue;
                }
                let volumes = sets::volumes(&folder, &base, kind)?;
                let missing = sets::missing(&volumes, kind);
                let files: Vec<PathBuf> = volumes.into_iter().map(|(_, path)| path).collect();
                found.push(Inner { path: files[0].clone(), base, format: kind.name().into(), missing, size: size(&files), files });
            }
            None if names::is_archive(&name) => single.push(path),
            _ => {}
        }
    }
    // `name.zip` of `name.z01` is one set, not two.
    single.retain(|path| !found.iter().any(|set: &Inner| set.files.contains(path)));
    found.extend(single.into_iter().map(|path| {
        let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let base = names::stem(&name).to_owned();
        Inner { format: super::format_of(&name[base.len()..]), base, missing: vec![], size: size(std::slice::from_ref(&path)), files: vec![path.clone()], path }
    }));
    found.sort_by(|a, b| a.path.cmp(&b.path));
    found.truncate(MAX_ARCHIVES);
    Ok(found)
}

/// Archives a finished extraction left. A folder shared with other downloads is not searched: they would be listed too.
pub(super) fn inside(job: &Value) -> Result<Vec<Inner>, String> {
    let (input, output) = (Path::new(job["input_path"].as_str().unwrap_or_default()), Path::new(job["output_directory"].as_str().unwrap_or_default()));
    if job["operation"] != "extract" || input.parent() == Some(output) || !output.is_dir() {
        return Ok(Vec::new());
    }
    find(output)
}

pub(super) fn preview(job: &Value, password: Option<&str>, worker: &Path) -> Result<Vec<Value>, String> {
    Ok(inside(job)?.into_iter().map(|archive| {
        let mut row = json!({ "path": archive.path, "name": archive.name(), "parts": archive.files.len(), "missing": archive.missing, "size": archive.size });
        let listed = match archive.missing.first() {
            Some(part) => Err(ask::Refused::Other(format!("missing part {part}"))),
            None => ask::list(worker, &archive.path, password),
        };
        let more = match listed {
            Ok(listed) => {
                let files: Vec<&Value> = listed["entries"].as_array().into_iter().flatten().filter(|e| e["directory"] != true).collect();
                json!({ "entries": files.iter().take(MAX_LISTED).map(|e| json!({ "path": e["path"], "size": e["size"] })).collect::<Vec<_>>(),
                        "files": files.len(), "unpacked_size": listed["expanded_bytes"], "encrypted": listed["encrypted"] })
            }
            // One unreadable archive still leaves the others to choose from.
            Err(why) => json!({ "entries": [], "files": null, "unpacked_size": null, "encrypted": matches!(why, ask::Refused::Password { .. }),
                                "error": why.to_string().chars().take(200).collect::<String>() }),
        };
        if let (Some(row), Value::Object(more)) = (row.as_object_mut(), more) {
            row.extend(more);
        }
        row
    }).collect())
}
