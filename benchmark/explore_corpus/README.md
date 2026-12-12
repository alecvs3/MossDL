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
