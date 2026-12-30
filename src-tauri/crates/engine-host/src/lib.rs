//! The engine behind any MossDL shell: the Rust control plane, plus the Python engine started only
//! when a request needs it. Contains no UI framework types.

pub use mossdl_control_plane::control_plane::carry_over::carry_settings;
pub use mossdl_control_plane::control_plane::dev_log::{redact_string, redact_value};

pub mod browser_bridge;
pub mod host;
pub mod paths;
pub mod rpc_bridge;
pub mod spawn;

pub use host::{EngineHost, HostConfig};
