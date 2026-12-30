//! Pure-Rust Stealth CDP driver for Clearcote Chromium.
//!
//! Eliminates the Node.js v22 runtime (~124–133 MB active RAM, ~88 MB disk,
//! ~326 ms cold-start latency) and 4-hop Python↔Node IPC while preserving
//! Patchright / `rebrowser-patches` stealth semantics (never sends
//! `Runtime.enable` or `Console.enable`).

pub mod browser;
mod challenge;
pub mod cookies;
pub mod daemon;
pub mod guard;
mod guard_requests;
pub mod intercept;
#[cfg(windows)]
mod job;
pub mod links;
pub mod manager;
pub mod page;
pub mod pool;
pub mod proxy;
pub mod request;
pub mod solve;
mod solve_act;
mod solve_step;
pub mod timer;
pub mod transport;
pub mod turnstile;

#[cfg(test)]
mod rule_tests;
#[cfg(test)]
mod tests;

pub use browser::{
    default_clearcote_path, LaunchOptions, StealthBrowser, StealthContext, CLEARCOTE_SAFE_ARGS,
};
pub use daemon::{DaemonConfig, LaneGuard, StealthDaemon, WarmTabEntry, WarmTabKey, WarmTabPool};
pub use intercept::{
    AdblockPruner, CapturedDownload, CapturedPost, InterceptConfig, ProxyAuth,
};
pub use manager::{
    find_clearcote_executable, read_status_manifest, sha256_file, verify_sha256,
    write_status_manifest, ClearcoteStatus, ClearcoteStatusManifest, MANIFEST_NAME,
};
pub use page::StealthPage;
pub use transport::{CdpEvent, CdpTransport};
pub use turnstile::{
    click_turnstile_widget, dispatch_human_click, enable_oopif_auto_attach,
    find_turnstile_node_ids, get_content_quads, get_pierced_document, jittered_point_in_box,
    quad_bounding_box, BoundingBox,
};
