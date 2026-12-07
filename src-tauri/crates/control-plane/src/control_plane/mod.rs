//! Native Rust Control Plane: SQLite TaskStore, ui_snapshot deltas,
//! direct telemetry events, Direct-URL fast path, and lazy Python router.

pub mod direct_url;
pub mod events;
pub mod lock;
pub mod plugin_matcher;
pub mod recipe;
pub mod recovery;
pub mod router;
pub mod snapshot;
pub mod store;

#[cfg(test)]
mod tests;
