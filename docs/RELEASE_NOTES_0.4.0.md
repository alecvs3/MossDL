# MossDL v0.4.0

## Highlights

### Native Rust Control Plane & 5-Crate Workspace
- **Fast-booting Rust front-door & lazy Python:** Tauri now initializes `RustControlPlane` (`rusqlite` WAL schema v8, OS-level single-instance lock, startup crash-recovery and disk reconciliation, revision-aware `ui_snapshot` deltas, and native Click'N'Load listener) directly at startup without eagerly spawning Python. Python spawns lazily only when site scrapers, plugins, or browser/CAPTCHA orchestration are needed.
- **5-crate Rust workspace:** split `src-tauri/` into `transfer-manager` (thin Tauri shell), `mossdl-control-plane`, `mossdl-native-host`, `archive-worker`, and `transfer-core`, dropping unused `staticlib`/`cdylib` targets and trimming dev debuginfo.
- **Rust host-control cutover & unified dev logs:** switched `engine/host_control.py` default mode to `"rust"` (with automatic Python fallback) and unified cross-tier JSONL developer logs (`shell.jsonl` + `engine.jsonl`) with `session_id` / `req_id` / `task_id` correlation and `scripts/dev_logs.py`.

### Explore v2, LambdaRank GBDT & Button Follower
- **36-feature LambdaRank GBDT ranker (Rust & Python):** replaced heuristic-only scoring with a deterministic 36-feature page-relative GBDT ranker embedded directly in `transfer-core` (with `<1e-6` Rust/Python parity), paired with contextual ranking for versioned releases, directory indexes, platform installers, mixed gallery attachments, and sidebar download buttons, while demoting UI/theme chrome, HLS preview streams, and ad/CMP SDK scripts.
- **Unified dynamic resolution state machine & multi-hop chaining:** added `HopSession` for cookie/UA/clearance continuity across hops, any-hop dedicated plugin handoff (`plugin_handoff`), SPA/low-confidence escalation, `include-fragment` hydration, BlueMediaFiles stride decoding, and social/doc/ad shortlink hijack filtering.
- **Unified WAF/waiting detector & 4-channel button crawler:** added `page_state_detector` covering 10+ WAF/bot vendors and countdown/waiting pages (distinguishing passive waiting pages and monetized ad gates from interactive CAPTCHAs), plus Shadow DOM/iframe button clicking, 4-channel download capture, delayed auto-download grace waits, non-main-frame iframe binary rejection (`[FOLLOW_REJECT_IFRAME_BINARY]`), and saved-session verification retry.
- **Mirror & multipart packaging fixes:** improved mirror selection and POST form submission (GoFile token propagation, MegaUp/1Fichier browser handoff, Ryuugames/PixelDrain flows), restored multipart package folders (`linked_parts` metadata), and fixed MEGA single-file `KeyError: 'h'`, MediaFire CDN short-circuiting, clearance UA reuse, and duplicate shortlink rows.

### CAPTCHA Onboarding, Solver Progress & Browser Installer
- **Streamlined CAPTCHA onboarding & controls:** WelcomeWizard now offers automatic CAPTCHA solving on first setup with separate protection switches and selectable browser installs, while Explore respects a persistent `captchaAutoSolveExplore` opt-out.
- **Shared browser startup & live solver progress:** shared solver browser startup across concurrent requests, added per-request `ExploreSolverProgress` and download `stage_detail.solver_step` / `solver_engine` reporting, accelerated browser installer downloads with concurrent filtered ZIP range fetches, and hardened Clearcote launch verification and retry status.

### Native VPN Providers, Quota Failover & Leak Hardening
- **Expanded Tier A native VPN providers:** added native support for **Cloudflare WARP**, **IVPN**, **NordVPN**, **Private Internet Access (PIA)**, **Tailscale**, **Tor**, **CyberGhost**, **IPVanish**, **OVPN** (v4 API keys + entry), **ExpressVPN** (controller, 1-click winget/brew install, headless logout, auto-start on saved location connect, daemon guards, and split-tunnel leak guard), and **Windscribe** 1-conf seed, alongside Mullvad and custom WireGuard `.conf` imports.
- **Quota failover & leak prevention:** propagated quota hits through provider and route failover, applied active routing to media tagging and CyberGhost requests, hardened the Rust WireGuard tunnel (`boringtun`/`smoltcp`), wired live connect/disconnect and System VPN UI with Default VPN selection, added an IP-verified VPN rotation orchestrator, and updated all 15 VPN setup guides with direct links and native login steps.

### Archives, Media, Galleries & 13 New Host Plugins (87 Total)
- **Single-part archive auto-extraction:** added configurable auto-extraction for single-part archives with live extraction status alongside multi-part archive handling.
- **Media preview, tagging & classification:** added a Media preview and options panel, Media settings tab, unified tree picker, `mutagen` audio metadata tagging, `gallery-dl` / RSS & Atom (`feedparser`) / open-directory & S3 resolution in Add Download, audio-only host indexing, deterministic `<artist>/<album>` collection subfolders, and safer CDN/gallery filename normalization.
- **13 new provider plugins (87 total):**
  - *Cloud & directory-aware hosts:* **Filemail**, **Hugging Face**, **SwissTransfer**, **TeraBox**, **TransferNow**, **Workupload**, plus upgraded **OneDrive / SharePoint**.
  - *Mod & release hosts:* **Modrinth** (API v2), **SourceForge**, **ModsFire**, **SimFileShare**, **ShareMods**, **ModsBase**, and **ModsFile**.

### Desktop UI, Localization, Guided Tours & Browser Extension
- **26-language localization (i18n) & localized READMEs:** extracted 100% of desktop UI strings across 26 languages with live language switchers (onboarding, settings, and sidebar), localized system tray menus via IPC, locale-aware formatting, an automated i18n QA gate, and localized READMEs in German, Spanish, French, Japanese, Portuguese (Brazil), and Simplified Chinese.
- **Interactive onboarding & What's New tours:** added a native Rust loopback demo server (`tutorial_demo`) powering interactive onboarding walkthroughs and a v0.4.0 What's New tour.
- **Add Download & UI polish:** unrecognized web pages in Add Download now default to **Open in Explore** (with **Download HTML** alongside it and instant paste handling), added unified file open/reveal actions and a package selection framework, restored delete modal alignment and Explore multifile mirror actions, fixed wizard glass blur checkbox layout, and polished typography, hover states, and theme/glass consistency across all themes.
- **Browser extension (`MossDL Capture`):** satisfied Chrome Web Store permission scanner requirements and added automated store publishing support.

## Signing & Verification
- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS notarization are not configured yet, so SmartScreen/Gatekeeper warnings may appear on first launch.
