//! Headless, renderer-agnostic UI state machine for MossDL (`mossdl-ui-model`).
//!
//! Owns all non-rendering desktop UI semantics so GPUI, egui, Blitz, or any
//! future Rust renderer can bind purely to layout/paint while inheriting
//! verified 1-to-1 behavioral parity with the current React/Tauri frontend.

pub mod actions;
pub mod bridge_protocol;
pub mod downloads;
pub mod events;
pub mod packages;
pub mod selection;
pub mod settings;
pub mod shell;
pub mod theme_guard;
