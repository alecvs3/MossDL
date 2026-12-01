# MossDL v0.2.2

## Highlights

- **Cross-Platform Builds (Windows, Linux, and macOS):** Added native Linux (`.AppImage`, `.deb`, `.rpm`) and macOS (Apple Silicon `arm64` & Intel `x64` `.dmg` / `.app.tar.gz`) builds alongside Windows (`.exe`, `.msi`), with cross-platform Clearcote/Camoufox managers, POSIX executable/symlink ZIP extraction, Linux XDG & macOS Keychain/native-messaging support, SQLite 3.37 compatibility, and macOS `⌘` hotkeys.
- **Tiered Explore Orchestrator & Live Extraction:** Upgraded Explore with a multi-tier cascade (`Plugin → Media → Static HTTP → Clearcote → Slim Camoufox → Manual`), host capability memory, Shadow DOM / structured-data extraction, and an optional Authentication popover (Basic Auth & cookies).
- **Slim Camoufox & HTTP Range Partial-ZIP Installer:** Added a slim Gecko fallback browser manager (`~380 MB` unpacked vs `2.48 GB` upstream) with HTTP `Range` partial-ZIP extraction that skips cross-OS font packs and non-English locales before downloading.
- **Configurable Archive Subfolders & Post-Extract Cleanup:** Multi-part archives now default to saving inside a dedicated package subfolder, grouping companion files together, and deleting source archive parts after successful extraction — all configurable in Settings and per-download in Add URL.
- **Signed-Safe URL Tracking Cleanup:** Strips `utm_*`, `fbclid`, `gclid`, and other tracking parameters across engine intake and the browser extension while preserving signed URLs byte-for-byte.
- **Clearcote Setup Polish & Smaller Installers:** Preloads Clearcote status on startup to eliminate setup flicker, strips release symbols, deduplicates `archive-worker` and Playwright's Node driver, and verifies Explore automatically in packaged smoke checks.

## Signing & Verification

- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS Apple Developer notarization are not configured yet, so OS Gatekeeper/SmartScreen warnings may appear on first launch.
