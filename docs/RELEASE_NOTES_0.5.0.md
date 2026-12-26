# MossDL v0.5.0

MossDL 0.5.0 is a major release focused on smarter page exploration, faster low-memory browser automation, resilient multi-mirror handoffs, and rock-solid transfer reliability.

## Highlights

- **Explore V7 ranking & navigation engine:** ships the 84-feature + ISAB v3 Rust ranker with O(N) sibling-tree card mining, anti-loop guards, current-version and current-OS/architecture prioritization, and dead-link detection.
- **Pure-Rust Stealth CDP driver (`mossdl-stealth-cdp`):** replaces heavy browser-driver overhead for Clearcote rendering, cutting roughly 123 MB of RAM and 420 ms of cold-start latency, with warm-tab reuse, link-stability waits, and 30-second idle reaping.
- **Broader web-page & button extraction:** handles Shadow DOM controls, nested iframes, EULA modals, HTMX (`hx-get`/`hx-post`), JS-driven/void anchors (`javascript:void(0)` / `#`), clickable non-`<button>` controls, advert redirects, locked link sections, and Anubis proof-of-work redirects.
- **Unified collections & multi-mirror failover:** groups albums, series, playlists, galleries, and multi-part archives into collapsible packages; recognizes links already in Downloads; offers alternate hosts when a mirror stalls or hits a quota; and automatically fails over unstarted sibling parts across mirrors.
- **New providers & in-app CAPTCHA checks:** adds AkiraBox and Turbobit/Hitfile support, a shared XFileSharing Pro template for generic hosters, updated FileDitch checks, in-app solving for site-specific image checks, and immediate `5xx` server-down detection so down hosts fail cleanly instead of looping solvers.
- **Transfer-core & storage reliability:** decodes unexpected gzip responses safely, enforces `Accept-Encoding: identity` on Range requests, self-heals corrupt/416 `.part` files, preserves ephemeral cookies/referers across refreshes, hardens SQLite WAL startup/shutdown, prevents orphan helper races on abrupt termination, and cleans up managed solvers/media tools on uninstall.
- **Explore, mirror & archive polish:** keeps multi-mirror presses working on Patchright 1.64+, follows numbered `Part N` links on file hosts inside dialogs, keeps unrelated articles on Linux below actual downloads, prefers primary format links over `#2`/mirror ties, unwraps openly embedded `ouo.io/qs/` targets, retries HTTP with clearance cookies if a solver returns no HTML, handles DataNodes maintenance-mode 503 responses cleanly, and restores WinRAR deduplication link entries consistently across platforms.
- **Faster release pipeline & diagnostics:** restructures the release workflow into a fast-failing parallel DAG with preflight version/lockfile/CI gates, single-build web & extension bundling, and concurrent PyInstaller + Rust helper compilation; expands `dev_logs` with failure cards, HTML timelines, leak audits, and Explore outcome scorecards.

## Signing and verification

Release assets include `SHA256SUMS.txt` and signed Windows updater artifacts. Windows Authenticode and macOS notarization are pending, so operating-system warnings may appear on first launch.
