//! Native Rust Control Plane: SQLite TaskStore, ui_snapshot deltas,
//! direct telemetry events, Direct-URL fast path, and lazy Python router.

mod accounts;
pub mod aria2_rpc;
pub mod aria2_server;
mod autostart;
mod browser_status;
mod captchas;
mod intake_look;
mod media_hosts;
mod installs;
pub mod bulk;
pub mod carry_over;
mod clipboard_watch;
pub mod curl_parse;
mod db_rescue;
mod debrid;
pub mod dev_log;
pub mod dev_log_redact;
#[cfg(feature = "direct-http")]
pub mod direct_url;
#[cfg(not(feature = "direct-http"))]
#[path = "direct_meta.rs"]
pub mod direct_url;
pub(crate) mod direct_transfer;
pub(crate) mod core_session;
pub mod disk_ledger;
mod duplicate_rows;
pub mod events;
pub(crate) mod explore_host;
pub(crate) mod failure_reason;
pub mod keychain;
mod link_text;
pub mod livewire;
mod local_rpc;
pub mod lock;
pub mod mcp_tools;
pub mod missing;
pub(crate) mod move_files;
pub(crate) mod move_store;
pub mod plugin_intake;
pub mod plugin_matcher;
#[cfg(feature = "direct-http")]
pub mod recipe;
pub mod recovery;
pub mod router;
pub(crate) mod rename_file;
mod scheduler_mode;
pub(crate) mod secret_rpc;
pub mod selection_stats;
pub(crate) mod other_hosts;
mod public_proxies;
mod route_health;
mod route_rpc;
pub mod settings_export;
pub mod snapshot;
mod startup;
pub mod store;
pub mod task_sort;
mod timeline;
pub(crate) mod tunnels;
pub mod tutorial_demo;
mod verify_file;
pub(crate) mod vpn;
mod wireguard_conf;
pub mod wave3_rpc;
pub mod wave4_rpc;
pub mod win_fs;

#[cfg(test)]
mod tests;
