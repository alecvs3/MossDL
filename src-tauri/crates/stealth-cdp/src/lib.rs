//! Pure-Rust Stealth CDP driver for Clearcote Chromium.
//!
//! Eliminates the Node.js v22 runtime (~124–133 MB active RAM, ~88 MB disk,
//! ~326 ms cold-start latency) and 4-hop Python↔Node IPC while preserving
//! Patchright / `rebrowser-patches` stealth semantics (never sends
//! `Runtime.enable` or `Console.enable`).

pub mod browser;
pub mod page;
pub mod transport;

pub use browser::{default_clearcote_path, LaunchOptions, StealthBrowser, StealthContext, CLEARCOTE_SAFE_ARGS};
pub use page::StealthPage;
pub use transport::{CdpEvent, CdpTransport};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn safe_args_preserve_anti_bot_surface() {
        let forbidden = [
            "--disable-gpu",
            "--single-process",
            "--enable-automation",
            "--headless=old",
        ];
        for flag in forbidden {
            assert!(
                !CLEARCOTE_SAFE_ARGS.contains(&flag),
                "forbidden fingerprint-unsafe flag present: {flag}"
            );
        }
        assert!(CLEARCOTE_SAFE_ARGS.contains(&"--headless=new"));
        assert!(CLEARCOTE_SAFE_ARGS.contains(&"--no-startup-window"));
        assert!(CLEARCOTE_SAFE_ARGS.contains(&"--disable-background-networking"));
    }

    #[test]
    fn stealth_guardrail_blocks_runtime_and_console_enable() {
        assert!(transport::is_blocked_stealth_method("Runtime.enable"));
        assert!(transport::is_blocked_stealth_method("Console.enable"));
        assert!(!transport::is_blocked_stealth_method("Runtime.evaluate"));
        assert!(!transport::is_blocked_stealth_method("Page.createIsolatedWorld"));
        assert!(!transport::is_blocked_stealth_method("Fetch.enable"));
    }
}
