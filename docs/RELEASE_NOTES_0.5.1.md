# MossDL v0.5.1

MossDL 0.5.1 is a maintenance and reliability release addressing Windows installer AV false positives, Firefox native messaging discovery, frozen engine TLS certificates, Linux Wayland/AppImage rendering and updates, and new hoster/media support.

## Highlights

- **Windows installer packaging & VirusTotal hardening (#18):** switched NSIS installer compression from solid LZMA to zlib, added explicit `--noupx` along with Windows PE version metadata and icon resources on `transfer-engine.exe`, and added a pre-release VirusTotal review gate before draft releases are published.
- **Frozen engine TLS CA bundle (#22):** bundled `certifi` root certificates and wired the default SSL context across the engine, SOCKS/HTTP transports, FlareSolverr, notifications, and frozen provider workers so HTTPS works reliably on minimal or clean OS installs.
- **Linux window rendering & AppImage delta updates (#23, #19):** disabled non-Windows window transparency and WebKitGTK `backdrop-filter` rules to fix black/disappearing overlays on Wayland (including KDE Plasma 6), and added `X-AppImage-*` update metadata plus `.AppImage.zsync` delta update files.
- **Firefox browser extension & native host fixes (#17, MossDL Capture v0.4.1):** removed the non-standard manifest key rejected by Firefox's strict native messaging schema, added `$XDG_CONFIG_HOME/mozilla/native-messaging-hosts` registration for Firefox 147+, and surfaced Firefox `port.error` disconnect diagnostics in the extension popup.
- **Webshare.cz provider & Stripchat media fix (#21, #20):** added full `webshare.cz` file/folder support with VIP account authentication in **Settings -> Accounts**, and normalized localized Stripchat subdomains (e.g. `fr.stripchat.com`) for `yt-dlp`.
- **Transfer-core reliability:** tolerated minor Tokio timer jitter in the adaptive range policy (`range_policy.rs`) to prevent premature window resets under load.

## Signing and verification

Release assets include `SHA256SUMS.txt` and signed Windows updater artifacts. Windows Authenticode and macOS notarization are pending, so operating-system warnings may appear on first launch.
