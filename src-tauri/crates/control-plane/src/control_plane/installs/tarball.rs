//! `.tar.xz` and `.tar.gz`, in which programs for Linux and macOS come.

use crate::archive::slim_zip::{inside, link_stays};
use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

pub(super) fn unpack(archive: &Path, folder: &Path, skip: &dyn Fn(&str) -> bool, rename: Option<&str>) -> Result<(), String> {
    let file = BufReader::new(File::open(archive).map_err(|e| e.to_string())?);
    let packed: Box<dyn Read> = if archive.extension().is_some_and(|e| e == "xz") {
        Box::new(lzma_rust2::XzReader::new(file, true))
    } else {
        Box::new(flate2::read::GzDecoder::new(file))
    };
    let (mut tar, mut kept) = (tar::Archive::new(packed), 0);
    for entry in tar.entries().map_err(|e| e.to_string())? {
        let mut entry = entry.map_err(|e| e.to_string())?;
        let name = entry.path().map_err(|e| e.to_string())?.to_string_lossy().into_owned();
        let kind = entry.header().entry_type();
        if !(kind.is_file() || kind.is_symlink()) || skip(&name) {
            continue;
        }
        let to = inside(folder, rename.unwrap_or(&name))?;
        if kind.is_symlink() {
            let link = entry.link_name().map_err(|e| e.to_string())?.unwrap_or_default().to_string_lossy().into_owned();
            if !link_stays(&name, &link) {
                return Err(format!("Unsafe symlink target in archive: {name} -> {link}"));
            }
        }
        std::fs::create_dir_all(to.parent().unwrap_or(folder)).map_err(|e| e.to_string())?;
        entry.unpack(&to).map_err(|e| format!("{name}: {e}"))?;
        kept += 1;
    }
    if kept > 0 { Ok(()) } else { Err("the archive has none of the expected files".into()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tarball_gives_only_what_is_wanted() {
        let folder = std::env::temp_dir().join(format!("mossdl_tar_{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let archive = folder.join("a.tar.gz");
        let mut tar = tar::Builder::new(flate2::write::GzEncoder::new(File::create(&archive).unwrap(), flate2::Compression::fast()));
        for (name, text) in [("node-v1/bin/node", "program"), ("node-v1/README", "text")] {
            let mut header = tar::Header::new_gnu();
            header.set_size(text.len() as u64);
            header.set_mode(0o755);
            tar.append_data(&mut header, name, text.as_bytes()).unwrap();
        }
        tar.into_inner().unwrap().finish().unwrap();
        unpack(&archive, &folder.join("out"), &|name| !name.ends_with("/bin/node"), Some("node")).unwrap();
        assert_eq!(std::fs::read_to_string(folder.join("out/node")).unwrap(), "program");
        assert_eq!(std::fs::read_dir(folder.join("out")).unwrap().count(), 1);
        assert!(unpack(&archive, &folder.join("none"), &|_| true, None).is_err());
        std::fs::remove_dir_all(folder).unwrap();
    }
}
