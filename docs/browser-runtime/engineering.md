# Engineering work packages

[Program decisions](README.md) · [Experiment protocol](protocol.md) · [Research](research.md) · [Acceptance register](cases.csv)

Each item below is a proposed change. Keep the existing working runtime available until its replacement passes the same workload and an update rehearsal. Each numbered package should produce a separately reviewable diff with tests and rollback notes.

## E0 — Ground truth and provenance

**Launch check fixed on 2026-12-11.** [Clearcote status](../../engine/clearcote_manager.py) now distinguishes discovery, launch success and failure. A launch that returns a version can still fail to render. The independent benchmark page check remains necessary. In [stealth_installer.py](../../engine/stealth_installer.py) the fresh sandbox is purged after the batch. Capture evidence before cleanup.

- [x] Test a failing launcher with a present executable, cached success, persisted failure and successful retry. The install job must not report success.
- [ ] Cover old cached success after driver replacement.
- [ ] Preserve fast discovery and lazy startup. Append verification state, verification time and artifact identity to the status contract. Distinguish absent, discovered, integrity checked, launch checked, page checked, failed and stale. Never launch a browser merely to open Settings.
- [ ] The test runner resolves only the intended binary inside its own root, verifies its manifest, checks the spawned process path and version, creates a context, renders a local page with a run-specific nonce, receives the matching response and observes clean shutdown. Record the failing stage. A fallback executable is a different trial.
- [ ] Key cached verification by candidate digest, platform, launch mode, driver version and check revision. Invalidate on mismatch or failed launch. Preserve fast file identity checks for normal discovery. Separate artifact authenticity from local launchability.
- [ ] Capture extraction totals and verification events before sandbox cleanup. In the performance harness, use an isolated fixture root that survives until the sampler finishes. Do not weaken production cleanup or modify the user's existing cache.
- [ ] Fix stale success and error paths across setup, Settings, Explore and the batch installer. A node or batch error must identify its own stage. Do not mark every selected component verified just because the batch stopped running.

**Review evidence.** One deliberately broken launch, one corrupt member, one stale manifest, one unrelated browser on PATH and one valid installation. Only the last can qualify. No persistent test profiles.

## E1 — Keep the base app small

| Layer | Responsibility | Guardrail |
|---|---|---|
| Rust control plane and shell | Local catalog and status, native IPC, process accounting where needed | No new Python wakeup for wizard preview, no shell-owned download progress |
| Rust engine and archive worker | Future artifact transport, verified writes, extraction limits, atomic activation | Use existing routing and cancellation, account for telemetry and proxy failure |
| Python browser actor | Driver integration, launch locks, per-request contexts, consent-aware user handoff | Preserve request IDs, isolation and cancellation. No new general download engine |
| React | Component choices, byte breakdown, progress, repair and rollback UI | Observe real engine state, keep selection and CAPTCHA consent independent |
| Offline build tooling | Reproducible inventories, reports, signing inputs, fixtures | No release credentials in test jobs. No dependency on a user's browser profile |

1. Start with the local catalog and read-only metadata. Keep [useClearcoteInstall.ts](../../src/figma/ui/useClearcoteInstall.ts) as the observer while the API evolves. Add fields compatibly. No changes to provider trees or task semantics.
2. Use the current [remote ZIP path](../../engine/remote_zip.py) as control. For a verified complete slim artifact, use the existing Rust transfer path rather than creating a second network client. For selective upstream ranges retain the current route-aware implementation until a Rust equivalent proves byte and error parity. Do not issue a normal whole-file transfer for a sparse workload.
3. [Node driver discovery](../../engine/node_driver_manager.py) already supports reuse. Measure a clean machine, a compatible installation and an incompatible one separately. Count the shared driver once. Verify discovery trust and protocol compatibility before reuse. No driver if no component requires it.
4. Canonical catalog fields should include engine, edition, channel, release, revision, OS, architecture, build ID, source digest, manifest digest, filter revision, driver ABI, capabilities, installed logical bytes, estimated transfer range, temporary peak and verification state. Use nullable unknowns. Never encode an unknown as zero.
5. Preserve browser choice on wizard replay. Display estimated transfer, unpacked size, additional shared dependencies, already-installed credit and worst-case space before download. Degrade to “size unavailable” offline. Do not contact an external host solely to paint a wizard card without an explicit product decision.
6. Never interpret deselecting all as install-all. Checkboxes select downloads, never uninstall existing browsers. Keep explicit Skip, retry failed item, repair, cancel, remove managed installation and use another supported browser paths. Never delete unrelated user caches. Confirm removal of the last working engine separately.
7. Preserve first-use CAPTCHA consent on Finish, Explore's independent opt-out and existing settings. A disabled option must stay disabled after restart. For optional installation prompted later, explain why, cost and alternatives, and resume only the requesting task with a still-valid context.

## E2 — Reduce bytes and install-time peaks independently

### Where to look first

- **Clearcote.** Attribute chrome.dll to major linked components using an external link map and symbol-size report for the same source revision. Audit resources.pak, ICU, English resources and software graphics as functional dependencies. Never remove an imported DLL on the basis of one successful launch.
- **Camoufox.** Attribute xul.dll separately from the two omni.ja bundles. Inventory subresources with a format-aware upstream tool. Map ownership, code references, localized fallbacks and runtime resource lookups. Escalate removals to source builds when repacking would invalidate offsets or signatures.
- **Both.** Compare required files against upstream manifests and file-access traces across workloads. “Never opened” in the trace only nominates an experiment. Keep notices, certificate handling, accessibility, fallback fonts, crash diagnosis and sandbox helpers. Test emoji, complex scripts, RTL and offline missing-font machines after existing filtering.

### One variable per comparison

| Trial | Change from the frozen kept-file manifest | Measure and stop condition |
|---|---|---|
| P0 | Current filtered HTTP ranges, 3 workers per archive, 24 MiB pieces | Count actual fetched bytes, duplicated reads, overhead, peak buffers and retries. Freeze for control |
| P1 | Deterministic ordinary ZIP, unchanged payloads | Compare with P0. Fewer requests alone do not establish a byte saving |
| P2 | Streamable tar + Zstandard at three recorded levels | Size, build time, decompression CPU, peak memory and random repair. Include codec library cost |
| P3 | Higher compression solid archive with bounded decoder memory | Include failed resume, repair and slow CPU. Reject if memory or first use loses the gate |
| P4 | Independently compressed resource groups with a signed index | Measure dictionary and manifest overhead, partial updates and repeated downloads |
| P5 | Transparent filesystem compression on supported test volumes | Logical vs allocated bytes, cold launch, page faults, antivirus interaction. Never enable globally |
| P6 | Full update vs per-file replacement vs delta against prior build | Verify exact target digest after reconstruction. Measure patch + fallback bytes, old-version coverage, scratch space and CPU |

Try at most two passing formats in the product. Ensure the savings exceed the extra app binary size, dependencies and ongoing support cost. The first comparison uses identical files, modes and links, with only container and codec changed. Later comparisons remove one optional feature group at a time.

[build_slim_camoufox.py](../../scripts/build_slim_camoufox.py) is a useful prototype. Its filename-only ZIP rewrite cannot be the cross-platform release path without explicit metadata handling. Build only from clean authenticated inputs. Preserve executable bits, macOS bundle layout, required symlinks and notices. Reject path escape, unsupported link targets, case collisions, ambiguous normalized paths, device files, unreasonable counts, expanded totals or compression ratios. Extract into a unique private root and validate the final tree.

**Peak memory is a separate project.** In the current range reader, individual pieces are bounded but a whole compressed group and decompressed member can both be live. Trial streaming per-entry decompression to private scratch with incremental CRC and digest checks. Compare bounded buffers and ordered writes with the current path. Limit total in-flight memory across both installations. Measure one slow disk, cancellation during a large member, two installs and a foreground download together. Attribute data to the actual engine. No arbitrary sleeps.

## E3 — Make “our browser” a sequence of testable builds

**M0** is a MossDL-managed upstream runtime with no engine source changes. **M1** is a reproducible size-focused Chromium build. **M2** is a potential Gecko counterpart only if M1 leaves important documented compatibility gaps or substantially higher cost. None of these names implies a working binary today.

| Candidate | Why build it | Main rejection risk |
|---|---|---|
| M0 | Establish maximum gains from packaging, launch and lifecycle work without owning a browser fork | Little change to actual engine code size |
| H0 | Measure an unmodified Chromium headless shell as a lower-cost control | It cannot supply a normal visible browser UI. Price a separate interactive path into any complete journey |
| M1a | Reproduce a pinned upstream Chromium release configuration with the supported driver | Different dependency graph, flags or build mode invalidate the comparison |
| M1b | Change only compiler and linker size settings | Slower JS, more startup CPU, loss of diagnostics |
| M1c | Remove one nonessential product integration per build | Required dialogs, keyboard navigation or downloads regress |
| M1d | Trim measured unused resources at build time | Fallback locale, fonts, branding, error pages or media break |
| M1e | Combine individually passing changes and repeat the entire suite | Non-additive gains or interactions |
| M2 | Repeat the ladder for Firefox with a compatible automation driver | Second toolchain, platform patches and separate maintenance burden |

[Playwright browser guidance](https://playwright.dev/docs/browsers) distinguishes full Chromium, the headless shell and its supported Firefox build. [Chrome's headless implementation](https://developer.chrome.com/docs/chromium/headless) explains why merely setting a headless flag on full Chrome does not produce a smaller distribution. Treat a generic system browser as an optional comparison only when explicitly selected and supported. Never attach to a personal profile. Do not assume Tauri's webview can stand in for an isolated browser session.

### Source-build lab

1. **Freeze the toolchain.** Use dedicated clean images. Pin upstream revision, subrepositories, SDK, compiler, linker, build generator, Rust toolchain for Firefox, dependency manifests, locale list, driver and every applied patch. Keep source trees outside the MossDL repo. Capture build CPU-hours, RAM, scratch and cache sizes. Chromium's [Windows build guide](https://chromium.googlesource.com/chromium/src/+/main/docs/windows_build_instructions.md) requires at least 100 GB free. Budget staging and parallel outputs separately.
2. **Reproduce before pruning.** Build a normal optimized packaged release with the intended sandbox. Compare to a parent built on the same machine. Separate vendor-specific features, driver compatibility and UI requirements from size changes. If a chosen upstream edition cannot be rebuilt and redistributed under verified terms, use a stock open-source parent and label the difference.
3. **Generate a size ledger.** Store per-file hashes, import graph, resource packs, code/data sections, debug payload and link map outside the runtime. Distinguish installed symbols from external symbol servers. Keep symbol archives linked to build IDs for crash analysis. Report top ten contributors and their ownership before changing build settings.
4. **Toolchain experiments.** Use supported GN arguments for the pinned Chromium tree and [mozconfig](https://firefox-source-docs.mozilla.org/setup/configuring_build_options.html) for Firefox. Enumerate valid options from that checkout. Test size optimization, dead-section removal, identical-code folding, link-time optimization and upstream profile-guided optimization independently where supported. Record defaults already active. Reject unrecognized or ignored flags. Never count debug-to-release differences as wins.
5. **Functional experiments.** Evaluate removal of bundled onboarding assets, sample content, nonessential product promotions, unused language dictionaries, print preview, built-in PDF viewer, sync UI and browser-specific account screens separately. Provide correct download handling for PDFs and accessible prompts for permissions. Preserve OS dialogs for file selection and interactive verification. Maintain a reason, owner, restoration path and regression case for each exclusion.
6. **Keep protected surfaces intact.** No cuts to process isolation, sandbox, TLS validation, security mitigations, same-origin enforcement, storage boundaries, accessibility, graphics fallback or supported cryptography. Do not remove broad groups of web APIs merely because they are idle during the pilot. Prefer upstream configuration to maintaining new browser source patches. Keep MossDL core changes Rust-first.
7. **Audit the result.** Compare packaging before and after signing. Compare the unsigned inner tree between two clean builds, document non-reproducible fields and validate final signatures separately. Confirm dependencies on a clean machine without development tools. Rerun on the next upstream patch before accepting the maintenance cost.

## E4 — Optimize runtime overhead

- [ ] Instrument [the existing actor](../../engine/browser_solver.py) first. It shares processes, locks launch and creates per-request contexts. Test one and three concurrent requests and cancellation while launch is in progress. Never pool cookies or storage across users, profiles or unrelated requests.
- [ ] Measure current idle behavior, immediate shutdown and short bounded reuse on bursty and sparse traces. Compare time to first useful result, private memory integrated over time, CPU, residual processes and profile growth. Never terminate an active user prompt solely to meet an idle target.
- [ ] Benchmark the current lane cap vs reduced concurrency under memory pressure. Include foreground transfer throughput and UI responsiveness. Bound queue length, cancellation latency and retry counts. Log each skip with a structured reason. Preserve quota and route failure distinctions.
- [ ] Separate browser boot, driver init, context creation, navigation, download handoff and teardown. For static transfers use the existing direct route when eligible. Remove redundant launches before considering a new native automation driver.
- [ ] Keep GUI updates driven by stage_detail and request-scoped ExploreSolverProgress. Exercise parallel task and taskless flows. Verify truthful progress during 95% launch verification and deterministic cleanup after closing the wizard.

## E5 — Updates, ownership and release

**Authenticity.** A CRC check detects corruption. Ranged reads alone cannot establish a whole-archive SHA-256. For any newly managed distribution, verify trusted upstream checksums/signatures first, then derive a signed per-member manifest binding names, lengths, hashes, modes, symlinks, platform, version and allowed source. [Clearcote documents its signing process](https://github.com/clearcotelabs/clearcote-browser/blob/main/docs/RELEASING.md). Check actual artifacts and pinned key trust for every release. Record gaps as unverified. If provenance is insufficient, block promotion rather than labeling a partial fetch verified.

**Install transaction.** Resolve → reserve disk → download through selected route → validate → stage privately → smoke-test actual binary → activate version pointer atomically → drain old sessions → retire old tree. Record a restart-safe transaction journal. Bind partial transfers to immutable identity. Never join ranges from different releases. Require a fresh decision before an unexpectedly large full-file fallback. Handle low disk, file locks, power loss, absent update server and concurrent installers. Failure retains the last supported good version and reports why.

**Update operations.** Assign primary and backup owners. Proposed service targets are daily upstream review, critical issue triage within 24 hours and supported replacement or containment within 72 hours. Test emergency withdrawal, revoked manifests, key rotation, upgrade from two prior releases and rollback without profile corruption. An unsafe revoked build is never a rollback target. When unable to keep pace, suspend the custom channel and offer a supported upstream route.

**Release gates.** Start Windows x64, then independently qualify macOS arm64/x64 and Linux targets with actual available assets. Test clean and existing installs, signing, permissions, executable bits, required libraries and offline behavior on each. Do not infer parity or remove existing platforms. Assess [Clearcote](https://github.com/clearcotelabs/clearcote-browser), [Camoufox](https://github.com/daijro/camoufox), [MPL guidance](https://www.mozilla.org/en-US/MPL/2.0/FAQ/), third-party components, codecs, trademarks, source availability, notices and hosting permissions per artifact. Record review before redistribution. Existing app updates and browser artifact signing are separate trust decisions.

**Promotion.** Lab → internal opt-in → volunteer preview → limited release → wider release. Require a complete scorecard, redaction audit, owner and rollback rehearsal at every transition. Freeze advancement on any hard failure. Preserve stable manual recovery and managed-only uninstall. Update privacy disclosures, release notes, distribution records, localization and support documentation before a real launch. This plan makes no release or signing configuration changes.
