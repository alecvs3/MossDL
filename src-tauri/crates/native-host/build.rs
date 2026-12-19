//! Embed Windows PE VERSIONINFO metadata so SignPath Foundation signing rules
//! and Windows Properties/SmartScreen identify this binary as part of MossDL.

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    #[cfg(windows)]
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        embed_version_info();
    }
}

#[cfg(windows)]
fn embed_version_info() {
    let out = std::path::PathBuf::from(std::env::var("OUT_DIR").expect("OUT_DIR"));
    let ver = std::env::var("CARGO_PKG_VERSION").expect("CARGO_PKG_VERSION");
    let parts: Vec<u32> = ver
        .split(['.', '-', '+'])
        .take(3)
        .map(|p| p.parse().unwrap_or(0))
        .collect();
    let commas = format!(
        "{},{},{},0",
        parts.first().copied().unwrap_or(0),
        parts.get(1).copied().unwrap_or(0),
        parts.get(2).copied().unwrap_or(0),
    );
    let rc = format!(
        "1 VERSIONINFO\n\
         FILEVERSION {commas}\n\
         PRODUCTVERSION {commas}\n\
         FILEOS 0x40004\n\
         FILETYPE 0x1\n\
         BEGIN\n\
           BLOCK \"StringFileInfo\"\n\
           BEGIN\n\
             BLOCK \"040904B0\"\n\
             BEGIN\n\
               VALUE \"CompanyName\", \"MossDL\"\n\
               VALUE \"FileDescription\", \"MossDL Browser Native Host\"\n\
               VALUE \"ProductName\", \"MossDL\"\n\
               VALUE \"FileVersion\", \"{ver}\"\n\
               VALUE \"ProductVersion\", \"{ver}\"\n\
               VALUE \"OriginalFilename\", \"mossdl-native-host.exe\"\n\
               VALUE \"LegalCopyright\", \"GPL-3.0-or-later\"\n\
             END\n\
           END\n\
           BLOCK \"VarFileInfo\"\n\
           BEGIN\n\
             VALUE \"Translation\", 0x0409, 0x04B0\n\
           END\n\
         END\n"
    );
    let path = out.join("version.rc");
    std::fs::write(&path, rc).expect("write version.rc");
    embed_resource::compile(&path, embed_resource::NONE)
        .manifest_optional()
        .expect("embed mossdl-native-host VERSIONINFO resource");
}
