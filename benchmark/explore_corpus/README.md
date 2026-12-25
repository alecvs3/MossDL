# Explore improvement loop

Run from the repository root. Rebuild the native ranker when it changes and point the engine at that binary. Use the same browser mode, worker count, data and binary profile for each comparison. Use a clean baseline before changing behavior.

```powershell
cargo build --release --manifest-path src-tauri/Cargo.toml -p transfer-core --bin transfer-core
$env:TRANSFER_CORE_PATH = (Resolve-Path src-tauri/target/release/transfer-core.exe).Path
$reports = "benchmark/explore_corpus/reports"
python -m benchmark.explore_corpus.live_runner --splits train val --no-record --workers 4 --out "$reports/before.json"
# After one change, rebuild if needed and repeat with a new output name.
python -m benchmark.explore_corpus.live_runner --splits train val --no-record --workers 4 --out "$reports/after.json"
python -m benchmark.explore_corpus.compare_runs "$reports/before.json" "$reports/after.json"
```

1. Check **losses, changed destinations and suspect routes** first. Review the final path, provider output, file type and expected artifact. A plugin match only indicates a handoff. A browser capture or a binary response can be unrelated to the requested file. All-site route counts include every gate and upstream failure in the denominator. Count a verified artifact only after checking identity.
2. Choose a recurring **train** failure group from the review queue. Supply multiple reports in chronological order to prioritize misses that persist across all runs. A lower-ranked candidate is a hypothesis. Inspect whether a correct target was actually extracted before labeling a ranking error. For preview-only pages, probe rendering and control extraction first. For a bad hop, inspect the trace and reproduce the decision on a local fixture.
3. Add a regression test covering both the failure and a legitimate competing action. Change one mechanism at a time. Compare again and investigate every loss. Repeat unstable rows before crediting a change. Report validation separately. Keep a new holdout uninspected until the approach is fixed.
4. Train only on reviewed train examples. Compare a new model against the existing one on identical candidate sets before promotion. Do not train on the evaluator's own top pick or a host match alone. Keep raw reports and snapshots local because URLs can carry expiring tokens.

### Check provider handoffs separately

After each live run, use the same report to test the first item of each unresolved provider handoff.

```powershell
python -m benchmark.explore_corpus.audit_handoffs "$reports/after.json" --out "$reports/after_handoffs.json"
```

Use only trusted local train and validation reports. This invokes live providers with empty secrets and requests up to 512 bytes of the first item without following probe redirects. A recognizable signature provides transport evidence for one item. Check identity, multipart completeness and postprocessing separately. Repeat failed probes and distinguish HTTP denials from explicit account requirements. Never count a browser step as proof of login.

For access regressions, test a required login page alongside a public file page with optional login controls, a verification widget alongside a passive script, and a download form alongside an account form. Keep credentials out of fixtures. Test retries against the original crawl or button. Users complete account and verification prompts on the site and can choose to share that site's session through Capture. A successful retry must yield fresh evidence of the requested download.

### Recheck reported CAPTCHA stops

```powershell
python -m benchmark.explore_corpus.audit_captchas "$reports/after.json" --out "$reports/captcha_recheck.json"
```

The audit selects train and validation corpus IDs previously tagged `captcha_gate`, then reruns the normal route serially without snapshots. Use the same original report for repeated trials. The compact output omits URLs, page content, raw errors and session state. Compare the gate host with the source domain to spot mirror-specific failures. A frame with positive dimensions, a shadow widget or an inaccessible frame explains why the follower stopped. None proves the user was asked to interact. A title-only waiting page counts as a general verification stop. Treat a later successful route or step limit as a separate observation.

## Local attempt ledger and reviewed training

These commands run from the repository root with no browser or network. Use trusted local inputs only.

```powershell
python -m benchmark.explore_corpus.split_audit
python -m benchmark.explore_corpus.attempt_ledger --import-snapshots benchmark/explore_corpus/snapshots
python -m benchmark.explore_corpus.attempt_ledger
python -m benchmark.explore_corpus.coverage
python -m benchmark.explore_corpus.train_ranker --trees 1
```

### What gets recorded

With recording enabled, the live runner commits a start before evaluating each train or validation site. The report carries an attempt ID. Successful recording includes empty observations. A runner failure produces a failure record. An unsuccessful database write surfaces to the caller. After an abrupt process stop, inspect the open count before treating the run as complete. The runner skips frozen capture entirely. Use `--no-record` to skip the ledger or `--ledger PATH` to choose an isolated file.

The default `.data_factory/attempts.sqlite` contains pseudonymous site keys derived from catalog IDs, split claims, timing, ordinal positions, allowlisted categorical and boolean features, and rounded geometry. A null feature means unavailable. Raw URLs, form contents, text, screenshots and arbitrary element IDs are excluded. A site key can still be linked to the local catalog. Treat the ledger as local diagnostic data. A terminal status records a route outcome, never proof of artifact identity. The existing full live reports, trace files, raw fixtures and v2 artifacts remain sensitive. Recording flags do not sanitize those separate paths.

The legacy `promote-snapshots` command now imports eligible records into this ledger instead of creating new v2 judge bundles. Legacy imports are idempotent by file digest. They have no inferred capture time or outcome. Stats satisfy `attempts = legacy + finished + failed + open`. Empty is a subset of finished. Back up the database before changes to local retention. The ledger does not automatically feed training.

### Split and review contract

The audit connects both catalogs and local snapshots by site ID, approximate root domain and supplied template, trajectory and augmentation relationships. Conflicting components are excluded from training without changing the source assignments. The factory suffix heuristic cannot resolve every public or private suffix. Undocumented template relationships require independent inspection. `split_audit --strict` returns nonzero on unresolved collisions or invalid inputs even when the affected training records are quarantined. Review and replace contaminated release families before claiming fresh generalization.

The v2 judge queue filters protected roots and connected stored template groups, withholds model scores and weak verdicts, and excludes historical raw snapshot imports. It still contains local text and images from other sources. Use only approved local materials. Submit verdicts with the exported batch ID. Membership and split eligibility are checked again on ingestion. Re-export any old pending batch under the new rules.

For a trusted train fixture, use `python -m benchmark.explore_corpus.train_ranker --review-template EXAMPLE.explore.json` with a real eligible filename. The adjacent `.review.json` binds the review to the exact source bytes. Set reviewer and task_id to local identifiers. Use positive_indices and negative_indices for independently reviewed choices in the original zero-based order. Never infer negatives from untried actions. Leave unresolved candidates out of both lists. A blank template is ignored. An incomplete edited review, overlapping indices or stale digest fails validation.

Coverage reports all eligible rows at 20, 80, 200 and uncapped. Hit rate uses only pages with a reviewed positive. Recall measures the fraction of known positives retained. Neither measures missing extraction. Unknown candidates contribute page context but no gradient. Only mixed reviewed sets teach pairwise preferences. The CLI runs a synthetic smoke test by default. Explicit `--out` requires reviewed pairs and a new experimental path. Shipped weights remain separate. Never use synthetic validation as a release result.

## V4 · owned Clearcote decision experiment

Run from the repository root. Requires the installed Clearcote executable discovered by the engine and Python Patchright. There is no browser fallback or external URL argument. A temporary loopback server supplies all pages and small inert ZIPs. No user browsing data or sign-in is involved.

```powershell
python -m benchmark.explore_corpus.lab.run --seed 17 --repeats 3
$env:MOSSDL_TEST_CLEARCOTE_LAB = '1'
python -m unittest discover -s tests -p 'test_lab_*.py'
```

Each seed shuffles controls. Six goals × two page types × two policies give 24 browser attempts per seed, plus six direct catalog checks. A fresh context visits a flat page or a JavaScript release → platform → architecture → format interface. Both run in real Clearcote. The flat case does not measure HTTP-only performance. The shipped model is evaluated on rendered controls alone with no production blending. The goal comparator applies typed compatibility before choosing by score. These comparisons test one controlled interface family.

The default root is `.data_factory/lab/`. Use `--root PATH` for another experiment database. Each attempt is recorded in `trajectories.sqlite` before navigation. Each observation and choice commits before interaction. A transition follows, then a separate terminal verdict. A missing terminal after process loss means interrupted. The experiment stops on runner errors. Use `History(path).replay(attempt_id)` in `benchmark.explore_corpus.lab.history` to read an ordered record. Replay retrieves recorded state without operating a browser.

Each `runs/<run_id>/` contains the run manifest, `summary.md`, `report.json` with attempt IDs and verification evidence, and `decisions.jsonl`. The exporter validates observed option order against the seeded graph before assigning zero-based valid sets by reachable digest. Only `inputs` are policy inputs. Preserve `targets`, `lineage` and `observed` separately. Use only answerable rows for preference experiments. Unknown intermediate choices on clarification and deferral requests are terminal_only. A wrong early choice can make an artifact unreachable. Do not manufacture preferences in those states. The full set belongs to one development family, including repeats and both mirrors. Never mix these rows into release evidence.

The Node.js starter metadata is for projection tests only. No Node.js installers are fetched. SampleApp artifacts contain a plain text fixture record. The verifier checks pinned bytes, missing parts, duplicates and extras. The adapter does not record general browsing or change the production follower.

## Publisher metadata pilot

Use `python -m scripts.data_factory.sources.pilot --fetch` to fetch the bounded Awesome Python and PyPI metadata pilot. Omit --fetch to use the last cached revision or supply --revision with a recorded manifest digest. Raw metadata stays in the local ignored .data_factory/publisher/objects directory. The six package names and two versions per package are an explicit allowlist. Directory links are parsed for context and repository identity, never visited. The two PyPI surfaces share provenance. Matching size and SHA-256 metadata supports selection labels only. The pilot never downloads distributions. Preserve separation between catalog, requests and verifier_only in each dataset revision.

## V5 Clearcote collection and audit

The local 96-site master has 194 hops and 29,639 candidates. Of 193 labeled decisions, 136 mark multiple controls valid. Only 171 decisions yield any valid-versus-decoy pairs. The ten largest contribute 67,042 of 132,317 pairs. Forty of 2,383 positives are hidden or disabled at observation time. Review them for waits or stale labels. Keep this agent-labeled pool separate from verified supervision. All 69 download or provider records flag one link each as verified, but none of the 105 links has a payload digest. These records alone cannot establish mirror equivalence. Do not retroactively attach new context to old snapshots.

Use **step_click_clearcote** for explicit click paths and **capture_url_clearcote** for the automatic follower. Both emit optional pre-click **context_v1** on all controls and bounded post-click **network_v1** on the hop. The latter records response category, HTTP status, redirect and attachment evidence, plus download events and engine file probes. Events are temporal evidence. Background traffic may coincide with a click. No bodies, cookies, raw headers, URLs or surrounding HTML are included in these two fields. Existing trajectory text, paths and filenames can still be sensitive. Keep JSONL and SQLite local.

For live, goal-specific paths, call `step_click_clearcote(url, [], choose=choose, max_steps=10)`. The synchronous callback receives the step number, current URL and raw candidate list. Return the original integer index of one visible enabled control or `None` to record a stop. The browser checks the URL and control identity again in the same JavaScript turn as the click. A changed target records a stop with no chosen index. Each alternate path needs a new context and shard. Preserve the pinned goal, tried controls and stop reason outside the capture.

Use `ready_selector` for an initially delayed control and `extra_selector` for a site-specific opener. Record custom selectors in local notes and check production extraction parity before using those decisions. Standard disclosure summaries and data-toggle controls use the shared extractor. Opt in to `follow_popup=True` to follow a single new tab matching the chosen link host. Verify the actual destination and artifact separately. A provider handoff, gate, timeout, wrong item or exhausted route does not establish mirror equivalence.

Count distinct reviewed decisions and pairs separately from candidate appearances. Use `FeatureShard.reviewed()` with snapshot-bound reviews. A platform mismatch only applies to the pinned platform. Keep route-availability reviews separate from file-identity reviews and keep unchecked controls unknown.

Automatic capture, inspection and explicit paths share a 30-second verification budget per attempt. Clearcote waits for browser checks and tries the supported Turnstile checkbox once per encounter in the current tab. Use `--headed` to complete interactive checks yourself and `--verification-ms 90000` for more time, or zero to stop immediately. The Python equivalents are `headless=False` and `verification_ms`. The adversarial export keeps its fixed gate fixture at zero. A widget that stays visible can still time out.

Inspect `terminal.route_summary.notes` for verification events. Unresolved challenges end at `captcha_gate`, mandatory sign-in at `login_gate`, and detected payment, access, removal or ad gates at `blocked_gate` with a reason. Inspection reports the gate and returns no clickable candidates while blocked. A cleared gate only means navigation can resume. Keep replay shards separate from baseline captures.

**extract_context_features** appends a presence flag and 13 ordered measurements to the original 36 inputs. It excludes network events and outcomes. The features summarize nearby headings, siblings, lists, tables, dialogs, size, platform and related cues. Compare with the 36-input baseline on the same recaptured pages. Group by registrable domain and shared template or content family, weight decisions equally within domains, and report top-one success against any reviewed valid choice. Report verified file delivery separately. Never treat untried links as negatives. Keep pinned goals distinct across version, platform, architecture, package part and format.

For mirrors, run one explicit path per candidate in a fresh context. Supply a trusted **payload_verifier** that independently checks the target. **verified_mirror_labels(attempts, expected_sha256=..., position=...)** combines matching snapshots with a common pinned payload for review. Matching verified routes tie for first. Other routes remain unknown. A provider match only identifies the handler. Without a verifier, a file signal yields **observed_download**. The local fixture oracle uses its own known route-to-bytes map. Generated fixtures are development-only. The existing review and split rules still apply before training.

Run the local browser checks in PowerShell with `$env:MOSSDL_TEST_CLEARCOTE_V5="1"` and `python -m unittest discover -s tests -p "test_v5*.py"`. Use `python -m benchmark.explore_corpus.v5_agent_harness --adversarial` to export owned fixtures under .data_factory/v5.

### Site completion is independent of a trajectory ending

Run `python -m benchmark.explore_corpus.v5_completion .data_factory/v5/phase3_completion_32 --write-report` from the repository root. This atomically refreshes completion.json with an open-site queue. Exit 0 requires every assignment to have an approved delivery, file response or unavoidable gate. Exit 1 with a JSON report means work remains. Treat validation exceptions as a broken batch. Use one fresh single-record JSONL shard per attempt in this directory. Keep the original assignment list in `manifest.json` under `assignments` by group. Never drop a site to improve the denominator. Distinct attempts can share a record ID, particularly on zero-click gates. Deduplicate before any training.

Each worker keeps a local `*_sites.json` mapping its domains to an exact `goal`, `branches` with route, outcome and evidence, and `next_step`. Pin every required artifact in `parts` for a multipart goal. Reproduce partial routes, diagnose missing controls and enqueue every viable alternate before stopping. Use `observe_page` to inspect transient visible text before selection. Save only relevant evidence, never cookies or session URLs. For a session-bound file use an async `session_verifier(result, context, page)` inside the existing browser context. Compare the full payload to an independently pinned digest and byte count. Keep only the proof.

Astra reviews each site separately. Only approved decisions go in local `approvals.json`, keyed by domain with `decision`, `reviewer` and `reason`. Claiming a gate requires direct evidence that it is mandatory for this exact item across all routes. A login prompt on an unrelated page or one missing mirror cannot close the site. Revisit inconclusive gates without defeating access restrictions.

- `verified_delivery` binds the exact shard bytes via `shard_sha256`, `record_id` and a local `proof` JSON filename. The proof records goal, source, filename when different from goal, record_id, expected_sha256, measured_sha256, expected_size and measured_size. For multipart downloads put one such binding per required artifact in the approval's `parts` array.
- For response-only reviews use separate `response_reviews.json` keyed by site with decision `verified_file_response`, reviewer, reason, goal, filename, size_bytes, record_id and shard_sha256. Review the actual target association and size plausibility. The checker requires a matching click, eligible network evidence and exact response fields. A response review never modifies a raw terminal, proves integrity or creates training labels. Byte verification takes priority.
- `unavoidable_gate` binds the same goal, `all_routes_checked` set to true, and a `gates` list containing route, kind, direct evidence and shard_sha256 covering every route and capture. The checker rejects a CAPTCHA timeout, generic error, budget limit, provider handoff or unverified file response as proof. A new unresolved attempt invalidates gate coverage.

The checker validates evidence bindings. The independent reviewer must verify the reference source, claimed file identity, mandatory nature of a barrier and coverage of alternatives. Open work remains on the next run, even if a worker reached its time limit.

### Appending and preparing V5 features

Keep the raw trajectory format. Use one new JSONL file per batch and writer under .data_factory/v5. For custom FMHY collectors, open `with CaptureShard(path) as shard:` from v5_dataset and call `shard.append(record)` as each attempt finishes. The built-in convoluted batch does this automatically. The file is exclusive and ordered by completion. Each append validates and syncs one complete line. A failed batch leaves completed records in place. Check the last line after a hard interruption and continue remaining sites in a new shard. Deduplicate across shards before fitting. Never concatenate the master with its constituent shards.

With NumPy installed, run `python -m benchmark.explore_corpus.v5_cache path/to/finished.jsonl` with one or more completed train shards. Each gets a local .npz file under .data_factory/v5/features. Changed shard bytes or feature source invalidate that shard's cache. Reuse one fresh split audit per batch. Cache hits recheck current site and root blocks. The cache contains a float32 matrix and group metadata. It excludes labels, post-click features and pair expansions. Treat local caches as trusted, disposable files.

For offline experiments use `v5_cache.load_shard(path)`. Each group identifies the record, hop and row range. Bind each trusted review to the group's snapshot_sha256, derived from the exact JSONL line and zero-based hop position. Use reviewer, task_id, positive_indices and negative_indices as in the existing reviewed loader. Indices are zero-based positions in the full original candidate list. Store reviews separately by digest. The reviewed(reviews) iterator yields only explicitly reviewed rows with both classes present. Fit grouped decisions only after cross-shard identity checks. The current production trainer remains separate.
