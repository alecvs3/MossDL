# MossDL v0.3.0

## Highlights

- **Windows 11 File Explorer-Style Column Headers:** Rebuilt the shared table header bar across Downloads, History, Explore, Captchas, VPN Locations, and Proxies with zero-gap pixel-aligned boundaries, full-cell hover highlights, a top-center animated sort chevron, 1:1 cursor-locked resizing, live sliding pointer-driven column rearrangement with smooth drop-settle, header+cell double-click auto-fit, and a right-click column menu (`Size "<Column>" to fit`, `Size all columns to fit`, `Reset columns`).
- **Click'N'Load (CNL / CNL2) Support:** Added a hardened localhost Click'N'Load listener (`127.0.0.1:9666` / `::1:9666`) with a zero-`eval` `jk` key decoder, AES-128-CBC decryption, Chrome Private Network Access headers, DNS-rebinding & SSRF protection, LinkGrabber staging with preserved package names and archive passwords, and a live status toggle in Settings.
- **Instant Startup, Revision-Aware IPC & Indexed SQLite:** Decoupled native window reveal from Python engine hydration for instant first paint, added revision-aware `ui_snapshot` deltas so idle polls skip unchanged sections, removed off-tab History polling, and added indexed SQLite queries (`list_by_state`, `list_by_package_key`).
- **Lightweight Rust Browser Native-Messaging Shim (`mossdl-native-host`):** Replaced heavy Python cold-starts on browser extension clicks with a `~418 KB` Rust shim talking to the running engine over an authenticated local loopback bridge (`BrowserBridgeServer`).
- **Smaller Installers & Unified Parallel Stealth Browser Setup:** Moved Playwright/Patchright's `~88 MB` Node driver out of the installer into an on-demand fetcher (reusing system Node `>= 20` when available), deduplicated Rust helper binaries across Linux/macOS/Windows via `autobins = false`, unified the one-button stealth browser installer (`Node + Slim Clearcote + Slim Camoufox`) with live per-browser progress bars in the Welcome Wizard and Solvers tab, and added an inline Camoufox install CTA in Explore.
- **VPN & Proxy Routing Hardening:** Hardened WireGuard and proxy routing against IP/DNS leaks and added an automated VPN audit harness.
- **Single-Row Keyboard & Toolbar Fixes:** `Delete` / `Backspace` and toolbar actions (Delete, Copy, Pause, Resume, Stop, Folder) now work consistently on a single focused row as well as multi-selections across Downloads, History, Explore, Proxies, and VPN Locations.

## Signing & Verification

- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS Apple Developer notarization are not configured yet, so OS Gatekeeper/SmartScreen warnings may appear on first launch.
