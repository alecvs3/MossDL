# MossDL lightweight browser program

**Design proposal • 11 December 2026 • Windows x64 first • reference tree 4ac3c7f**

The goal is the smallest *complete user journey* from installing MossDL to finishing a browser-assisted download. A small ZIP that needs a second browser, a large driver, repeated downloads or an unusable verification window can lose that race.

**Recommendation.** Measure the current slim packages first. Prototype a one-engine install with an explicit second-engine choice, then a smaller independently built Chromium candidate. Keep the existing Gecko package as a compatibility control. Decide whether a maintained fork is worth funding only after an update rehearsal. No additional browser should be required for ordinary direct transfers.

This is a plan and an archive inventory. No new runtime has shipped. No live challenge system was tested. Only the Windows archive sizes below have been established for the pinned inputs. Budgets, dates and cut lines below are proposed engineering decisions.

## Read by decision

| Question | Working document |
|---|---|
| How much is left to cut, and where? | [Pinned ZIP index data](windows-x64.json) and the analysis below |
| How do we build our candidate and keep it small? | [Engineering work packages](engineering.md) |
| How do we compare products, rerun a trial and decide a winner? | [Benchmark protocol](protocol.md) |
| What have other projects tested, and what can we responsibly infer? | [Research and verification lab](research.md) |
| What exactly runs in the lab? | [Case register](cases.csv) with identifiers, lanes, acceptance criteria and required evidence |

The case register defines **120 planned checks** (101 offline, 11 provider test-mode, 8 human). Of those, 92 are proposed P0 release gates within their applicable scope. [Start with the minimum run](protocol.md#first-run-and-gate-assignment) before committing to a browser fork.

## 1. Establish a credible starting point

The installer selects files from a remote ZIP. These are different quantities, all in **MiB** (1,048,576 bytes). The app currently labels several binary measurements MB.

| Windows x64 input | Entire upstream ZIP | Kept / omitted files | Compressed payload retained | Previous range fetch reported | Unpacked retained files |
|---|---:|---:|---:|---:|---:|
| [Clearcote 151.0.7922.108](https://github.com/clearcotelabs/clearcote-browser/releases/tag/v0.1.0-pre.25) | 194.9 | 25 / 657 | 157.8 | 158.3 | 329.6 |
| [Camoufox 159.0 beta 43](https://github.com/daijro/camoufox/releases/tag/v159.0-beta.43) | 1,266.4 | 54 / 2,185 | 162.8 | 163.4 | 379.9 |
| Both, computed before rounding where possible | 1,461.3 | 79 / 2,842 | 320.6 | 321.7 | 709.4 |

The range column comes from prior local installer logs for these filenames. It counts ZIP data reported by the reader, excluding protocol overhead and the initial probe. It is separate from the new index inspection. Download retries, full-file fallback, caches, shared Node runtime, profiles, app files and update staging change the real user cost. Disk allocation can differ from summed file lengths. Prior wizard numbers 210 and 170 were static estimates.

**Reproduce the inventory.** Look up the exact release tag and asset ID in the JSON. Compare the published size and digest fields. Use the route-aware reader in [remote_zip.py](../../engine/remote_zip.py) to probe and read the final 512 KiB, then parse the ZIP directory. Both directories fit. Exclude directories and apply [is_clearcote_stripped_member](../../engine/clearcote_manager.py) or [is_stripped_member](../../engine/camoufox_manager.py) to each original path. Sum compress_size and file_size separately. Retain the ten largest entries by file_size. This reads metadata, never executes an asset and cannot verify a whole-archive digest. Re-run on each OS, architecture and release. Compare to fresh extraction before promoting any figure to a product label.

### What limits further gains?

| Retained content | Compressed MiB | Unpacked MiB | Implication |
|---|---:|---:|---|
| Clearcote chrome.dll alone | 125.0 | 278.9 | 84.6% of installed files by size. For a 20% disk reduction this binary or its storage representation must change. |
| Remaining Clearcote files | 32.8 | 50.7 | Includes executable, ICU, graphics and essential resources. This is an upper bound, not a removal list. |
| Camoufox xul.dll and both omni.ja files | 139.3 | 318.9 | 84.0% of retained bytes. Profile the engine and packaged resources separately. |
| Remaining Camoufox files | 23.6 | 61.0 | Includes graphics, codecs and runtimes. Small deletions can have large compatibility costs. |

Repacking the same compressed payload perfectly, even eliminating every gap and header, would recover only about **1.1 MiB** across both prior transfers. A different codec can change that bound. A more important reason to test a single artifact is fewer requests, simpler authentication and resume. Do not carry forward the earlier speculative 100–140 MB build estimates as achievable targets.

### Three different product outcomes

1. **No browser needed.** Keep ordinary download startup free of extra browser downloads, browser processes and eager Python initialization. Show an explicit install choice on the first feature that requires it.
2. **One browser enough.** With Clearcote alone, defer about 163.4 MiB of initial transfer and 379.9 MiB of files. With Camoufox alone, defer 158.3 and 329.6 MiB. Retain explicit choice of either, both or neither. This is deferral, with no per-binary shrink.
3. **Both needed.** Use byte-level reduction, shared driver accounting, streaming installation and incremental upgrades. A user keeping both engines is a first-class acceptance case.

Model adoption with p, the fraction of initial Clearcote installs that later add Camoufox during the observation period. Ignoring updates and shared costs, expected browser transfer is 158.3 + 163.4p MiB. At p = 0.25, the estimate is 199.2 MiB. At p = 1 all initial savings disappear. Repeat with the engines reversed. Use controlled cohorts or voluntary aggregate data, never domain histories.

## 2. Objectives and proposed go/no-go rules

Order the decisions. Correctness, isolation and security are hard gates. Then minimize total resources for each workflow. Report candidates on a Pareto frontier where no other passing build improves every measured cost.

| Gate | Proposed decision rule |
|---|---|
| Product safety | Zero sandbox downgrades, route escapes, cross-request data leaks, unsigned substitutions, secret-bearing reports, silent installs or false successes. One confirmed incident stops promotion. |
| Critical features | Pass every applicable P0 in the release scope. Identify every skip and unsupported capability. An unavailable essential interactive path disqualifies a sole-engine candidate. |
| On-demand prototype | Zero new browser assets on direct-only runs. Save at least 40% of browser-only first transfer and unpacked bytes in the one-engine flow vs both. Publish eventual totals too. |
| Repack prototype | Keep only if ≥10% fewer transferred bytes or ≥20% faster median ready time on a declared network profile, with no material peak cost transferred to disk or memory. |
| Custom build | Require ≥20% lower unpacked bytes **or** ≥15% lower transfer **per equivalent engine** vs the best passing slim control. No >5% growth in the other. Reassess after the next upstream update. |
| Runtime | No >10% regression in p95 machine time, peak private memory or CPU per completed workload. Target ≥20% improvement in at least one for a runtime-only change. Check constrained machines separately. |
| Lifecycle | Meet the idle cleanup deadline, survive interrupted updates, restore a known-good supported release, and reproduce from clean inputs. Two maintainers must independently run the release procedure before a public fork. |

For perspective, the disk cut line would be about 263.7 MiB for Clearcote and 303.9 MiB for Camoufox. This is a funding threshold, not a prediction. Revisit percentages after a blind pilot measures variance and before seeing candidate rankings. Record all changes.

## 3. Delivery sequence

Work estimates are rough engineering effort assuming access to build machines. They exclude legal review and waiting for the next upstream release. Assign each role to an actual maintainer before work begins.

| Phase | Owner and effort | Dependencies | Evidence required to leave phase |
|---|---|---|---|
| 0. Freeze inputs | Release + QA, 2–3 days | None | Exact asset manifest, license and notices inventory, driver versions, baseline case coverage, reproducible inventory |
| 1. Fix measurement | Engine + QA, 3–6 days | 0 | Negative launch test fails correctly, isolated runner, machine-readable reports, no fallback misattribution |
| 2. Establish controls | QA + performance, 4–8 days | 1 | Full and slim paired runs, failure classifications, variance pilot, retained sample report and fixture hashes |
| 3. Lower first-use cost | Desktop + engine, 3–6 days | 1–2 | Optional downloads, accurate previews, interrupted install recovery, direct-only and both-engine paths |
| 4. Packaging trials | Rust + release, 1–2 weeks | 0–2 | Per-codec matched inputs, authenticated install, peak-space traces, update and rollback comparison |
| 5. Runtime trials | Engine + QA, 1–2 weeks | 2 | Cold/warm, resource-constrained and long-session results. Can run alongside 4 |
| 6. Source build spike | Browser build owner, 2–4 weeks initially | 2 and clear need after 3–5 | Baseline source build, size map, single-change candidates, independent clean rebuild. Stop if no credible path to threshold |
| 7. Qualify or retire | Release + security + QA, 1–2 weeks per platform family plus update rehearsal | Winning candidate | Full gate report, upstream patch rehearsal, accessible fallback, operational budget, rollback proof |
| 8. Maintain | Named upstream owner and backup, ongoing | 7 | Track releases and regressions continuously, reassess cost every two upstream versions |

### The first review should answer five questions

- Can a broken or unrelated installed browser still appear as success?
- What fraction of cost comes from the driver, verification and temporary copies?
- Which retained resources are actually required on each supported platform?
- Does a smaller candidate still let a person complete every required interactive workflow?
- Is the gain large enough to pay for reliable updates and a second maintained distribution?

**Default decision if the evidence is inconclusive.** Keep the current slim upstream engines and the user’s selection. Retain beneficial measurement and lifecycle work. Defer the fork. No changes to CAPTCHA consent, default browser selection, production traffic, remote publishing or release tags are authorized by this document.
