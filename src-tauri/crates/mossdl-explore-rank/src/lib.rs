//! Pure, zero-I/O Explore DOM analysis, element scoring, ML ranking (M1/M2 GBDT/ISAB),
//! and goal-directed link picking (`explore_pick` / `explore_likely`).
//!
//! Shared as the single source of truth by `transfer-core` (crash-isolated out-of-process
//! helper for untrusted HTML) and `mossdl-explore` (Wave 7 runtime crate).

pub mod contextual;
pub mod dom_menus;
pub mod dom_tools;
pub mod explore_features;
pub mod explore_features_route;
pub mod explore_features_v2;
pub mod explore_gbdt;
pub mod explore_pick;
pub mod explore_ranker;
pub mod explore_set_ranker;
