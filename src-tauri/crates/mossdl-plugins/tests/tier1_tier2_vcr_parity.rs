//! Offline VCR parity suite for all migrated Tier-1 (`recipe.jsonc` / `plugin.js`)
//! and Tier-2 (`plugin.js`) MossDL Rust plugins.
//!
//! Every test replays the real recorded cassette in `tests/canary/vcr/cassettes/<id>.vcr.json`
//! through `PluginEngine` + `VcrHttpClient` with zero network I/O.

use mossdl_plugins::http::PluginHttpClient;
use mossdl_plugins::vcr::{VcrCassette, VcrHttpClient};
use mossdl_plugins::{PluginEngine, PluginOutcome, ResolveContext};
use std::path::PathBuf;
use std::sync::Arc;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf()
}

fn assert_vcr_parity(plugin_id: &str) {
    let root = repo_root();
    let cassette_path = root
        .join("tests/canary/vcr/cassettes")
        .join(format!("{plugin_id}.vcr.json"));
    let cassette = VcrCassette::load(&cassette_path)
        .unwrap_or_else(|e| panic!("[{plugin_id}] failed to load cassette: {e}"));
    let http: Arc<dyn PluginHttpClient> = Arc::new(VcrHttpClient::from_cassette(&cassette));
    let engine = PluginEngine::new(root.join("plugins"), http);
    assert!(
        engine.has_native_plugin(plugin_id),
        "[{plugin_id}] expected native Rust recipe.jsonc or plugin.js"
    );

    let op = if cassette.operation.is_empty() {
        "resolve"
    } else {
        cassette.operation.as_str()
    };
    let outcome = engine.execute(plugin_id, &cassette.input_url, ResolveContext::new(op));

    let expected_outcome = cassette
        .expected
        .get("outcome")
        .and_then(|v| v.as_str())
        .unwrap_or("items");

    match expected_outcome {
        "items" => match outcome {
            PluginOutcome::Items { items } => {
                let min_items = cassette
                    .expected
                    .get("min_items")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(1) as usize;
                assert!(
                    items.len() >= min_items,
                    "[{plugin_id}] expected >= {min_items} items, got {}",
                    items.len()
                );
                for (idx, item) in items.iter().enumerate() {
                    assert_eq!(
                        item.provider, plugin_id,
                        "[{plugin_id}] item[{idx}] provider mismatch"
                    );
                    assert!(
                        !item.filename.trim().is_empty(),
                        "[{plugin_id}] item[{idx}] has empty filename"
                    );
                    let direct = item
                        .direct_url
                        .as_deref()
                        .unwrap_or("")
                        .trim();
                    assert!(
                        direct.starts_with("http://") || direct.starts_with("https://"),
                        "[{plugin_id}] item[{idx}] has invalid direct_url: {direct:?}"
                    );
                }
            }
            other => panic!("[{plugin_id}] expected Items, got {other:?}"),
        },
        "needs_captcha" => {
            assert!(
                matches!(outcome, PluginOutcome::NeedsCaptcha { .. }),
                "[{plugin_id}] expected NeedsCaptcha, got {outcome:?}"
            );
        }
        "needs_user" => {
            assert!(
                matches!(outcome, PluginOutcome::NeedsUser { .. }),
                "[{plugin_id}] expected NeedsUser, got {outcome:?}"
            );
        }
        "not_found" => {
            assert!(
                matches!(outcome, PluginOutcome::NotFound { .. }),
                "[{plugin_id}] expected NotFound, got {outcome:?}"
            );
        }
        "rate_limited" => {
            assert!(
                matches!(outcome, PluginOutcome::RateLimited { .. }),
                "[{plugin_id}] expected RateLimited, got {outcome:?}"
            );
        }
        other => panic!("[{plugin_id}] unsupported expected.outcome={other:?}"),
    }
}

macro_rules! vcr_test {
    ($fn_name:ident, $plugin_id:expr) => {
        #[test]
        fn $fn_name() {
            assert_vcr_parity($plugin_id);
        }
    };
}

// --- Tier 1 (4 pilot recipes + 15 migrated = 19) ---
vcr_test!(vcr_t1_catbox, "catbox");
vcr_test!(vcr_t1_pixeldrain, "pixeldrain");
vcr_test!(vcr_t1_modrinth, "modrinth");
vcr_test!(vcr_t1_huggingface, "huggingface");
vcr_test!(vcr_t1_dropbox, "dropbox");
vcr_test!(vcr_t1_simfileshare, "simfileshare");
vcr_test!(vcr_t1_box, "box");
vcr_test!(vcr_t1_owncloud, "owncloud");
vcr_test!(vcr_t1_pillowcase, "pillowcase");
vcr_test!(vcr_t1_krakenfiles, "krakenfiles");
vcr_test!(vcr_t1_upload_ee, "upload_ee");
vcr_test!(vcr_t1_anontransfer, "anontransfer");
vcr_test!(vcr_t1_nova_storage, "nova_storage");
vcr_test!(vcr_t1_doodstream, "doodstream");
vcr_test!(vcr_t1_mixdrop, "mixdrop");
vcr_test!(vcr_t1_vipr, "vipr");
vcr_test!(vcr_t1_webmshare, "webmshare");
vcr_test!(vcr_t1_sendvid, "sendvid");
vcr_test!(vcr_t1_giphy, "giphy");

// --- Tier 2 (1 pilot JS + 35 migrated = 36) ---
vcr_test!(vcr_t2_gofile, "gofile");
vcr_test!(vcr_t2_archive_org, "archive_org");
vcr_test!(vcr_t2_sourceforge, "sourceforge");
vcr_test!(vcr_t2_mediafire, "mediafire");
vcr_test!(vcr_t2_bunkr, "bunkr");
vcr_test!(vcr_t2_cyberdrop, "cyberdrop");
vcr_test!(vcr_t2_1fichier, "1fichier");
vcr_test!(vcr_t2_wetransfer, "wetransfer");
vcr_test!(vcr_t2_pcloud, "pcloud");
vcr_test!(vcr_t2_koofr, "koofr");
vcr_test!(vcr_t2_yandex_disk, "yandex_disk");
vcr_test!(vcr_t2_cloud_mail_ru, "cloud_mail_ru");
vcr_test!(vcr_t2_webshare, "webshare");
vcr_test!(vcr_t2_swisstransfer, "swisstransfer");
vcr_test!(vcr_t2_filemail, "filemail");
vcr_test!(vcr_t2_filester, "filester");
vcr_test!(vcr_t2_chevereto_generic, "chevereto_generic");
vcr_test!(vcr_t2_imagepond, "imagepond");
vcr_test!(vcr_t2_imgbb, "imgbb");
vcr_test!(vcr_t2_imglike, "imglike");
vcr_test!(vcr_t2_cyberfile, "cyberfile");
vcr_test!(vcr_t2_iceyfile, "iceyfile");
vcr_test!(vcr_t2_imagebam, "imagebam");
vcr_test!(vcr_t2_imagevenue, "imagevenue");
vcr_test!(vcr_t2_imgbox, "imgbox");
vcr_test!(vcr_t2_imx_to, "imx_to");
vcr_test!(vcr_t2_pixhost, "pixhost");
vcr_test!(vcr_t2_postimg, "postimg");
vcr_test!(vcr_t2_streamtape, "streamtape");
vcr_test!(vcr_t2_voe, "voe");
vcr_test!(vcr_t2_modsfire, "modsfire");
vcr_test!(vcr_t2_rootz, "rootz");
vcr_test!(vcr_t2_gupload, "gupload");
vcr_test!(vcr_t2_filekeeper, "filekeeper");
vcr_test!(vcr_t2_discourse, "discourse");
vcr_test!(vcr_t2_wordpress_media, "wordpress_media");
