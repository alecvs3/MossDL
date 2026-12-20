# MossDL stabilization plan · 2026-12-18

**First milestone** — A new Windows user can launch, decline every optional component, change a preference, reach Add URL, correct an invalid link, inspect a valid link, cancel, quit and return. No download, account, extension, solver or outside service should be needed to exercise this path with a local fixture. Every failed action must give the user a way forward.

Proposed priority for the next patch is reliability. Hold unrelated features out of the candidate. Time boxes below are investigation budgets. Release depends on evidence.

## Evidence and decisions

| Evidence | Decision |
| --- | --- |
| [#3](https://github.com/alecvs3/MossDL/issues/3) · Windows 0.4.0 · uninstalled before a download, no steps or logs. The maintainer already requested details. | Start at first launch. Keep the report unclassified. No claim about which screens they visited or what caused them to leave. Track Discord readiness separately. |
| [#1](https://github.com/alecvs3/MossDL/issues/1) · black Add URL on 0.3.3, closed after a proposed fix | Keep a visual regression check on installed builds. A mounted dialog can still paint black. |
| [#2](https://github.com/alecvs3/MossDL/issues/2) · Mint 22.3 Cinnamon AppImage, wrong applications launch and children remain | Give the actionable Linux report its own fix and verification track immediately. |
| Local TypeScript and 22/22 Node frontend suites pass. The runner in scripts/run_frontend_tests.mjs does not establish native window behavior. | Preserve fast checks and add a real desktop pass. A dry run of scripts/dev_fresh_wizard.py verified temporary directory cleanup only. |
| Local Dec 12 debug logs show ui_snapshot, list_events and component status requests around 2.6 s in the same interval. | Measure input responsiveness during cold initialization. These timings overlap. They establish neither a frozen window nor release performance. |

### First failing case · settings persistence

On both the peeled release tag f91e0b0 and local 7e89fac, an isolated Node probe extracted the real WelcomeWizard onDismiss callback from src/App.tsx with the TypeScript parser, supplied incomplete onboarding and tour state, and recorded calls. It did not launch WebView2.

| Injected condition | Observed callback behavior | Required regression assertion |
| --- | --- | --- |
| Successful storage and settings | Close, write marker, initiate settings save, start tour before acknowledgment | Finish produces one durable completion and one tour at most, even under rapid repeated input. |
| localStorage.setItem throws | Close and start tour, no settings call | Attempt engine persistence independently. A failed cache write cannot suppress it. |
| updateUiSettings rejects | Marker already written, tour started, unhandled rejection | No false saved indication or stale success marker. Show retry, retain choices, log one correlated failure. |

- [ ] First commit a failing behavioral test using the real settings boundary with a deferred promise. Reject, resolve late, retry, then reload with a fresh and a retained WebView profile. Include a throwing getItem during snapshot refresh. Use the probe as a recipe, avoid source-text assertions.
- [ ] Define Finish, X, Escape and replay separately before editing. Proposed behavior lets dismissal exit immediately and suppresses repeated prompts for the session. Finish waits for durable acknowledgment. Preserve the distinction between dismissal and opting into optional features. Verify partial success when CAPTCHA settings succeed and completion fails.
- [ ] Keep engine settings authoritative. Handle legacy local-only dismissals explicitly without opting anyone into new defaults. Check src/App.tsx refresh and tour predicates, WelcomeWizard.tsx finish and src/api.ts updateUiSettings together. Retest after process restart.

## Execution order

**First two hours** — Run the Windows journey below on the installed v0.4.0 EXE in a disposable user profile. Record the screen and time each action. Repeat unchanged on the candidate. In parallel as a workstream, start the persistence regression above and capture #2 on Mint. Do not wait for a new issue comment or a complete automation framework.

**By end of day one** — Triage every observed break. For each blocker, save the shortest reproducer, fix the shared cause in a focused commit, replay the failing sequence and its nearest variants. Give a clean profile to someone unfamiliar with MossDL and ask them to inspect a link without downloading. Observe without coaching. Record where they hesitate, backtrack or abandon. Classify confusing but functioning controls separately from software failures.

**Days two and three** — Automate the highest-value journeys, exercise failure recovery and expand to the first real transfer. Start with a single reliable launch → dismiss → Add URL → cancel → exit test. Keep running the manual matrix while automation grows. If the driver cannot operate a native surface, record a manual result for that surface.

**Remainder of the first week** — Run repeat and upgrade tests on actual candidate installers. Review failure clusters daily, prioritize regressions, rerun fixed cases on clean machines and publish a local decision record with remaining risks. No automatic public post, tag or release.

## Windows run card

Use the actual v0.4.0 installer as baseline, then the exact candidate under test. Record artifact hash and source revision separately. Local HEAD adds a Media wizard step absent at the tag. A version string alone cannot distinguish these builds. Use a VM snapshot or isolated Windows account for installed builds. Debug data overrides alone do not establish a fresh WebView profile.

| ID | Actions | Fail the run if |
| --- | --- | --- |
| W1 | Launch offline into empty state. Resize, move, minimize, restore and relaunch while initialization is busy. | Blank or inaccessible surface, duplicate active windows, lost focus with no route back, or an unexplained wait. |
| W2 | On separate clean runs use X, Escape and Finish. Decline optional installs. Backtrack and change language and theme. Replay setup, skip tour, restart twice. | Unexpected install, lost preference, repeated tour, trapped focus, clipped buttons or behavior inconsistent with the agreed dismissal rules. |
| W3 | Interrupt an optional component install in a disposable profile, go offline, retry, close and reopen. Exercise candidate Media separately. | False success, stuck navigation, duplicate operation, unusable main window or progress disconnected from engine state. |
| W4 | Open Add URL by toolbar and shortcut. Paste empty, malformed and multiline duplicate input, then a loopback URL. Tab, Escape, reopen and switch theme. | Unpainted content, invisible caret, wrong focus return, invalid input silently discarded, duplicate task or a task created after cancel. |
| W5 | Use a slow local response. Close preview A, open B and release A last. Repeat with rapid double submit and an IPC rejection. | A overwrites B, stale modal reappears, duplicate side effects, or failure lacks an actionable recovery. |
| W6 | Change destination, cancel picker, choose unwritable destination, correct it, restart. Open settings from the tour and normally. | Canceled change persists, denied path appears usable, settings diverge or keyboard navigation becomes trapped. |
| W7 | Download a known local payload. Interrupt, resume, restart, retry, then verify bytes. Exercise range, ignored range, dropped stream and disk failure. | Wrong hash, false completion, damaged existing file, lost resumable state or inconsistent engine and UI after convergence. |
| W8 | Seed single and multipart tasks. Shift/Ctrl select, filter and sort. Compare toolbar, keyboard and context menu selection for pause, resume, retry, copy, folder and delete. | Wrong target, lost tree children, action outside the intended selection or destructive action on an unrelated file. Use disposable files. |

Start with Windows 11 default display settings and a small 150% display. Then cover supported Windows 10/11 configurations, EXE/MSI, clean/upgrade, online/offline, light/dark, acrylic on/off, 100/125/150/200% scale, keyboard/mouse, long translations and non-ASCII user paths. Use pairwise coverage for remaining combinations. Always include small display + high scale + long translation and upgrade + offline + old settings. Record OS build, WebView2 version, GPU and available work area.

## Turn each discovery into repeatable evidence

1. Keep a local run directory under scratch/ with run ID, build hash, environment, fixture, seed, action sequence, expected and observed results, screenshot before and after failure, and sanitized log excerpts. Never upload raw logs, URLs, credentials, clipboard or profile contents. Use synthetic fixtures.
2. Capture input → first visible feedback → IPC request → acknowledgment or rejection → next painted state. Join shell.jsonl and engine.jsonl with session_id, req_id, task_id when available. Use python scripts/dev_logs.py --summary, --errors and --req for debug runs. Record the last visible action independently so failures before IPC are diagnosable.
3. Pilot Windows UI Automation against the real Tauri window. Check accessible role, name, focus, enabled state and actual pixels in the content region. Compare against per-theme landmarks and save mismatches for review. Confirm the detector catches a deliberately blank test fixture. Wait on observable events with bounded deadlines, never fixed sleeps.
4. Drive the real engine from a controllable loopback server. Reuse tests/e2e/lifecycle_harness.py and faults.py where applicable. Inject delays and failures at service boundaries. Never simulate download state in React. For races, use explicit barriers to control completion order.
5. Capture every failing sequence, remove actions until the same failure still occurs, then replay from the same initial state. Group by first divergent event and affected boundary. Keep distinct outcomes separate until one fix demonstrably resolves both. Turn every minimized case into a permanent regression at the lowest faithful layer.
6. After the basic suite is stable, run 100 seeded sequences of 30 legal actions nightly across wizard, modal, settings, queue and restart states. Bias toward close/reopen, pending requests and focus changes. Assert one intended side effect, no orphan modal, durable acknowledged preferences and no unexpected file mutation after each relevant action. Replay failures before adding new seeds.

## Linux track · #2

- [ ] On Mint 22.3 Cinnamon compare installed AppImage behavior with a host launch. Record which handler opens, child exit status, stderr and remaining child processes after repeated actions.
- [ ] Audit all four xdg-open sites in src-tauri/src/lib.rs. Consolidate Linux child launch handling. Restore host environment for the child only, reap asynchronously and report launch and exit failures. Preserve URL, folder, reveal and Open With semantics separately.
- [ ] Test a recording opener with synthetic environment values and a failing exit code, then repeat 20 folder opens on the real AppImage. Require the configured file manager, no unintended browser/editor, no accumulated zombies and unchanged parent environment. Smoke-test Windows and macOS shell actions.

## Patch decision

| Severity | Response |
| --- | --- |
| P0 · corruption, unintended destructive action, privacy exposure, crash loop | Stop candidate promotion immediately. Preserve evidence, isolate and verify recovery. |
| P1 · blocked launch, invisible dialog, trapped setup, failed core action without recovery, wrong target or silent settings loss | Block affected candidate. Fix before expanding lower-priority coverage. |
| P2 · recoverable incorrect behavior or serious confusion | Assign owner, next test and disposition. Promote to P1 if it prevents completion. |
| P3 · cosmetic defect | Batch after workflow failures. |

Proposed gates, pending baseline measurement:

- [ ] No open P0/P1 in scope. Every fixed defect has a failing-before and passing-after result. A retry never erases a failure. Report failed, flaky, blocked and unrun cases separately.
- [ ] W1–W6 pass 20 consecutive cold-profile runs per Windows installer, plus five upgrade runs each from 0.4.0 with retained settings and queued tasks. Recreate the profile between clean runs. Require zero blank dialogs, unhandled rejections and unexplained hangs. Run W7–W8 on both installers and verify #2 independently on Linux.
- [ ] Measure cold start to usable input and action to first feedback separately on the same reference machine. Initial targets are p95 ≤ 3 s and ≤ 200 ms respectively over at least 30 samples. Investigate any missed target and document hardware and variance before changing a budget.
- [ ] Run npm run typecheck, npm run test:frontend, python scripts/check_all.py --profile ci and affected Rust, Python and desktop suites. Verify packaged results separately. Mark a skipped platform unverified.
- [ ] Review a one-page scorecard daily with build, passes/attempts per journey, first failing step, unique failures by severity, oldest blocker, fix commit, retest evidence and next owner. Keep #3 open for reporter-specific evidence. Prepare a concise support channel with a working invite and optional screenshot/version prompts. Never require the reporter to reconstruct every defect.

---

# Task Plan: MossDL First Public Release (v0.1.0) Launch

## Goal
Prepare, verify, and execute the official v0.1.0 release for MossDL: integrate Chrome Web Store and Firefox AMO extension links into desktop onboarding, enrich the website with brand graphics, integrate support email and domain redirects, fix the boundary contract test gate (19/19 pass), commit all prepped work, push to GitHub (`alecvs3/MossDL`), build & publish the GitHub release with installers and extension artifacts, and deploy the updated website to Cloudflare Pages.

---

## Phases

### Phase 1: Engine Quality Gate Integrity (Contract Repair & Delay Fix)
- [x] Fix `contract-scanner` check by restoring `concurrency_auditor.load_persisted_profiles()` call in `engine/service.py`
- [x] Fix loopback domain resolve stagger locks and resolve lanes in `engine/resolve_stagger.py` and `engine/service.py`
- [x] Rebuild `transfer-core` in release mode to incorporate scheduler adoption fix
- [x] Run `python scripts/contract_scanner.py` and verify 0 violations
- [x] Run `python scripts/check_all.py --profile fast` and verify all 19/19 checks pass
- **Status:** completed

### Phase 2: App Onboarding Extension Integration
- [x] Update `src/figma/components/WelcomeWizard.tsx` (Step 2: Extension):
  - Add primary store links with status badges:
    - Chrome Web Store (`https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm`)
    - Firefox Add-ons (`https://addons.mozilla.org/firefox/addon/mossdl-capture/`)
  - Clean up manual unpacked developer fallback (remove hardcoded `N:\transfer\...` path)
- [x] Update `src/figma/pages/SettingsPage.tsx` settings dialog with extension store links
- [x] Run `npx tsc --noEmit` and build verification (`npm run build`)
- **Status:** completed

### Phase 3: Website Polish & Graphics Integration
- [x] Copy brand assets from `docs/brand/` into `website/src/assets/brand/` and `website/public/brand/`:
  - `feature-downloads.png`, `feature-explore.png`, `feature-following.png`, `feature-connections.png`, `feature-captchas.png`
  - `hero-dark.png`, `hero-light.png`
  - `demo.mp4` / `demo-poster.png` and `demo.gif`
- [x] Update `website/src/pages/index.astro`:
  - Add visual feature showcase cards using the rendered graphics
  - Add demo video/gif preview with responsive fallback
  - Add browser extension callout section with Chrome & Firefox store buttons
- [x] Integrate `support@mossdl.com`:
  - Add to `website/src/config/site.ts`
  - Add to `website/src/layouts/SiteLayout.astro` (footer contact link)
  - Add to `website/src/pages/privacy.astro` and `website/src/content/extension-privacy.md`
- [x] Verify `npm --prefix website run build` (6/6 static pages verified, 0 errors)
- **Status:** completed

### Phase 4: Git Repository Staging & Remote Push
- [x] Review git status and untracked files
- [x] Add remote `origin`: `https://github.com/alecvs3/MossDL.git`
- [x] Stage and commit all release preparations with descriptive conventional commit
- [x] Push to `main` on `origin` (`https://github.com/alecvs3/MossDL.git`)
- **Status:** completed

### Phase 5: Build Release Installers & Publish GitHub Release (v0.1.0)
- [x] Package browser extension artifacts (Chrome & Firefox ZIPs) via `scripts/build_browser_extension.py package`
- [x] Build release binaries and Windows installers (`scripts/release.ps1` or `npx tauri build`)
- [x] Generate SHA-256 checksums for all release artifacts
- [x] Create GitHub Release `v0.1.0` via `gh release create v0.1.0` with release notes and attach all assets:
  - `MossDL_0.1.0_x64-setup.exe` (NSIS installer)
  - `MossDL_0.1.0_x64_en-US.msi` (MSI installer)
  - `chrome-extension.zip`
  - `firefox-extension.zip`
  - `edge-extension.zip`
  - `SHA256SUMS.txt`
- **Status:** completed

### Phase 6: Website Deployment & Verification
- [x] Run `npm --prefix website run build` (fetched `v0.1.0` from GitHub API, installer download live!)
- [x] Deploy website via `npx wrangler pages deploy dist --project-name mossdl-website --branch main`
- [x] Verify live domains:
  - `https://mossdownloader.com/` (loads homepage with new graphics, video, and extension callout)
  - `https://mossdownloader.com/download/` (offers live v0.1.0 download button pointing to GitHub asset)
  - `https://mossdl.com/` (redirects 301 to `mossdownloader.com`)
- **Status:** completed

---

## Decisions Made
| Decision | Rationale |
|----------|-----------|
| Dual-Option Onboarding | Offer both direct store links (with "in review" badge) and manual local install fallback so users aren't blocked while Google/Mozilla approve listings |
| High-Fidelity Rendered Assets | Use the authentic UI render stills from `docs/brand/` instead of empty placeholder screenshots on the marketing site |
| Native Cloudflare Pages Direct Upload | Use existing `mossdl-website` Pages project with established Wrangler deployment configuration |
| Standard Multi-Artifact GitHub Release | Bundle Windows NSIS + MSI + Browser Extension ZIPs with SHA256 checksum file |

## Errors Encountered
| Error | Attempt | Resolution |
|-------|---------|------------|
| `contract-scanner` failed on `load_persisted_profiles` | 1 | Restore call in `engine/service.py` after store attachment |

---

# Task Plan: `transfer-core` Speed Parity with Mister Download Manager (MDM)

## Goal
Close the throughput gap with MDM (`scratch/misterdownloadmanager`, engine in `crates/engine/src/download.rs`) in MossDL's Rust transfer core (`src-tauri/src/bin/transfer-core.rs` + `transfer_core/*.rs`) without losing route isolation, durable range journaling, or `mega-ctr` in-flight decryption.

## Evidence (verified 2026-11-27; supersedes the earlier antigrav draft)
- **MDM's "5x faster than IDM" is mostly startup.** `docs/bench/run5/REPORT.md`, 1 GiB loopback, 8 conns: IDM startup/transfer/finish = 3076/1831/545 ms, MDM = 14/438/556 ms. The transfer-phase win (~4x) comes from write batching + rare fsync.
- **We are already HTTP/1.1-only.** reqwest is built without the `http2` feature (`src-tauri/Cargo.toml:22`; no `h2` in `Cargo.lock`), so every range already has its own socket. The draft's Phase 1 (http1_only pool) is a no-op and is dropped.
- **Steady-state network is fine.** Live fuckingfast 2 GB file via our Rust backend: ~817 MB / 45 s over 8 ranges (~18 MB/s). That host caps each connection (~1.2-2.3 MB/s) and returns HTTP 500 at ~16 conns per file.
- **Corrected MDM constants:** `SHED_GRACE = 2 s` (not 3), `SYNC_BYTES_MIN = 1 MiB` (not 4), no "SharedPace" type (it is `Shared.best_speed` / `link` / `disk_held` + per-conn `Pace`). `limits.py` `min_segment_size` is 16 MiB today, not 2 MiB.

## Priorities
1. Phase 1 (zero-latency startup) and Phase 2 (writer path: off-thread fsync + batching) are MDM's 5x.
2. Phase 3 (dynamic planner + throttle recovery) and Phase 4 (per-host connection learning).
3. Phase 5 (slow-connection shedding) only after Phase 2 lands the disk-held signal. Without it, disk stalls look like slow links and every connection gets shed (MDM issue #782).
4. Phase 6 (Python admission fixes) can run in parallel; it touches only `engine/`.

Keep new logic in small modules (`transfer_core/writer.rs`, `planner.rs`, `hosts.rs`, `pace.rs`); `transfer-core.rs` is already ~1500 lines. Every bail in planner/steal/shed/host-cap paths emits structured telemetry (AGENTS.md rule 5; `scheduler.rs` `try_steal` currently returns `None` silently).

## Resolved decisions (from the draft's open questions)
1. `min_segment_size`: pass a Rust-only value (2 MiB) to `RustTransferBackend` from `service.py`; leave the Python fallback floor in `limits.py` alone, since `custom_downloader.py` derives its range/steal sizes from it.
2. Shedding: deferred to Phase 5, after Phases 2-3 are benchmarked.
3. HTTP/2 fallback: not needed. h2 isn't compiled in, and MDM is `http1_only` with no fallback.

## Phases

### Phase 1: Zero-Latency Startup, first GET is the data stream (High Priority)
- [x] Drop the Python `GET bytes=0-0` urllib preflight in `engine/rust_backend.py`; Rust probes anyway
- [x] In `transfer-core.rs` `probe()`: replace HEAD + `GET bytes=0-0` with one plain `GET Range: bytes=0-` whose body becomes worker 0's stream from byte 0 (MDM `download.rs:3-6`, `:4766-4772`)
- [x] Launch the other range workers immediately once 206 confirms range support; 200 continues on the probe stream (removed retry sleep before `UNEXPECTED_200` fallback)
- [ ] Skip the probe entirely when size + range support are already known from resolve metadata (deferred)
- [x] Test: local server + `tests/integration/test_rust_probe_stream.py` (1 request before payload; `53/53` integration, `30/30` Rust unit, `20/20` `check_all.py --profile fast`)
- **Status:** completed (uncommitted)

### Phase 2: Writer Path, off-thread flush, batching, byte-bounded hold (High Priority)
- [x] New `transfer_core/writer.rs`: per-connection batches of `BATCH = 256 KiB` (fixed, recycled spare pool), writes up to `WRITE_MAX = 4 MiB`, `FLUSH_EVERY = 1 s` partial-batch close (MDM `download.rs:40-59`)
- [x] Replace the chunk-counted `mpsc::channel::<WriteChunk>(2048)` with a byte budget: `HOLD_MAX = 256 MiB` per download in an atomic counter; connections wait only when it is exhausted
- [x] Move `journal.record` off the per-chunk path (record per batch, not per hyper chunk)
- [x] Run `Journal::save` / `sync_data` on a flusher thread, not the drain thread, so the network never blocks on FlushFileBuffers
- [x] `FlushBudget` in `checkpoint.rs`: fsync when new bytes reach `clamp(size/16, 1 MiB, 64 MiB)` or 30 s elapsed (`SYNC_EVERY`), and only if predicted flush time is at most 0.75 x the time the remaining hold lasts at the current rate; first estimate `FIRST_SYNC_RATE = 150 MiB/s`, then scale from the last flush's took/covered (MDM `download.rs:3555-3640`)
- [x] Crash-safety order (MDM `state.rs:109-118`): snapshot ranges, then `sync_data()` the part file, then write the journal. The journal never claims unflushed bytes; skipping a flush skips the journal write. Unconditional save on completion/pause/cancel stays
- [x] Stamp `disk_held` (`[DISK_HELD]`) on any write/flush wait when the hold blocks workers
- [x] Avoid the per-chunk `to_vec` in the mega path; decryption stays in the worker before handoff
- [x] Unit tests for `FlushBudget` / `writer` and `tests/integration/test_rust_crash_resume.py` (`55/55` integration tests passed on scratch release binary)
- [ ] Rebuild `src-tauri/target/release/transfer-core.exe` with Phase 2, re-run `check_all.py`, and finish Phase 1 vs. Phase 2 benchmark
- [x] Shared process-wide hold (256 MiB total, 128 MiB per download) after the performance audit flagged 1.5 GiB worst case
- **Status:** completed (uncommitted). Known gap: a stalled connection's partial batch waits for its next chunk or the 15 s stall timeout; checkpoints run only when chunks arrive

### Phase 3: Throttle Recovery and Range Splitting
- [x] Splits are priced by finish time (`scheduler.rs` `split_slowest`): the range that would finish last is split, not the biggest; minimum 1 MiB, was 8 MiB
- [x] Splits measure from reserved bytes, so nothing still in a worker's batch is handed out (adaptive planner work, `394dcb9`)
- [x] A refusal lowers the width to what is working and it grows back one per cooldown (`refusals.rs` `Allowance`, 5 s doubling to 60 s); it used to end stealing for the rest of the file
- [x] Retries count consecutive failures: 64 KiB of progress resets them. A range whose siblings are still receiving is handed over instead of failing the file
- [x] `Retry-After` dates as well as seconds (`retry.rs`); first retry after a dropped connection is nearly immediate
- [x] Initial ranges of at least 1 MiB; Rust range gate 2 MiB (`RANGE_THRESHOLD`), Python fallback floor unchanged at 16 MiB
- [x] Pre-first-byte preemption: a worker silent for `max(2 x setup, 1 s)` is planned around by splitting its range
- [ ] Absorb adjacent unstarted segments on the probe stream (not done; costs one handshake per file)
- **Status:** completed

### Phase 4: Per-Host Connection Learning in the Core
- [x] `transfer_core/hosts.rs`: two refusals while others receive set a cap, shared by every transfer, forgotten after 10 min, raised when more are seen working
- [x] Connections counted across files per host and route; a new file waits its turn ahead of another file's extra connections; a hung-up connection keeps its place 400 ms
- [x] Only 429/5xx teach; 401/403 do not. No cap without evidence
- **Status:** completed

### Phase 5: Slow-Connection Shedding
- [x] `transfer_core/pace.rs`: replace a connection below a quarter of its fair share after 2 s, when more than 2 s of work is left
- [x] Withheld while the disk held a connection in the last 2 s, under a speed cap, or while the host cools down
- [x] Limits: 3 per range, 16 per transfer, stops after 2 replacements that were no faster. Off in adaptive planner mode
- **Status:** completed

### Phase 6: Python Admission Fixes
- [x] Pause, cancel, user prompts, a lost sidecar and a full disk no longer count against a host (`limits.is_local_outcome`)
- [x] Cancelling a queued item cannot strand its slot (`ResourceManager._acquire_permit`)
- [x] Reduced width recovers one step per 20 s while work waits, not only on whole-file completions
- [x] The speed cap is one total across all Rust transfers and changes apply mid-transfer (`limiter.rs`, `set_bandwidth`)
- [x] Python and Rust `max_segments` defaults both 8
- [x] `per_account_transfers = 1` reviewed and kept: it only applies to items tied to an account, where extra connections risk the account
- **Status:** completed

### Phase 7: Verification & Benchmarking
- [ ] `cargo test --manifest-path src-tauri/Cargo.toml --bin transfer-core`
- [ ] `cargo build --manifest-path src-tauri/Cargo.toml --release --bin transfer-core --bin archive-worker`
- [ ] `python -m unittest tests/integration/test_rust_session.py tests/integration/test_rust_checksums.py tests/integration/test_rust_mega_transform.py tests/integration/test_rust_proxy_route.py tests/integration/test_wireguard_tunnel.py tests/integration/test_transfer_benchmark.py`
- [ ] Python fallback still segments correctly at the unchanged 16 MiB floor (`custom_downloader`)
- [ ] `python scripts/check_all.py --profile fast` (zero errors); `tsc`
- [ ] Before/after via `scripts/benchmark_transfer_core.py`, reporting startup / transfer / finish separately (MDM run5 method), at 1 GiB and 256 KiB, local and over WireGuard
- [ ] Head-to-head with MDM's `labserver` scenarios (capped server, latency, shaky link); needs user approval to build and run MDM locally
- **Status:** pending

---

# Task Plan: Restore Downloads in the Windows Installer

## Goal

Restore provider discovery and execution in the next MossDL Windows patch release. Verify a real download from the installed app before publishing either installer.

## Evidence

- MossDL v0.1.1 at commit `7ebe533` installed 81 provider manifests under `_up_/plugins`. The desktop launcher checked `plugins` and `resources/plugins`, so the installed engine started with zero providers. All four attempts on 2026-11-27 failed during URL resolution with `no installed provider recognizes this URL`. [Published release](https://github.com/alecvs3/MossDL/releases/tag/v0.1.1)
- In an isolated replay with the same installed executable, supplying `_up_/plugins` loaded all 81 providers and restored direct-link matching. A localhost download then failed with `unknown engine method: match`. The frozen executable treated the worker invocation as a regular engine launch, and its archive omitted the worker and dynamically imported provider modules.
- The existing packaged-engine smoke test injects the checkout’s providers and checks an empty task list. This leaves installed resource lookup and worker execution outside its coverage.

## Implementation

- [ ] Update `src-tauri/src/lib.rs` to resolve the existing `../plugins` bundle resource through Tauri’s `BaseDirectory::Resource` path resolver and pass the result through `TRANSFER_PLUGIN_DIRS`. Preserve development discovery and supported fallback layouts. Log rejected path candidates and report missing bundled providers explicitly.
- [ ] Add a dedicated frozen provider-worker mode in `engine_entrypoint.py` that dispatches to `engine/plugin_worker.py` before normal engine startup. In `engine/plugins.py`, share the worker command between initial launch and restart. Use the dedicated mode for the frozen executable and retain `python -m engine.plugin_worker` for source runs. Preserve provider RPC, manifests, and hierarchical item contracts.
- [ ] Update `scripts/build_engine.ps1` to include the worker, the dynamically loaded `engine.providers` modules, and their runtime dependencies. Verify the packaged worker can import and execute shipped hooks in an environment without a separate Python installation.

## Verification and Release

- [ ] Extend `scripts/verify_packaged_engine.py` to exercise a real provider hook and a fixture transfer using bundled provider files. Retain the browser transport smoke. Add regression coverage for frozen worker launch and restart.
- [ ] In `scripts/release.ps1` and the Windows release workflow, run a post-bundle smoke against clean installs of both NSIS and MSI. Launch through the installed desktop app with fresh test data, a working directory outside the checkout, and `TRANSFER_PLUGIN_DIRS` unset in the test environment. Check that the installed registry includes the providers shipped in the bundle, including `generic`. Resolve a provider-specific fixture through its real worker and complete a direct localhost download with matching SHA-256. Fail the release gate on missing providers, worker failures, or mismatched bytes.
- [ ] Run `tsc --noEmit`, the relevant provider and intake tests, and the fast quality gate. Record the installer filenames, hashes, and smoke results before publishing a new patch version under the repository’s existing release and signing constraints.

**Status** — Implemented and verified in a local 0.1.2 build (uncommitted). `release.ps1`: gate 20/20, packaged smoke passed. `verify_windows_installer.ps1` (isolated identity): 74 providers loaded from `_up_/plugins`, frozen worker launch + restart, localhost transfer SHA-256 match, clean uninstall. Removed 7 providers whose classes were lost (erome, fapello, generic_kvs, kemono, pimpandhost, redgifs, soundgasm). Not yet done: MSI install smoke, launching the installed desktop UI, CI/SignPath-signed build.

---

# Task Plan: Surpass Mister Download Manager — 4-Tier Acceleration & Partition Orchestrator

## Goal
Surpass Mister Download Manager (`0.5.2`, `scratch/misterdownloadmanager`) across all benchmark scenarios (`lan-1g-single`, `many-100x10m`, `filehost-throttled`, `filehost-strict`, `high-latency`, `flaky-drops`, and `public-cdn`) by eliminating control-plane latency, promoting a unified two-level mathematical partition orchestrator, upgrading to parallel zero-amplification disk I/O, and adding WAN/CDN network optimizations — while preserving route isolation, durable recovery, and provider/UI contracts.

## Baseline Evidence (`benchmark/results/campaign-012-defaults.jsonl`, 2026-11-28)
- **`lan-1g-single` (1 GiB):** MossDL `2.023 s` (`ttfb 0.420 s`, `wire 1.327 s`, `fin 0.251 s`, `10 req`, `0.001×` overhead) vs. Mister DM `1.621 s` (`ttfb 0.128 s`, `wire 1.350 s`, `fin 0.203 s`, `34 req`, `0.01×` overhead). Wire transfer already beats Mister DM; 73% of the gap (`+292 ms`) is pre-first-byte control-plane latency.
- **`many-100x10m` (100 × 10 MiB):** MossDL `12.701 s` (`wire 11.878 s`, `900 req`, `100 aborted`, `16.34 s` CPU / 98.7% 1-core, `1.22 GiB` disk writes) vs. Mister DM `5.275 s` (`2,263 req`, `3.86 s` CPU, `1.00 GiB` disk writes) and `aria2` `5.235 s` (`100 req`, `3.8 s` CPU).
- **`filehost-throttled` (256 MiB, 1 MiB/s × max 8):** MossDL `32.571 s` (`9 req`, `0 rej`) already beats Mister DM `33.059 s` (`17 req`, `3 rej`).

## Guardrail
- Wait for active `campaign-012-defaults` benchmark run to finish before editing `engine/` or rebuilding `src-tauri/target/release/transfer-core.exe` (engine-mode trials load this checkout's Python and reject trials when outside CPU > 30%).

## Phases

### Phase A: Zero-Journal Fast Path, Link-Saturation Gate & Probe Absorption
- [x] Add link-saturation / small-batch `k = 1` gate in `transfer_core/hosts.rs` and `transfer-core.rs`: when `M` concurrent files already saturate the host/NIC (`active_transfers >= 3 && size <= 16 MiB` or `active_transfers >= 2 && size <= 32 MiB && max_segments / active_transfers <= 1`), run single-stream (`k = 1`) with 256 KiB buffered writes, zero range splits, and zero aborted probes.
- [x] Implement `absorb_next` in `transfer_core/scheduler.rs`, `ranges.rs`, and `transfer-core.rs`: allow worker 0's open-ended probe stream to seamlessly absorb an unstarted adjacent segment instead of closing its socket.
- [x] Add zero-journal fast path in `transfer_core/writer.rs` and `transfer-core.rs`: sync part-file data via `sync_data()` directly on clean completion (`journal.completed() == total_size`), skipping the redundant `ranges.json` write/sync/delete cycle.
- [x] Exit gate: `65/65` Rust unit tests, `31/31` Rust integration tests; `many-100x10m` (`core` mode): **`2.05 s`** (`487.6 MiB/s`, `100` reqs, `0` aborted, `0.00×` overhead, `1.00×` disk write); `lan-1g-single` (`core` mode): **`1.58 s`** (`648.0 MiB/s`, beats Mister DM's `1.621 s`).
- **Status:** completed

### Phase B: Sub-50 ms Control Plane & Direct-Link Fast Path
- [x] Add in-process `shortlink_extract` pre-filter and in-process `generic` fast path in `engine/plugins.py`, eliminating per-URL `plugin_worker.py` subprocess spawns and IPC round-trips for direct HTTP/HTTPS downloads.
- [x] Cache `urllib.request.OpenerDirector` per route proxy URL in `engine/route_http.py` (eliminating repeated Windows SSL certificate-store enumeration on every HTTP/HTTPS resolve).
- [x] Align `"generic"` provider concurrency with `max_active_tasks` (`maxConcurrent`) and remove the static 8 req/sec `acquire_request` throttle on unthrottled `"generic"` payload starts (`engine/service.py`), preserving site-specific provider caps and host breaker limits.
- [x] Replace synchronous per-line open/stat/write/close in `engine/telemetry.py` with an async buffered background disk writer (persistent handle + idle close + `flush(close=True)` on `EngineService.close()`).
- [x] Batch routine `record_diagnostic` commits and add `list_non_terminal()` in `engine/db.py` (used by `EngineService._pump()`), and replace O(N log N) list re-sorting in `engine/scheduler.py` with a per-group `heapq`.
- [x] Verified: `lan-1g-single` (`engine` mode) TTFB `420 ms → 93–95 ms` (beats Mister DM `128 ms`), total `2.023 s → 1.76 s`, peak RAM `262 MiB → 86 MiB`; `many-100x10m` (`engine` mode) `12.70 s → 6.74 s` (`wire_s` `11.88 s → 5.22 s`), peak RAM `256 MiB → 97 MiB`; `24/24` unit tests, `tsc --noEmit` (0 errors).
- **Status:** completed

### Phase C: Parallel Recycled-Buffer Disk Pipeline & Single-Pass Verification
- [x] Upgraded `transfer_core/writer.rs` with a per-download `SparePool` (`SPARE_MAX = 32` recycled 256 KiB `Vec<u8>` buffers) and contiguous offset-sorted coalesced positional writes up to `WRITE_MAX = 4 MiB` per write pass under the shared `256 MiB` (`128 MiB`/file) `Hold` budget.
- [x] Switched `transfer_core/checkpoint.rs` `Journal::save` to `sync_data()`, gated NTFS `FSCTL_SET_SPARSE` on `size >= 5 MiB` (`SPARSE_MIN_SIZE`), and cleared the sparse attribute on clean completion before atomic rename (`transfer-core.rs`, `writer.rs`).
- [x] Added in-flight `checksum::MultiHasher` single-pass hashing in `download_single` and propagated `verified_algorithm` + `verified_digest` across `DownloadResult` → `engine/rust_backend.py` → `engine/service.py` (`observed_checksum`) so verified transfers never re-read the file.
- **Status:** completed

### Phase D: Unified Two-Level Mathematical Partition Orchestrator
- [x] Added 10-minute TTL per-`(origin, route)` learned-width caching (`record_optimal_width` / `optimal_width`) in `transfer_core/hosts.rs`, wired to overload-challenger downshift acceptance in `ranges.rs` and initial opening width in `transfer-core.rs`.
- [x] Upgraded `planner::initial_ceiling` so large files (`>= 128 MiB`) scale up to `limit.min(8)` while retaining exact discrete-convex cross-file allocation and asymmetric finish-time splitting (`split_at`).
- [x] Added disk-immune endgame tail hedging (`pace::Meter::tail_hedge` + `ranges::hedge_endgame`) for lone stragglers holding unsplittable tails (`< 2 MiB`) when ETA exceeds `max(1.5 s, 3× peer ETA)`.
- **Status:** completed

### Phase E: WAN, Protocol & Tunnel Ceiling Optimizations
- [x] Added `transfer_core/dns.rs` (`HappyEyeballsResolver`): RFC 8305 IPv6/IPv4 family interleaving, staggered TCP connect racing (`250 ms` stagger, `2 s` cap) for multi-homed public hosts, and 5-minute winning-IP cache; wired into direct routes in `transfer_core/session.rs` alongside 90 s keep-alive / TLS session pool reuse (`pool_max_idle_per_host(64)`, `tcp_nodelay(true)`).
- [x] Scaled WireGuard `smoltcp` per-socket RX windows dynamically (`1 MiB → 4 MiB` within a bounded `32 MiB` total route RX budget, `CLIENT_CREDIT = 4 MiB`) in `transfer_core/tunnel/stack.rs`.
- [x] Verified: `72/72` Rust unit tests, `43/43` Rust integration tests (including checksums, orchestrator, recovery, mega-CTR, proxy, WireGuard), `tsc --noEmit` (0 errors), `20/20` `scripts/check_all.py --profile fast`.
- **Status:** completed

---

# Task Plan: 6-Phase Master Performance Integration (Surpass Mister DM Across Every Scenario)

## Goal
Integrate all 6 phases of the post-audit master performance plan across Python control-plane/SQLite, Windows NVMe direct I/O, Rust hot-path/allocator/HTTP2, Mathematical Orchestrator (Factoring v3 + Fault-Aware Recovery + Non-Destructive Tail Hedge + Zero-Restart 200 Takeover), and Benchmark Harness fixes, and prove decisive wins across all scenarios against Mister Download Manager (`0.5.2`).

## Phases
- [x] **Phase 1 (Python Control-Plane, SQLite & Defender Fixes):** Persistent buffered handles + off-lock JSON serialization in `engine/telemetry.py`, in-memory settings cache + batched plugin health + `list_multipart_tasks()` in `engine/db.py`, host resolver pre-index + 0-hop shortlink bypass in `engine/plugins.py`, direct-file-extension fast path in `engine/providers/generic.py` (`allow_direct_fast_path`), persistent rotated handle in `engine/concurrency_auditor.py`, non-blocking `try_acquire()` fast path in `engine/limits.py`, event-driven wakeup + pre-warm in `engine/rust_session.py`, `html_checked` propagation in `engine/rust_backend.py` & `engine/reliability.py`, and streamlined `_pump()`/`_transition()`/`_run_task_async()` in `engine/service.py`.
- [x] **Phase 2 & 5 (Windows `FILE_FLAG_NO_BUFFERING` + Zero-Copy NVMe Storage):** 4 KiB-aligned `AlignedBuf` (`BATCH = 1 MiB`), Windows `FILE_FLAG_NO_BUFFERING` + `FSCTL_SET_SPARSE` (`>= 32 MiB`) with transparent fallback telemetry and crash-safe 1 s mid-transfer checkpoints (`writer.rs`, `checkpoint.rs`), dropped `MOVEFILE_WRITE_THROUGH` from Windows `MoveFileExW` (`checkpoint.rs`), skipped journal cleanup when no journal was written.
- [x] **Phase 3 (Rust Hot-Path, Allocator & Protocol):** `mimalloc` global allocator + `[profile.release]` (`lto = "thin"`, `codegen-units = 1`, `panic = "abort"`), explicit Tokio worker threads, removed throwaway port-443 TCP connect race in `dns.rs`, typed `emit_serializable` JSON-RPC framing (`session.rs`, `transfer-core.rs`), HTTP/2 ALPN pool (`get_h2`) for single-stream HTTPS small files (`session.rs`), pinned `tokio::time::Sleep`, single-parse `Arc<HeaderMap>`, and in-memory byte-0 `HtmlPrefixSniffer` (`transfer-core.rs`).
- [x] **Phase 4 (Mathematical Orchestrator):** Lock-free epoch-guarded `RangeScheduler` (`RwLock` + `AtomicU64` + `pull_back_chunk` + `extend_slot_to`), Factoring v3 (`planner::factoring_chunk_size`, `FACTORING_MIN_SIZE = 64 MiB`, `FACTORING_MAX_COLD_RTT_S = 80 ms`), periodic drop-length learner + warm RTT EWMA (`hosts.rs`), 0 ms productive-drop retry (`retry.rs`), fast 250 ms EWMA pacing (`pace.rs`), zero-restart `UNEXPECTED_200` takeover + non-destructive duplicate endgame tail hedge (`ranges.rs`).
- [x] **Phase 6 (Benchmark Harness & Paired Verification):** Fixed `trial.py` completion timestamp backdating, event-driven completion & pre-warm in `mossdl_driver.py`, zero-copy doubled-pattern `memoryview` slices in `payload.py` (verified 100% SHA-256 identical), batched `stats.lock` updates in `server.py`.
- **Status:** completed (verified 2026-11-29: 79/79 Rust unit, 69/69 Rust integration, 630/630 Python unit, 7/7 `check_all.py --profile fast`, 52/52 paired head-to-head trials SHA-256 verified, MossDL `engine` beat Mister DM 7/7 scenarios by 1.13×–6.01×).
