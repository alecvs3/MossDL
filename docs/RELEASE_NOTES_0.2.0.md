# MossDL v0.2.0

## High-Throughput Transfer Engine

- **Bi-Directional Factoring orchestrator:** Worker 0 streams forward on the opening probe response while sibling workers pull decaying, 4 KiB-aligned self-terminating chunks from the end of the file, meeting in the middle with at most one connection abort and near-zero wire overhead. High-latency links automatically use a single equal wave to avoid extra RTT penalties.
- **Fault-aware drop recovery & zero-restart fallbacks:** Hosts that drop connections periodically are detected automatically and capped just below their drop ceiling on keep-alive sockets, with zero-delay productive-drop retries, non-destructive duplicate endgame tail hedging, and zero-restart single-stream takeover when a server ignores `Range` headers.
- **Direct NVMe storage pipeline on Windows:** Large segmented transfers (`>= 32 MiB`) write 1 MiB 4 KiB-aligned batches with `FILE_FLAG_NO_BUFFERING` + `FSCTL_SET_SPARSE` (transparent fallback to buffered I/O if unsupported), eliminating Windows cache-manager stalls while preserving crash-safe mid-transfer checkpoints.
- **Allocator, protocol & control-plane speedups:** Switched `transfer-core` to `mimalloc` with release thin LTO, lock-free epoch-guarded range scheduling, HTTP/2 multiplexing for small concurrent HTTPS files, in-memory byte-0 HTML error sniffing (avoiding extra post-download antivirus file reopens), pre-warmed `transfer-core` startup, direct-file-extension fast path skipping redundant Python `HEAD` probes, and batched SQLite/telemetry writes.

## Search

- **Explore:** a search box beside the address bar, above the filters. It matches names, addresses, sites, types and tags on files, links and pages, and takes filters such as `type:video`, `size:>500mb`, `host:`, `is:queued` and `-word`.
- **Settings:** search every setting, shortcut, theme and plugin. Results open the row, and simple settings can be switched in place.

## Downloads List & System Tray

- Columns fit the window. Widths saved in a large window no longer push columns off the edge of a smaller one, and less important columns drop out when the window is very narrow.
- The tray shows the app icon instead of an empty slot, with new items to add a download, pause all, resume all, open the download folder, and jump to Explore, History or Settings.

## Fixes

- A right-click opens one menu, at the pointer. Explore could show two, and menus opened out of place when the interface was scaled.
- Open menus keep keyboard focus while downloads update.
- The Delete key asks before removing downloads. It could remove them before the question appeared. Enter on Cancel now cancels.
- Shortcuts no longer act on the list behind an open dialog.
- Text fields have the normal cut, copy and paste menu.
- Ticking a group in a filtered Explore list takes only the files shown.
- The Timeout setting shows and saves the right value, and settings with an unlisted value no longer display a different one.
- "Don't ask me again" when clearing finished downloads can be turned back on in Settings.

## Signing & Verification

Installers are signed for in-app update verification. Windows Authenticode signing is not configured yet, so SmartScreen may show a warning. You can verify downloads against `SHA256SUMS.txt` and inspect the VirusTotal reports:

- `MossDL_0.2.0_x64-setup.exe` — SHA-256 `b550b0b30e871af943dbce845b86186927b48274fa61444fec15606e321a5ced` ([VirusTotal](https://www.virustotal.com/gui/file/b550b0b30e871af943dbce845b86186927b48274fa61444fec15606e321a5ced))
- `MossDL_0.2.0_x64_en-US.msi` — SHA-256 `1e2ab3c1d5487b823592b18a99704579e27594066474bedb279089482d5d6fe1` ([VirusTotal](https://www.virustotal.com/gui/file/1e2ab3c1d5487b823592b18a99704579e27594066474bedb279089482d5d6fe1))
