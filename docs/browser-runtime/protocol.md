# Browser benchmark protocol

[Program](README.md) · [Engineering](engineering.md) · [Research](research.md) · [Case register](cases.csv)

**Status.** Specification for a future runner. The archive inventory is real. All product performance cells remain unmeasured. Paths below under benchmark/browser_runtime are proposals. No command in this document assumes that harness already exists.

## 1. Candidate registry

| ID | Variant | Primary pair | What changes |
|---|---|---|---|
| D0 | App only, browser absent | Every candidate | Direct transfer and base resource reference |
| C0 | Full authenticated Clearcote public edition | C1 | Exact version, distribution contents |
| C1 | Current MossDL-filtered Clearcote | C0 | Consequence of filtering |
| F0 | Full authenticated Camoufox | F1 | Same release, original packaging |
| F1 | Current MossDL-filtered Camoufox | F0 | Consequence of filtering |
| B1 | C1 + F1 + one shared driver | C1, F1 | Both installed, staged or concurrently active |
| S0 | Stock driver-supported full Chromium | H0, M1a | Reference runtime and protocol control |
| G0 | Driver-supported Firefox | M2 parent | Label patched automation builds accurately |
| H0 | Stock Chromium headless shell | S0 | Reduced feature envelope, headless subtests only |
| M0 | Managed package of unchanged C1 or F1 payload | Matching C1 or F1 | Packaging and lifecycle only |
| M1 | MossDL Chromium source candidate, suffix per change | M1a and C1 | Parent-build effect and product effect separately |
| M2 | Conditional Gecko candidate | Matching source parent and F1 | Same split as M1 |

Freeze versions, editions, hashes and capabilities before testing. Change only one factor in a causal trial. A full-vs-slim browser comparison uses identical launcher, workload, network and version. Test the real end-to-end installer separately. Product comparisons include required companion apps and services. Compare equivalent task completion rather than declaring a headless-only entry the winner of an interactive workload.

For an engine-specific run, disable automatic substitution in the **test adapter** and assert the launched binary identity. A launch mismatch invalidates the comparison and remains a reported failure. For a product routing run, retain the shipping policy, record every attempted engine and charge all bytes and time. A failed candidate cannot inherit another engine's success.

## 2. Build the lab in small steps

| Proposed module | Inputs and outputs | Reuse |
|---|---|---|
| catalog | Immutable candidate manifest, cases, capabilities, platform, digest verification | [Current release index evidence](windows-x64.json) |
| fixture_server | Isolated HTTP and HTTPS origins, deterministic HTML/media and immutable archives. Emit checksums and fixture revision | Existing harness server patterns, offline [web-platform-tests](https://web-platform-tests.org/running-tests/from-local-system.html) subsets |
| runner | Paired schedule, timeout budget, teardown, category-only errors, output directory | [Trial patterns](../../benchmark/harness/trial.py) and [driver boundary](../../benchmark/harness/drivers/mossdl_driver.py) |
| adapters | Direct engine, actor, full desktop. Same operation contract for each runtime | [browser_solver.py](../../engine/browser_solver.py), [installer](../../engine/stealth_installer.py) |
| measure | Root and process tree sampling, ready timestamps, network counters, file inventory | [TreeSampler](../../benchmark/harness/sampler.py) with platform-specific memory definitions |
| validate | Reject mixed identities, duplicate trials, missing stages, impossible byte totals, leaked values and unlabeled skips | Unit tests with known-good and deliberately invalid reports |
| compare | Paired deltas, failure table, confidence intervals, size waterfall, percentiles, capability gaps | Reuse reporting ideas from [Explore corpus](../../benchmark/explore_corpus/README.md). Do not inherit external URLs |

### Isolation contract

1. Use a disposable runner with no accounts, production profile, personal extensions, unrelated app processes, auto-discovered browser or live download queue. Set explicit isolated data and profile roots. Record a random run ID and a deterministic fixture seed separately.
2. Use loopback fixtures by default with outbound traffic denied. Keep trusted fixture certificates confined to the test environment. No blanket TLS exception. Model latency and rate on the lab origin or interface. Preserve active route bindings and test route unavailability. Never switch networks to change a challenge outcome.
3. Pre-stage authenticated inputs for repeatable installer measurements. Use frozen local mirrors serving the same bytes, range behavior and headers. Keep external asset retrieval and approved vendor fixtures out of the performance lane. Store the license and provenance ledger alongside inputs.
4. Give each trial a private root. Measure before the fresh sandbox purges. Stop the sampler only after teardown and idle checks. Check process identity including creation time to avoid PID reuse. Close only processes belonging to the run.
5. Pin the app commit, lockfiles, OS image, hardware, power plan, display scaling, GPU mode, antivirus policy, driver, Python sidecar, Node origin, locale, timezone, route class, codecs and fixture revision. Record any deviation. Never optimize a test machine by disabling protections.

## 3. Execution matrix

Do not execute a blind Cartesian product. Start with C1 and F1 on a reference Windows x64 machine, plus D0. Add C0, F0 and B1, then qualify challengers. Use a pairwise covering array for secondary dimensions, publish its seed and coverage, and force the explicit combinations below. Never interpolate a missing platform.

| Dimension | Required levels |
|---|---|
| Hardware | Reference desktop, constrained 4-core/8 GiB device, software rendering, storage-constrained VM. Record actual specs and virtualization |
| OS | Windows x64 first. Separate current supported macOS Intel, Apple Silicon and Linux jobs per available artifact and display backend |
| Cache | Clean install with absent driver, driver reused, cold process with warm OS cache, warm process/new context, post-idle restart, upgrade |
| Network | Local unthrottled, 100 Mbit/s + 40 ms RTT, 10 Mbit/s + 150 ms RTT, loss/interruption, offline. Record measured throughput and RTT |
| Route | Direct lab network, local mock proxy, unavailable route, route changed during request. No real credentials |
| Flow | Direct file, rendered page, Explore, download, user-assisted verification, cancel, retry, simultaneous tasks |
| Load | One request, three overlapping requests, bursts of ten via the real queue, foreground transfer while installing, 100 sequential contexts |
| UI | Visible, headless where applicable, keyboard only, high contrast, 200% scale, RTL, non-Latin fonts, screen reader pass |
| Feature state | Both choices off, each alone, both selected, prior preferences, disabled CAPTCHA automation, Explore opt-out, filter lists on/off |

**Mandatory intersections.** Low RAM + simultaneous install + foreground transfer. Offline + empty cache. Old driver + upgrade. Cross-origin iframe + visible handoff + cancel. Three contexts + one canceled + storage assertions. Full-disk + rollback. Missing optional fonts + non-Latin page. Single-engine selection + other engine already installed. Broken first launch + fallback present. Direct-only + no Python wakeup.

### Suite tiers

- **Pull request.** Offline small fake archives and application contract failures, real local browser smoke where the required binary is already available. No secret dependencies. Flag missing real coverage.
- **Nightly lab.** Frozen local controls, smoke and resource trials on one platform. Rotate constrained hardware, driver and cache pairs. Run only in an available dedicated lab.
- **Release qualification.** All applicable P0 cases, each shipped target, reference and constrained hardware, signed package upgrade, clean VM and regression report. Human accessibility review and explicitly approved staging flows are separate.
- **Upstream refresh.** Repeat candidate-versus-parent, old-versus-new and upgrade benchmarks. Keep a fixed reference fixture version for historical comparability and a separate growing suite.

### First run and gate assignment

Start with **ID-01 through ID-05**, then **PKG-01, PKG-04, UX-02, UX-03, RUN-01, RUN-02, RUN-07, WEB-01, WEB-05, NET-02, VER-01, VER-02 and VER-05**. First prove that the broken control fails. Then repeat the same local fixture on C1 and F1, collecting matched times, process trees, checksum results, installed files and clean teardown. Add C0 and F0 to isolate filtering. Archive this first comparison before making any changes to packages. Add M0 and M1a through the same adapter without changing the fixtures.

| Prefix | Scope | Who signs off |
|---|---|---|
| ID | Every binary and adapter, with expected negatives | Harness owner |
| PKG and UPD | Each offered install format, target OS and supported update path | Installer and release owner |
| UX | Each desktop flow with zero, one and two engines | Desktop QA |
| RUN and WEB | Direct controls where applicable, each supported browser and full product flow | Runtime owner |
| NET and VER | All networked modes and interactive product paths, including explicit refusal | Privacy and integration QA |
| VEN | Only provisioned official development integrations | Integration owner |
| HUM | Complete user-visible path, including companions of a headless candidate | Accessibility reviewer |

Freeze applicability before execution. P0 is a release gate for the declared scope. A skipped applicable P0 blocks a passing verdict. P1 is evidence for prioritization, with an owner and explanation required for every gap. A provider-specific feature advertised as supported needs its applicable vendor integration verified before release. An out-of-scope case needs a rationale and must stay in the denominator report as an explicit exclusion.

## 4. Metrics and event definitions

Use one monotonic clock per process. Correlate stages by run ID, request ID and a shared handshake. Compute wall time at the measuring boundary. Record concurrent spans rather than summing overlapping durations. Store raw integer bytes and durations. Round for display only.

| Metric | Start, stop or calculation |
|---|---|
| Setup to ready | User commits selection → verified page signal plus activation. Include manifest, dependency, range probe, transfer, extraction, verification, queueing and rollback costs. No UI animation timing |
| Download | First request → last required response. Count body bytes for metadata, driver, selected, duplicate, retry and fallback separately. Measure interface traffic separately if available |
| Disk | Logical length, allocated bytes, unique shared files, peak staging + old + new, final after first launch, post-100-task growth and residual after remove |
| Launch | Actor request → driver ready → child live → context ready → fixture DOM assertion → usable download. Report each and total |
| Verification | Window ready, waiting for person, fixture server decision, result delivered, app resume. Report human wait and machine latency separately |
| Memory | Peak sampled process-tree private bytes, working set, time-integral MiB·s, steady idle, 75 s residual, growth per 100 operations. Include shell, Python, driver, subprocesses and GPU |
| CPU and I/O | Tree CPU seconds per completed task, context creation, read/write bytes, file count, large allocations, optional energy telemetry with device type |
| Reliability | Attempts, accepted, correctly denied, timed out, canceled, unavailable, crashed, blocked by policy, unexpected fallback, invalid and skipped by reason |
| Task success | Fixture-defined terminal state, expected filename and exact file digest, no duplicate task. A normal HTTP response or visible page alone is insufficient |

Sample at 250 ms initially, then characterize missed short-lived children with native process events or a faster diagnostic pass. On Windows the sampler uses vms as private memory. Do not compare that field directly to Unix virtual address space. Use platform-appropriate PSS/USS or physical footprint when available, identify source and keep separate scales. Summed RSS may count shared pages more than once. Sample machine idle noise and no-browser baseline on every host. Report absolute and incremental results.

**Lifecycle trace.** Idle shell for 30 s → first request → repeated request with a new context → three simultaneous contexts → close all → measure 0, 15, 60, 75 and 120 s → restart. Current actor checks idle roughly every 10 s around a 60 s threshold. Distinguish app processes from unowned machine services. For the soak lane run 100 contexts and a two-hour bounded mixed workload, then check outstanding handles, directories, listeners, private bytes and child processes.

## 5. Trial design and analysis

1. Pre-register comparator, case IDs, machine, primary metric, minimum useful effect, margins, timeouts and sample cap. Record the schedule before collecting candidate measurements.
2. Run three unscored warm-ups for steady-state tests. Preserve truly cold trials using independent snapshots. A fresh process does not empty the OS file cache. Use precise labels.
3. Pilot ten paired blocks. Randomize AB/BA within each block and balance order. For more candidates use a balanced rotation with the same reference repeated each round. Use identical fixtures and seeds across the pair.
4. Plan at least 30 paired observations for a median comparison and at least 100 per reported release p95 cell. Size final groups from pilot variance before the scored run. Mark smaller groups exploratory. Deterministic byte totals need a reproducible inventory, not 100 redundant downloads.
5. Treat each complete trial as the sampling unit. Bootstrap paired blocks with 10,000 resamples and a recorded seed for 95% intervals on median differences and ratios, or on the difference of p95s. Cluster by machine/session for repeated runs. Do not pool unrelated hardware. Use Wilson intervals for per-case proportions and paired discordance counts for outcomes.
6. For a lower-is-better metric, report improvement = 100 × (reference − candidate) / reference. Show both absolute units and percent. Use absolute deltas for a zero reference. Require the conservative interval bound to clear the predefined improvement or non-inferiority margin. If intervals straddle it, label inconclusive. Confirm any winner on an independent holdout run.
7. Count failures in the denominator. Report completed-pair timings with coverage plus all-attempt time to terminal outcome, including timeout budget consumption. A faster crash never wins. Predeclare invalid-run conditions such as a broken fixture or unrelated host update. Show original and replacement rows. Do not drop inconvenient outliers.
8. Publish one primary outcome per experiment. Separate exploratory comparisons and confirm any post-hoc shortlist on fresh trials. Keep staging callbacks and human task completion descriptive. Do not mix them with offline performance statistics.

### Example evidence record

This illustrates the proposed shape for a single planned, unrun cell. A measured row must carry a real outcome and actual counters. Store separate immutable manifest, events, attempts, paired summaries and reviewer decision files. Key by run, pair, candidate, case and attempt.

~~~json
{
  "schema": 1, "run": "illustration", "pair": 1, "attempt": 1,
  "candidate": "M1a", "case": "RUN-01", "platform": "windows-x64",
  "artifact_sha256": null, "fixture_sha256": null, "app_commit": null,
  "requested_engine": "chromium", "observed_engine": null,
  "cache": "new_process_warm_os", "network": "loopback",
  "outcome": "unrun", "reason": "candidate_not_built",
  "ready_ms": null, "human_wait_ms": null, "cpu_ms": null,
  "body_bytes": null, "peak_private_bytes": null,
  "allocated_bytes": null, "residual_processes_75s": null
}
~~~

### Decision report template

| Candidate | P0 passed / applicable | Invalid or skipped | Transfer / disk / peak stage | p50 / p95 ready | Peak private / idle | Upgrade bytes | Decision |
|---|---|---|---|---|---|---|---|
| C1 | Pending | Pending | See archive inventory only | — | — | — | Control |
| F1 | Pending | Pending | See archive inventory only | — | — | — | Control |
| M0 | Pending | Pending | — | — | — | — | Unbuilt |
| M1 | Pending | Pending | — | — | — | — | Unbuilt |

Attach per-platform confidence intervals, before-and-after component inventories, compatibility exceptions, test hashes and failed traces. A reviewer signs off on the comparison set and the lowest-cost passing choice. Designate stop, repeat, pilot or promote with a named owner and expiry date.
