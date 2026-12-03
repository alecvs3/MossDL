# MossDL v0.3.3

## Highlights

### Downloads, DataNodes & Reliability
- **DataNodes link-grabbing & CAPTCHA hardening:** fixed the poisoned 5-minute continuation loop where empty Turnstile tokens were re-posted after a sibling clearance wake-up, recognized DataNodes' 90-byte `"robot check"` JSON rejection so spent continuations re-solve cleanly, fixed RFC 6265 `Set-Cookie` attribute pollution, and isolated legacy cookie jars per file code.
- **No more multi-minute dead-air stalls:** replaced the 300–900 s host-pressure freeze floor with bounded `5–90 s` backoff honoring `Retry-After` verbatim, prevented pre-admission waits from triggering false stall kills, removed the 120 s multipart preflight deadlock, capped pump dispatch bursts, and added per-host CAPTCHA bulkhead isolation.
- **Single-instance database lock & crash recovery:** added an OS-level exclusive lock on `downloads.sqlite3` plus startup cleanup of stale leases and stuck `needs_user` flags.
- **Concrete Stop/Pause & Permanent Delete:** Stop now concretely pauses whole multi-part packages (including in `NowPlayingBar` and Pause All), blocking stale background workers from un-pausing them; Delete defaults to removing files from disk and purges Rust `transfer-core` checkpoint caches (`.part.ranges.json`, `.ranges.json`, `.meta`), partial files, SQLite cache rows (`resolution_cache`, `captcha_challenges`, `event_outbox`), and in-memory state.
- **Rust orchestrator & host-control migration (`general.hostControl`):** built the Rust control-plane orchestrator in `transfer-core` (single-canary circuit breaker, GCRA link-grab pacer, Gradient2/marginal-goodput width controller with idle-limit guard, and multipart package gates) behind `python` / `shadow` (default) / `rust`.

### Explore & Button Following
- **Rust structural ranker & per-hoster grouping:** Explore separates multi-hoster mirrors into per-hoster subfolders under each release, stars only the single best core mirror, collapses `Optional & Language Packs` separately, and filters `<aside>` sidebar thumbnails out of Detected Downloads.
- **JS download buttons & exact button following:** script-driven `<button>` download triggers (no `href`) score as real candidates instead of stalling at 25%; social/community links (`Follow us on TikTok`, Discord, etc.) no longer receive the `+40` storage-hoster bonus; double-clicking a button passes its DOM identity straight to `button_follower` so Step 1 clicks the exact button you chose, and follower errors surface as retryable warnings instead of `"is the final item"`.
- **Adblock & crawl hygiene:** deduplicated concurrent/back-to-back crawls of the same URL, auto-reloaded adblock on `"not loaded"` startup races, and rate-limited `[ADBLOCK_UNAVAILABLE]` warnings.

### Archive Extraction & Desktop UI
- **Extraction failure & progress visibility:** added `archive_failed` and `archive_needs_user` stages with exact disk-space diagnostics (`ARCHIVE_NO_SPACE` on the output drive), live bytes-written progress (`Extracting (12.0 GB so far)`), a 10-minute stall watchdog (replacing the hardcoded 1-hour timeout), and one-click **Retry extraction** / **Extract to another folder…**.
- **Windowed tables & daylight theme:** restored render-time `fitLayout()` so every table fits the default `1180×780` window with zero horizontal scrollbars (even with saved maximized widths), fixed `[data-pin-end]` overlay tinting on glass/dark rows, and fixed daylight-theme `.selected` row highlights.
- **Deferred queue wait reasons & package actions:** replaced generic `"Starting"` badges with live wait reasons and countdowns (e.g. `datanodes.to cooling down (42s)`), added `"Retry failed parts (K)"` across package headers/menus/batch bar, and made `Ctrl+N` / `Ctrl+O` default plain web pages to **Download HTML** (with **Open in Explore** beside it) without blocking on a background crawl.

### Browser Extension (`MossDL Capture` v0.3.3) & Native Host
- **Pure-Rust native host registration:** desktop app registers `ai.transfer.manager.browser` natively across Chrome, Edge, Brave, Chromium, Vivaldi, Opera, and Firefox on startup, with a **"Repair browser connection"** button in Settings/Onboarding.
- **Extension hardening & shared site logins:** hardened `mossdl-native-host` (no ghost Python spawns, clean `engine_offline` reporting), fixed Firefox MV3 detection/permissions, added `storage.session` stream persistence, Shadow DOM media pill, `blob:` tab capture, and keyring-backed **"Share this site's login"**.

## Signing & Verification
- Installers are signed for in-app update verification (`SHA256SUMS.txt` included). Windows Authenticode and macOS notarization are not configured yet, so SmartScreen/Gatekeeper warnings may appear on first launch.
