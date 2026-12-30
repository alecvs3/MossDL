//! Minifies and deflate-compresses the 26 translation JSONs from `src/i18n/locales`
//! into `OUT_DIR/locales.rs` so all languages stay 100% offline at ~1.07 MB instead of ~3.98 MB.

use std::env;
use std::fs;
use std::io::Write;
use std::path::PathBuf;

use flate2::write::DeflateEncoder;
use flate2::Compression;

fn main() {
    let manifest_dir = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR"));
    let out_dir = PathBuf::from(env::var_os("OUT_DIR").expect("OUT_DIR"));
    let locales_dir = manifest_dir.join("../../src/i18n/locales");

    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed={}", locales_dir.display());

    let mut files: Vec<(String, PathBuf)> = fs::read_dir(&locales_dir)
        .expect("read src/i18n/locales")
        .filter_map(|entry| {
            let path = entry.ok()?.path();
            if path.extension().and_then(|e| e.to_str()) != Some("json") {
                return None;
            }
            let code = path.file_stem()?.to_str()?.to_owned();
            Some((code, path))
        })
        .collect();
    files.sort_by(|a, b| a.0.cmp(&b.0));
    assert!(!files.is_empty(), "no locale JSON files found in {}", locales_dir.display());

    let compressed_dir = out_dir.join("locales_z");
    fs::create_dir_all(&compressed_dir).expect("create locales_z");

    let mut table = String::from("const LOCALES: &[(&str, &[u8])] = &[\n");
    for (code, path) in &files {
        println!("cargo:rerun-if-changed={}", path.display());
        let raw = fs::read_to_string(path).unwrap_or_else(|e| panic!("read {}: {e}", path.display()));
        let parsed: serde_json::Value =
            serde_json::from_str(&raw).unwrap_or_else(|e| panic!("parse {}: {e}", path.display()));
        let compact = serde_json::to_vec(&parsed).expect("minify locale json");

        let mut enc = DeflateEncoder::new(Vec::new(), Compression::best());
        enc.write_all(&compact).expect("compress locale json");
        let zbytes = enc.finish().expect("finish locale compression");

        let zpath = compressed_dir.join(format!("{code}.deflate"));
        fs::write(&zpath, &zbytes).expect("write compressed locale");
        table.push_str(&format!(
            "    ({code:?}, include_bytes!(concat!(env!(\"OUT_DIR\"), \"/locales_z/{code}.deflate\"))),\n"
        ));
    }
    table.push_str("];\n");
    fs::write(out_dir.join("locales.rs"), table).expect("write locales.rs");
}
