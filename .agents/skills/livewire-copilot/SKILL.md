---
name: livewire-copilot
description: >-
  Orchestrate live MossDL debugging, performance profiling, and multi-agent bug
  triage using LiveWire (scripts/livewire/watch.py and scripts/livewire/triage.py).
  Use when the user says "watch live", "start LiveWire", "triage bundles",
  mentions Ctrl+Shift+M Flight Recorder marks, or wants one orchestrator chat
  coordinating parallel specialist agents on live MossDL issues.
---

# LiveWire Co-Pilot Orchestrator

This skill turns the current chat into a **LiveWire Orchestrator** connected to
the running MossDL dev app's SSE telemetry stream (`127.0.0.1:<port>/stream`)
and persistent Flight Recorder queue (`<data_dir>/logs/bundles/triage.json`).

**In-App Hotkeys (dev builds):** `Ctrl+Shift+M` captures a 30 s Flight Recorder
bundle + note; `Ctrl+Shift+L` toggles the floating `LW` HUD (with live INP, FPS,
and DevTools-style **X-Ray** hover inspector).

## Quick Commands

| Purpose | Command |
| :--- | :--- |
| Initial live attach (replay last 10) | `python scripts/livewire/watch.py --alerts-only --exit-on-bundle --replay 10` |
| **Re-arm** watcher after a bundle (mandatory `--replay 0`) | `python scripts/livewire/watch.py --alerts-only --exit-on-bundle --replay 0` |
| Check pending Flight Recorder bundles | `python scripts/livewire/triage.py pending` |
| List full bundle history & statuses | `python scripts/livewire/triage.py list` |
| Dump bundle + ±15 s cross-tier logs | `python scripts/livewire/triage.py inspect <bundle_id>` |
| Claim a bundle for a specialist | `python scripts/livewire/triage.py set <bundle_id> dispatched --agent <role>` |
| Mark a bundle fixed after commit | `python scripts/livewire/triage.py set <bundle_id> fixed --resolution "<hash>: <summary>"` |
| Causal click waterfall (`ix-N`) | `python scripts/livewire/watch.py --trace <ix-N>` |
| Top-15 latency & jank leaderboard | `python scripts/livewire/watch.py --leaderboard` |
| Deep per-task error forensics (JSON) | `python scripts/dev_logs.py --task <task_id> --min-level WARN --json` |
| Unified shell + engine log summary | `python scripts/dev_logs.py --summary` |

## Live-Session Safety Rules

1. **Always pass `--replay 0` when re-arming `watch.py`**: `watch.py` defaults
   to `--replay 25`, which replays the `livewire:bundle` event you just handled
   and immediately exits in a loop. Always set `NotificationTimeoutSeconds: 300`
   on background `watch.py` runs.
2. **Stay armed while specialists work**: Confirming the connection is not the
   finish line. Always launch `watch.py --alerts-only --exit-on-bundle` before
   reporting status, and immediately re-arm with `--replay 0` after handling each
   bundle or while waiting on subagents so no `Ctrl+Shift+M` mark is missed.
3. **Protect active downloads from `tauri dev` Rust resets**: Editing `src/`
   hot-reloads via Vite HMR with zero app restart, and `engine/` reloads lazily.
   Editing `src-tauri/` causes `tauri dev` to kill and recompile the running app
   (pausing active downloads and dropping `watch.py` with `WinError 10054`).
   Defer or batch Rust edits while the user is actively downloading, and
   immediately re-attach `watch.py --replay 0` after any `WinError 10054`.
4. **Never touch unrelated dirty files**: Stage and commit strictly by explicit
   pathspec (`git add -- <files>`).

## Choosing the Orchestration Mode

### Mode A: Peer-Aware Swarm Mode (when the user started `/teamwork` or `/swarm`)

Use this whenever an active swarm exists. Workers share a public message board
and see each other's briefs, file claims, and findings directly.

1. **Coordinator (this chat)** owns the LiveWire stream, bundle queue
   (`triage.py`), file-ownership map, final verification, and commits.
2. Start the reactive watcher in the background (`WaitMsBeforeAsync: 2000`,
   `NotificationTimeoutSeconds: 300`, `IsDaemon: false`):
   ```powershell
   python scripts/livewire/watch.py --alerts-only --exit-on-bundle --replay 10
   ```
3. On wakeup, run `triage.py pending` and `triage.py inspect <bundle_id>`, then
   claim it with `triage.py set <bundle_id> dispatched --agent <worker-name>`.
4. Spawn domain workers with `swarm(action="add", ...)` using `workspace:"share"`
   for any worker that edits files concurrently:
   - `ui-perf` — React/TS UI (`src/`), LoAF/jank, layout, X-Ray HUD
   - `engine-fix` — Python download engine (`engine/`), retries, media/archive
   - `captcha-provider` — `engine/browser_solver.py`, `plugins/`, Explore
   - `rust-core` — `src-tauri/` (`transfer-core`, `control-plane`, `archive-worker`)
5. Include explicit **File Ownership** and **Peer Awareness** in every brief so
   workers @mention each other before touching shared contracts (`src/api.ts`,
   `engine/settings_schema.json`, RPC schemas).
6. Immediately re-arm `watch.py --alerts-only --exit-on-bundle --replay 0`.

### Mode B: Perpetual Peer-Aware Orchestrator Mode (default when no swarm is active)

Do **not** call `swarm` unless the user explicitly invoked `/teamwork` or
`/swarm`. Instead, run this chat permanently as the **Orchestrator** managing
persistent domain specialist subchats via `define_subagent`, `invoke_subagent`,
and `send_message`:

1. **Stay Lightweight & Always Armed**:
   - Keep `watch.py --alerts-only --exit-on-bundle --replay 10` (initial) or
     `--replay 0` (re-arm) running in the background (`WaitMsBeforeAsync: 2000`,
     `NotificationTimeoutSeconds: 300`). Wait reactively — never poll.
   - On wakeup, run `triage.py pending` and `triage.py inspect <bundle_id>`.
2. **Maintain a Live Roster, Merge Related Issues & Reuse Warm Subchats**:
   - Keep an explicit **Roster & File-Ownership Ledger** in the orchestrator
     context mapping each specialist subchat (`role`, `conversationId`, domain,
     status, claimed bundles, and owned file paths).
   - **Combine related bundles**: when two or more pending bundles share a root
     cause, page, or file set, merge them into one assignment instead of
     splitting conflicting edits across multiple chats.
   - **Route follow-ups to existing specialists**: before calling
     `invoke_subagent`, check whether an existing specialist already owns that
     domain/files. If so, send the new bundle to that `conversationId` via
     `send_message` so its warm context is reused and knowledge compounds.
   - Spawn a new specialist subchat (via `invoke_subagent` on a writable
     `livewire-specialist` subagent for disjoint file sets, or `research` for
     parallel read-only forensics) only when no existing specialist fits or
     parallelism across disjoint files is clearly faster.
3. **Peer Awareness & Direct Cross-Subchat Coordination**:
   - Every prompt or `send_message` dispatch must include an **Active Peers**
     block listing each sibling specialist's `role`, `conversationId`, claimed
     bundle IDs, and locked file paths.
   - Instruct specialists that they may use `send_message` to coordinate
     directly with a sibling whenever they uncover a shared contract, root cause,
     or cross-tier handoff (`src/api.ts`, `engine/settings_schema.json`, RPC
     schemas, `dom_tools.rs` ↔ `element_scorer.py`).
   - Strictly forbid two subagents from editing the same file simultaneously.
     The Orchestrator resolves ownership conflicts, updates the roster, and
     notifies affected siblings immediately on contract changes.
4. **Coordinate Verification, Dev-Reload Batching & Closeout**:
   - When multiple subagents finish edits, batch `src-tauri/` and `engine/`
     changes/reloads cleanly so the user isn't hit by back-to-back app resets
     while actively downloading or typing a `Ctrl+Shift+M` mark note.
   - Never let subagents leave unverified or uncommitted edits stranded — the
     Orchestrator verifies cross-tier checks, appends to `progress.md`, commits
     each logical fix by explicit pathspec, and marks all combined bundles
     `fixed` in `triage.py`.
   - **Quota / 429 fallback**: if a subagent hits `RESOURCE_EXHAUSTED`, report
     or handle the small fix directly in the Orchestrator instead of retrying
     spawns endlessly.
5. **Re-arm Immediately**: Restart
   `watch.py --alerts-only --exit-on-bundle --replay 0` right after dispatching
   so incoming marks continue flowing while specialists work.

## Closing Out Every Fix

Before marking a bundle `fixed`:

1. Run the relevant verification checks for touched tiers (zero errors allowed):
   - UI (`src/`): `npx tsc --noEmit`, `npm run test:frontend`, and
     `python scripts/ui_static_guardrails.py` (when touching CSS/UI)
   - Python (`engine/`, `plugins/`): targeted `pytest` (or `python -m unittest`
     for unittest-style modules needing workspace root on `sys.path`)
   - Rust (`src-tauri/`): `cargo test --manifest-path src-tauri/Cargo.toml -p <crate>`
2. Append a concise summary to `progress.md` and create a focused local
   Conventional Commit by explicit pathspec (`git add -- <files>`). Never push
   unless explicitly asked.
3. Mark the bundle fixed:
   ```powershell
   python scripts/livewire/triage.py set <bundle_id> fixed --resolution "<commit>: <short summary>"
   ```
4. Re-check `python scripts/livewire/triage.py pending` and report live status.
