# MossDL core consolidation and storage decision

19 December 2026 · Baseline e5079ae, including native direct HTTP. This is a proposed sequence for after the active stabilization work in task_plan.md. Each numbered stage can ship independently. Stop a cutover when its evidence is incomplete.

## Decision

Keep SQLite and give the Rust control plane sole responsibility for durable state, scheduling and task transitions. Keep transfer-core responsible for bytes, checkpoints and live rates. Let the shell coordinate processes and native integration. Python should start on demand for site-specific resolution, browser and CAPTCHA work, curl_cffi and media extractors. React consumes engine events and revisions. Completion means a provider can return a plan, exit and later refresh it without owning a queue or database connection.

The most useful deletion metric is the number of decisions implemented in two places. Track production lines added and removed per language alongside that count. Moving branches into new files, deleting tests or replacing readable code with compressed expressions earns no credit. There is no defensible line-count savings estimate yet.

## Evidence and removal decisions

| Priority | Observation | Disposition and proof required |
| --- | --- | --- |
| P0 | engine/benchmarking.py lines 410–417 and 660–687 select Rust for normal runs and retired custom for the diagnostic matrix. Calling BenchmarkRunner()._matrix_diagnostics() returned 11/11 unavailable, zero bytes read and gating false with passed true. tests/integration/test_transfer_benchmark.py:51 checks matrix length. | Fix the diagnostic runner before relying on it. Assert observed requests, ranges, retry/refresh counts, pause boundaries and expected integrity success or failure per scenario. Fail required runs on unavailable helpers. Preserve historical report decoding. Remove the custom adapter branches, then the shim only after checking external imports and its explicit unavailable error contract. The separate paired harness is unaffected by this finding. |
| P1 | engine/service.py has a 2,698-line dispatcher and 1,669-line task runner by Python AST span. router.rs:244–319 forwards most calls when Python is awake. Direct controls run before that switch. | Make routing depend on the operation and task owner. Exercise identical requests with Python cold, warm, restarting and absent. Remove Python handlers one family at a time. Simply splitting the dispatcher leaves ownership unresolved. |
| P1 | engine/db.py creates 37 application tables at schema v8. RustTaskStore reads and mutates existing stores. router.rs needs eager Python when the store is unavailable. direct_store.rs now writes native task state and history. | Port creation, upgrades and recovery first. Eliminate parallel task writers only after covering mixed native and provider queues, stale updates and restart. |
| P1 | engine/service.py:7359–7394 and 7622–7672 call the concurrency auditor directly for stream signals, profiles and admission. engine/limits.py:672 reads its ceiling. host_control.py defaults to Rust but also exposes Python and shadow modes. | Route the remaining decisions and signals through one interface. Replay profiles, host limits, retry timing, multipart gating, storage pressure and core failure. Preserve profile learning and a defined degraded mode before deleting Python logic. |
| P2 | engine/dom_cleaner.py supports native RPC and local parsing. tests/test_dom_tools_parity.py deliberately exercises both. Python CNL startup is guarded by managed mode in service.py:606. | Keep both fallback paths until their callers have replacements. Move DOM reference fixtures to tests after replay parity. Give standalone launches a native CNL entry point or keep that compatibility path. Verify one listener, duplicate suppression and bind failures. |
| P2 | Camoufox and Clearcote managers share install and discovery code. router.rs also probes browser availability. | Share filesystem discovery, version checks and installation state where semantics match. Keep browser-specific launch, isolation and cookie behavior in Python. Verify missing, partial, offline and upgraded installations. |

### Scope of the static checks

The contract scanner found 164 literal UI methods. Intersecting its Python handler patterns with quoted names in router.rs gave 33 shared names, 128 Python-only matches and 3 router-only matches. These are search leads. A quoted string can be a parameter or a forwarding branch. Dynamic calls, extension messages, CLI, standalone Python, aria2, MCP and restored jobs require independent caller traces.

Shared names to exercise in both process states, grouped for cutover testing

| Family | Names |
| --- | --- |
| Task control and intake | add_task, cancel_task, delete_task, download_task, inspect_url, intake_analyze, pause_task, resume_task, retry_task, set_task_options |
| Reads and maintenance | browser_sessions_list, capture_review_list, delete_missing_tasks, find_missing_tasks, get_download_directory, history_list, list_archive_jobs, ui_settings_get, ui_settings_update, ui_snapshot |
| Events and logs | ack_event, list_events, logs_clear, logs_query |
| Integration and browser status | adblock_status, aria2_start, aria2_status, aria2_stop, camoufox_status, clearcote_status, cnl_get_status, cnl_retry_bind, stealth_sandbox_status |

The earlier clone scan found 1.76% duplicated lines in 537 scanned files. Vulture at 90% confidence and configured Knip found no blocking issues. Knip excludes src/api.ts and several export checks. Cross-language behavior, low-confidence findings, configuration combinations and runtime reachability remain outside those results. Before deleting any symbol, record its callers, supported legacy inputs, observed usage, equivalent behavior and removal test. Keep public aliases where consumers still depend on them.

## Ordered implementation and deletion gates

1. **Repair measurement.** Fix the fixture matrix above. Pin matching release helpers and a clean baseline checkout. Capture a trace per entry point with method, owner, task revision, process state, fallback reason, elapsed time and outcome. Redact URLs and credentials. Add a test that a missing binary cannot count as success. Run the existing fast checks and paired harness before changing behavior.
2. **Make Rust able to start alone.** Move schema bootstrap and migrations into control-plane, retaining SQLite v8 compatibility. Compare normalized schemas including indexes, foreign keys and defaults against engine/db.py. Test empty, supported older, current, newer, locked and damaged stores. Rehearse backup, interrupt, restore and reopen with the previous build. Fail safely on unknown versions. Retire Python startup migration only after standalone tools can invoke the same native path.
3. **Consolidate control operations.** Move settings, events, history, queue reads and idle mutations in small commits. Expose typed commands through the existing bridge. Route Python-originated changes through the same owner with request IDs, expected revisions and bounded retries. Avoid synchronous callbacks while holding a store lock. Commit transitions, history and outbox records atomically. Keep engine/settings_schema.json authoritative. Delete duplicate SQL and dispatch arms after each family passes cold/warm replay.
4. **Unify scheduling and execution.** Extend the native direct path incrementally. direct_intake.rs:73 onward currently excludes managed routes, rate limits, advanced options and ambiguous content. Keep each exclusion until its policy is implemented and tested. Move admission, disk reservations, retry, leases and package ordering before expanding eligibility. Use a single owner per task attempt. Reject stale worker progress after cancel or restart. Verify no direct network fallback when a managed route is required. Remove Python scheduling branches after every supported task type passes.
5. **Narrow Python to workers.** Preserve provider trees, opaque IDs, headers, expiry, refresh, account selection, browser handoff and cancellation through an append-only job contract. Keep ephemeral secrets out of persistence. Move durable collection and link-grabber state, media assembly, verification, archive job lifecycle and cleanup into Rust behind existing RPCs. Reuse archive-worker and transfer-core. Test failed extraction, collisions, multipart repair, retry, source retention and history. Remove old orchestration only after replay and fault injection.
6. **Retire compatibility paths individually.** Close host-control, DOM, CNL and browser discovery gaps from the table. Run strict unused-export review and inspect plugin, CLI, benchmark and old settings consumers. Consolidate repeated UI operations through the existing selection machine. For each old path, record a replacement or an explicit remaining dependency. Drop temporary comparison switches once the rollback window closes.

Run comparisons on separate temporary profiles with identical inputs. Shadow reads and pure decisions are safe. Replay side effects on isolated fixtures, never against the same destination, account or live queue. During rollout use one reversible route switch per family. Drain or fence active leases before switching. Roll back code against a compatible schema and replay committed events. Restore a verified backup only for a failed migration before accepting new writes.

## Performance and feature acceptance

- Use release builds on the same machine, power profile, disk, helper versions and loopback fixtures. Alternate baseline and candidate order. Start with 10 paired repetitions per transfer scenario and 30 cold launches. Collect at least 100 samples per interactive operation for p95. Save raw results, medians, p95 and paired confidence intervals. Separate warm and cold caches. Repeat noisy runs.
- Proposed investigation thresholds are 3% throughput loss or 5% latency, CPU or RSS growth. Any reproducible regression blocks deletion pending resolution, including smaller effects. Inconclusive results require more runs. Compare each scenario independently. Measure startup to interactive, first byte, pause acknowledgment, resume, shutdown, idle wakeups, peak memory, queue refresh and disk writes. Check 1, 100, 1,000 and 10,000 tasks, concurrent progress and burst intake. Record Python starts and cold provider latency.
- Require matching file digests, final states, ordering, revision conflicts, durable events and restart behavior. Inject disk full, helper crash, network reset, stale range validator, unavailable provider, locked DB and abrupt termination around commits and rename. Check add, pause, resume, retry, cancel, delete, copy URL and open folder for single, batch and multipart selections. Exercise extension capture, CNL, CLI, native IPC and packaged first run on Windows, macOS and Linux.
- Run npm run typecheck, npm run test:frontend, python scripts/contract_scanner.py, python scripts/check_all.py --profile fast and cargo test --manifest-path src-tauri/Cargo.toml --workspace --features transfer-core/test-helpers. Include tests.integration.test_transfer_benchmark, tests.test_native_direct, tests.test_dom_tools_parity, tests.test_cnl, tests.unit.test_host_control, tests.unit.test_ui_snapshot_revisions, tests.test_cross_tier_parity, tests.canary.vcr.test_vcr_all_plugins and tests.chaos.test_chaos_suite. Require real helper availability for native checks and distinguish recorded traffic from contract-only fixtures. Review skipped tests explicitly.

## Storage experiment and decision

SQLite WAL allows concurrent readers with a single writer. A Rust owner can batch progress, enforce revisions and serve incremental snapshots without changing the file format. Keep transfer payloads on disk. Preserve the existing durability policy and measure commit latency, lock waits, WAL growth and checkpoint stalls separately. [SQLite WAL](https://sqlite.org/wal.html)

On Windows, a temporary TaskStore with Python SQLite 3.50.4 produced the following warm query medians in ms. Each pair shows two runs, each with two warmups and eleven timed fetchall calls. Synthetic queued tasks had sequential queue_order, reverse created_at, unique IDs, short URLs and default metadata. The extended case added an index on (queue_id, priority DESC, queue_order, created_at). The original index lacks created_at. Both engine/db.py:1002 and store.rs:361 request the four-field ordering.

| Rows | Original SELECT * | Extended SELECT * | Original LIMIT 100 |
| ---: | ---: | ---: | ---: |
| 100 | 0.65 / 0.61 | 0.38 / 0.42 | 0.56 / 0.74 |
| 1,000 | 7.03 / 4.76 | 4.71 / 4.36 | 0.47 / 0.53 |
| 10,000 | 60.31 / 53.70 | 41.28 / 52.08 | 1.01 / 0.60 |

EXPLAIN QUERY PLAN showed a temporary B-tree for the last term with the original index. The extended index removed that sort. Python row creation is included. Rust conversion, IPC, rendering and write overhead are unmeasured. LIMIT changes the result and only illustrates scaling. Preserve full-list callers. Benchmark replacing the existing index on a copy, including insert and reorder costs, before shipping it.

A second connection changing one unrelated setting advanced data_version from 2 to 3 while tasks_revision stayed 1. snapshot.rs:67 includes both in the task token. Measure how often this causes a full task reload in real routing states. Compare section-specific revisions and changed-row delivery with an explicit full resync for missing revisions or unknown writers. Keep invalidation correct across restarts and external writes.

### Alternatives if storage still dominates

| Candidate | Fit | Extra work to prove |
| --- | --- | --- |
| [Turso Database](https://github.com/tursodatabase/turso) | Rust SQL engine targeting SQLite compatibility. First candidate for a full-store experiment. | Test the exact release against schema upgrades, PRAGMAs, backup, locking, WAL recovery, foreign keys, query plans and round-trip compatibility on copies. |
| [redb](https://github.com/cberner/redb) | Transactional Rust key-value store with copy-on-write trees. Candidate for an isolated rebuildable lookup cache. | Maintain ordered secondary keys, cleanup and migrations. Measure file growth and rebuild time. |
| [Fjall](https://github.com/fjall-rs/fjall) | Rust LSM store for sustained writes. Candidate if traces implicate append-heavy workloads. | Select transactional semantics explicitly. Measure compaction stalls, write amplification, idle I/O and recovery. |

Reopen the decision only when traces attribute a missed user-visible target to storage after query and ownership changes. Replay the same mixed workload and crash schedule with equivalent durability. Require a material end-to-end gain, portable backups, verified restore, bounded resource costs and a reversible importer before changing the default. A custom database would add page layout, indexes, journaling, crash recovery, corruption handling and long-term format maintenance. Build the domain-specific Rust commands first.
