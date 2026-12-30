//! Framework-agnostic native OS shell shims for MossDL (`mossdl-platform-shell`).
//!
//! Shared by both the current Tauri shell (`0.5.x` / `0.6.0` transition) and
//! any standalone native Rust UI shell (GPUI, egui, or Blitz).

pub mod bundle_prune;
pub mod dates;
pub mod dialogs;
pub mod keep_awake;
pub mod memory;
pub mod shell_open;
pub mod taskbar;
pub mod win_capture;
pub mod win_dwm;
pub mod win_instance;
pub mod win_offscreen;
pub mod win_quiet;
