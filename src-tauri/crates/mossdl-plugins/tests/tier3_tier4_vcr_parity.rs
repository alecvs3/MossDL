//! Offline VCR parity suite for all migrated Tier-3 (stealth/CAPTCHA/timer),
//! Demoted Media/Social, Tier-4 Core/Cloud, and native Rust MEGA/Transfer.it plugins.
//!
//! Together with `tier1_tier2_vcr_parity.rs` (55 plugins), this completes 95/95
//! native Rust plugin coverage with zero network I/O.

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
        "[{plugin_id}] expected native Rust recipe.jsonc, plugin.js, or compiled provider"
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
                    let direct = item.direct_url.as_deref().unwrap_or("").trim();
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
        "provider_mapped_error" => {
            assert!(
                matches!(outcome, PluginOutcome::ProviderMappedError { .. }),
                "[{plugin_id}] expected ProviderMappedError, got {outcome:?}"
            );
        }
        "metadata" => {
            assert!(
                matches!(outcome, PluginOutcome::Metadata { .. }),
                "[{plugin_id}] expected Metadata, got {outcome:?}"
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

// --- Tier 3: Stealth / CAPTCHA / Timer (18) ---
vcr_test!(vcr_t3_akirabox, "akirabox");
vcr_test!(vcr_t3_bandcamp, "bandcamp");
vcr_test!(vcr_t3_buzzheavier, "buzzheavier");
vcr_test!(vcr_t3_datanodes, "datanodes");
vcr_test!(vcr_t3_ddownload, "ddownload");
vcr_test!(vcr_t3_fileditch, "fileditch");
vcr_test!(vcr_t3_fuckingfast, "fuckingfast");
vcr_test!(vcr_t3_megaup, "megaup");
vcr_test!(vcr_t3_modsbase, "modsbase");
vcr_test!(vcr_t3_modsfile, "modsfile");
vcr_test!(vcr_t3_nitroflare, "nitroflare");
vcr_test!(vcr_t3_rapidgator, "rapidgator");
vcr_test!(vcr_t3_send_now, "send_now");
vcr_test!(vcr_t3_sharemods, "sharemods");
vcr_test!(vcr_t3_transfernow, "transfernow");
vcr_test!(vcr_t3_turbobit, "turbobit");
vcr_test!(vcr_t3_vikingfile, "vikingfile");
vcr_test!(vcr_t3_workupload, "workupload");

// --- Demoted Media / Social (13) ---
vcr_test!(vcr_social_clyp_it, "clyp_it");
vcr_test!(vcr_social_dailymotion, "dailymotion");
vcr_test!(vcr_social_flickr, "flickr");
vcr_test!(vcr_social_imgur, "imgur");
vcr_test!(vcr_social_odysee, "odysee");
vcr_test!(vcr_social_pinterest, "pinterest");
vcr_test!(vcr_social_rumble, "rumble");
vcr_test!(vcr_social_streamable, "streamable");
vcr_test!(vcr_social_tiktok, "tiktok");
vcr_test!(vcr_social_twitch, "twitch");
vcr_test!(vcr_social_twitter, "twitter");
vcr_test!(vcr_social_vsco, "vsco");
vcr_test!(vcr_social_whyp_it, "whyp_it");

// --- Tier 4: Core / Cloud / Native Crypto (9) ---
vcr_test!(vcr_t4_generic, "generic");
vcr_test!(vcr_t4_google_drive, "google-drive");
vcr_test!(vcr_t4_media, "media");
vcr_test!(vcr_t4_onedrive, "onedrive");
vcr_test!(vcr_t4_page, "page");
vcr_test!(vcr_t4_shortlink, "shortlink");
vcr_test!(vcr_t4_terabox, "terabox");
vcr_test!(vcr_t4_mega, "mega");
vcr_test!(vcr_t4_transfer_it, "transfer.it");
