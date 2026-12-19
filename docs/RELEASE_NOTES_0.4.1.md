# MossDL v0.4.1

## Highlights

### Reliability, First-Run Onboarding & Linux Shell Fix
- **Zero-defect first-run & onboarding fixes (#3):** fixed WelcomeWizard, modal, hotkey, feature-screen, and localization defects, backed by a canonical `engine/settings_schema.json` single source of truth shared across Python, Rust (`control-plane`), and TypeScript.
- **Linux AppImage & PyInstaller opener fix (#2):** sanitized the host environment for child opener launches, reaped opener children asynchronously, and hardened adjacent shell actions across URL/folder/reveal flows.
- **Guided bug reports & community links:** prefilled the running MossDL version from Help into GitHub bug report templates and linked the MossDL Discord from Settings and localized READMEs.
- **Resilient network & resume handling:**
  - Classified Rust `reqwest` / Windows Winsock resets (`os error 10054`/`10053`/`10060`, connection resets, DNS errors) as retryable transient network failures instead of terminal errors.
  - Preserved `.part.ranges.json` resume state when CDNs such as MediaFire omit strong `ETag`/`Last-Modified` validators, with explicit `[RESUME_INVALIDATED]` diagnostics.
  - Added multi-`Last-Modified` byte validation, `HTTP 401` IP-family retry, `HTTP 410` expired-URL classification, DB migration snapshots, and a concurrent disk ledger with HTTP protocol and filename guards.
- **Live provider & quota reliability:**
  - Forced MEGA HTTPS downloads (`ssl=2`) to avoid plaintext TCP 10054 resets, failed fast on `HTTP 509` bandwidth quota with `QUOTA:509:<retry_after>` / `X-MEGA-Time-Left` failover, and surfaced `"Quota Reached"` in the UI.
  - Cached browser-solved page HTML for Bandcamp stream extraction and added `[CAPTCHA_LOOP_GUARD]` to stop infinite verify/reject auto-solve loops after 2 consecutive rejections.
  - Resolved live scorecard parser and transport bugs across pCloud, Streamable, WordPress Media, PixHost, Imgur, Odysee, Twitch, Giphy, Dropbox, DailyMotion, PageProvider, Transfer.it, and Cyberdrop (`cyberdrop.cr`).
- **Multiplexed Rust RPC bridge & control-plane parity:** upgraded `src-tauri/src/rpc_bridge.rs` with lock-free running checks, per-RPC timeouts, stray stdout resilience, graceful EOF shutdown, and a Windows Kill-on-Close Job Object; handled `ack_event`, `event_acknowledge`, `log_event`, `logs_query`, missing-task checks, and quiet mode natively in Rust so startup does not wake lazy Python unnecessarily.

### Pure-Rust Archives (`rarchive`) & Media Tools
- **Built-in pure-Rust archive extraction (`archive-worker`):** integrated parallel `rarchive` (MIT) as the primary decoder for RAR (1.5–5/7), 7z, and ZIP with zero-copy split handling, drive-aware conditional `ParWriter` (capped by storage class), preallocation, encrypted archive password resolution, `.z01` fallback, clean `.001` split folder names, streaming ZIP verification, partial repair, remote ZIP inspection, and `zip` 9 / `zlib-rs` upgrades. External 7-Zip remains available as an optional fallback for legacy RAR 1.3/1.4 and edge cases.
- **Live extraction UX:** added real-time extraction progress and speed reporting, purple-themed progress bars, parallel staging promotion, file/directory conflict skipping, and built-in RAR status reporting.
- **Bundled media extractors & optional tool setup:** bundled `yt-dlp`, `yt-dlp-ejs`, and `gallery-dl` with verified FFmpeg discovery/installation and optional 7-Zip setup for legacy RAR, plus faster single-GET YouTube stream inspection, parallel hydration, and hardened HLS/DASH pipelines.
- **Native concurrent HLS downloads:** Rust downloads supported on-demand MPEG-TS and fragmented MP4 playlists in parallel, including byte ranges, AES-128 encryption, pause/resume, and the selected proxy or WireGuard route. Live playlists and unsupported formats fall back to FFmpeg. In a local 64-segment test at 30 ms request latency, eight Rust connections completed the transfer 7.11× faster than FFmpeg with matching SHA-256 output.

### Performance, Memory & UI Polish
- **Redesigned DownloadSheet & interactive speed chart:** replaced the fixed-viewBox polyline with a `ResizeObserver`-driven full-bleed interactive chart (`TransferSpeedChart.tsx`) featuring nice-number Y-axis scaling, monotone cubic curves, `AVG` reference line, live endpoint beacon, pointer scrubbing crosshair with glassmorphic tooltip, and full 26-locale i18n coverage.
- **React render-storm & idle memory reductions:** eliminated double-commit cascades in `useSpeedHistory` and `pruneSelection`, froze hidden keep-alive panes in `FigmaRouter`, paused animations when unfocused, expanded in-flight read-RPC deduplication, added idle `mimalloc` purge and RAM-aware write caps, pruned idle proxy pools, and reaped idle `PluginProcessPool` workers.
- **Lower idle resource usage:** history, browser sessions, and several settings/status requests are handled directly in Rust. The Python engine sleeps after inactivity and starts when needed. Background polling, telemetry writes, and transfer buffer retention have been reduced. On Windows, the WebView2 view can suspend while the app is in the tray.
- **Native direct HTTP/HTTPS downloads:** eligible direct file links can now be inspected, queued, downloaded, paused, resumed, retried and canceled through Rust without waking Python. The native control plane records progress and completion in SQLite, reserves disk space and checks filename collisions. Provider links, archives and routes requiring additional policies continue through the existing Python resolver.
- **Smaller application:** lazy-loaded secondary UI pages and trimmed unused bundled Python dependencies and browser-driver metadata. Local Windows measurements showed the main frontend JavaScript chunk shrinking from 1,095 KB to 675 KB and the Rust desktop executable from 11.30 MB to 7.09 MB.
- **Acrylic/Mica glass & layout fixes:** defaulted to Mica, removed harsh indexed `grain.png` overlay, restored cohesive Acrylic/Mica glass styling, anchored the History selection bar above `NowPlayingBar`, stopped Settings search `Ctrl+F` overlap, prevented badge/size truncation, aligned nested History columns, and gave Explore titles wider default room with full-width group headers and `Added` ("Found") hidden by default.
- **Interactive tours:** redesigned the interactive tour overlay and fixed the demo navigation loop and favicon IP stalls.

### Power-User Portability, Integrations & Windows Platform
- **Backup, portability & missing-file checks:** added schema-driven settings export/import (`SettingsPortabilityCard`), portable `.mossdlpart` bundles, missing-file verification, quiet mode, link unwrapping, grabbers, mirrors, live connection targets, debrid account/unlock RPCs, and metered-update controls.
- **Automation & remote control:** added `mossdl-mcp` stdio MCP server binary, live `aria2`-compatible JSON-RPC HTTP server, and `transfer-core` remote-ZIP/repair/mirror RPCs.
- **Windows platform integration:** added DWM dark-mode titlebar sync, native shell and file-lock diagnostics, drive-aware I/O caps, Mark-of-the-Web (MOTW) support, and PE `VERSIONINFO` metadata across MossDL executables.

### Explore, Diagnostics & Verification
- **Explore ranking & shortlink fixes:** prioritized fast, quota-free native hosters (e.g., FuckingFast, Buzzheavier, MediaFire, GoFile, PixelDrain, FileKeeper, VikingFile, DataNodes) over IP-quota-walled MEGA links in Rust and Python ranking; fixed YouTube shortlink hijacks, Tier-0 enumeration/selection, and `selected_item_ids` filtering.
- **MossDL Sentinel & LiveWire telemetry:** added a 3-layer verification suite (offline VCR suite covering all 87 plugins, deterministic Chaos Lab with real `transfer-core`/`archive-worker`/`wg-test-peer`, and parallel live canary runner with scrubbed HAR capture), cross-tier parity tests, static UI guardrails, live Chromium first-run E2E checks, and the LiveWire real-time telemetry HUD with LoAF culprit attribution and DevTools-style layout X-Ray.
- **More reliable providers:** fixed OneDrive consumer share links, Modsbase, Koofr, Twitter/X, Pinterest, Box, Whyp.it, Bandcamp, SendNow, Bunkr, Cyberfile, Iceyfile, ImageBam, ImageVenue, Imx.to, Vipr, Streamtape, Voe and Doodstream. Fixed a concurrent curl_cffi session crash by isolating sessions across threads and streaming requests. The live canary expanded from 31 to 62 passing providers, with 59 recorded replay cassettes and zero parser or transport failures in the recorded run.
- **Dependency security updates:** refreshed the Tauri updater and its ZIP extraction dependency, bundled SQLite, TLS and certificate verification libraries, JSON parsing and URL handling to patched versions identified by RustSec.
- **Cross-platform verification:** corrected the multipart archive scenario for case-sensitive filesystems and expanded checksum verification to CRC32, SHA-384 and SHA-512, alongside MD5, SHA-1 and SHA-256. CI covers Windows, Ubuntu and both Apple Silicon and Intel macOS, including the chaos suite.
- **Release & packaging infrastructure:** unified Windows packager (`scripts/build_engine.ps1` delegating to `scripts/build_engine.py`), two-stage SignPath artifact configs (`.signpath/binaries.xml`, `.signpath/installers.xml`), updater progress reporting, public VirusTotal scan workflow, and mobile-friendly theme-aware README animations.

## Signing & Verification
- Release artifacts will include `SHA256SUMS.txt` and in-app update signatures. Windows Authenticode and macOS notarization are pending, so SmartScreen or Gatekeeper warnings may appear on first launch.
