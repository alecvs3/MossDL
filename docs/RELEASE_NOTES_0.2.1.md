# MossDL v0.2.1

## Fixes & Polish

- **No flashing console windows on Windows:** Applied `CREATE_NO_WINDOW` across the Tauri desktop shell (engine startup, browser lifecycle helper, Python check, winget launcher) and every Python engine subprocess (`transfer-core`, plugin workers, helper sidecars, archive extraction, media pipeline, and darknet solver).
- **Live progress & accurate average speed:** UI snapshots now overlay live in-memory progress between 2-second SQLite checkpoints and report the true cumulative session average speed, clearing transient telemetry cleanly on pause, requeue, and completion. Removed duplicate 250 ms progress reporting from the disk writer thread.
- **Faster progressive media downloads:** Progressive media URLs resolved with a direct URL (without segmented HLS/DASH plans) now route through the native Rust `transfer-core` instead of the Python fallback backend.
- **Smarter endgame tail hedging & pacing:** Tail hedging now picks the active unhedged worker with the longest projected remaining time (`remaining_bytes / rate`), improving tail-straggler recovery on uneven links.

## Release & Verification

- **Optional VirusTotal submission in CI:** Release builds can automatically submit `.exe` and `.msi` installers to VirusTotal v3 when `VIRUSTOTAL_API_KEY` is configured, posting direct scan links in the workflow summary.
- **Signing:** Installers are signed for in-app update verification. Windows Authenticode signing is not configured yet, so SmartScreen may show a warning.
