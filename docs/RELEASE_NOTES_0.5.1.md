# MossDL v0.5.1

MossDL 0.5.1 is a maintenance and reliability release resolving Windows installer AV false positives (`0/67` clean on VirusTotal), Firefox native messaging discovery, frozen engine TLS certificates and Clearcote setup on macOS/Linux, Linux Wayland rendering and AppImage delta updates, and new hoster/media support.

## Highlights

- **Windows installer clean VirusTotal pass & smaller bundles (#18):** switched NSIS compression from solid LZMA to zlib, added `--noupx` plus full Windows PE `VSVersionInfo` metadata and icon on `transfer-engine.exe`, replaced custom NSIS `installerHooks` with a modular Rust startup manifest pruner (`bundle_prune.rs`) so upgrades stay clean without triggering Defender `!ml` heuristics, pruned ~8 MB of duplicate `.py` sources and `lxml`, and added a pre-release VirusTotal review gate (all 7/7 platform installers scan **0 detections**).
- **Frozen engine TLS CA bundle & Clearcote macOS/Linux setup (#22):** bundled `certifi` CA roots alongside OS/enterprise CA stores across the engine, HTTP/SOCKS transports, FlareSolverr, notifications, and frozen provider workers; added `.tar.xz`/`.tar.gz` extraction for Clearcote on Linux x64/arm64, fallback to the latest macOS arm64 Clearcote release (`v0.1.0-pre.24`), and hid Clearcote on unsupported macOS Intel systems.
- **Linux window rendering & AppImage delta updates (#23, #19):** disabled non-Windows window transparency and WebKitGTK `backdrop-filter` to fix black/disappearing overlays on Wayland (including KDE Plasma 6), and added dynamic `X-AppImage-*` desktop metadata, embedded `gh-releases-zsync` update info, and `.AppImage.zsync` delta artifacts.
- **Firefox browser extension & native host fixes (#17, MossDL Capture v0.4.1):** removed the non-standard manifest key rejected by Firefox's strict native messaging schema, added strict manifest validation, registered `$XDG_CONFIG_HOME/mozilla/native-messaging-hosts` for Firefox 147+, handled Snap `$XDG_DATA_HOME` overrides, and surfaced Firefox `port.error` disconnect diagnostics in the extension popup.
- **Webshare.cz provider & Stripchat subdomain fix (#21, #20):** added full `webshare.cz` file and paginated folder support with VIP account verification in **Settings -> Accounts** and salted `file_password_salt` hashing for password-protected files; normalized localized/mobile Stripchat subdomains (e.g. `fr.`, `m.`, `pt-br.`) for `yt-dlp`.
- **Core reliability & security:** upgraded `rfd` to `0.18.0` (removing `zbus 5.19.0` / `RUSTSEC-2026-0724`), tolerated Tokio timer jitter in `transfer-core`'s adaptive range policy, prevented duplicate concurrent favicon fetches, and hardened CAPTCHA shutdown handling.

## Signing and verification

Release assets include `SHA256SUMS.txt` and signed Windows updater artifacts. Windows Authenticode and macOS notarization are pending, so operating-system warnings may appear on first launch.
