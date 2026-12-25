//! Native Rust Control Plane: SQLite TaskStore, ui_snapshot deltas,
//! direct telemetry events, Direct-URL fast path, and lazy Python router.

pub mod aria2_rpc;
pub mod aria2_server;
mod browser_status;
pub mod bulk;
mod db_rescue;
pub mod dev_log;
pub mod dev_log_redact;
#[cfg(feature = "direct-http")]
pub mod direct_url;
#[cfg(not(feature = "direct-http"))]
#[path = "direct_meta.rs"]
pub mod direct_url;
mod direct_transfer;
mod core_session;
pub mod disk_ledger;
pub mod events;
mod failure_reason;
pub mod livewire;
pub mod lock;
pub mod mcp_tools;
pub mod missing;
pub mod plugin_matcher;
#[cfg(feature = "direct-http")]
pub mod recipe;
pub mod recovery;
pub mod router;
pub mod settings_export;
pub mod snapshot;
mod startup;
pub mod store;
pub mod tutorial_demo;
pub mod win_fs;

#[cfg(test)]
mod tests;
