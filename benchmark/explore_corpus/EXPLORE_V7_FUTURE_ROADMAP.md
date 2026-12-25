# Explore V7 Roadmap (Revised Post-V7 Ship Audit · 2026-12-25)

This document is the master V7 architectural & execution roadmap for Explore, updated with the **V7 Tier S / Tier A / V7.2 implementation & promotion (`745990af`)** and the **independent 5-point post-ship audit**.

---

## Post-V7 Ship Audit & Next-Session Action Items (Start Here Tomorrow)

### Verified Wins Currently Shipped (`745990af` in `transfer-core.exe`)
- **16 `R1` Multi-Route Features (`explore_features_route.{py,rs}`):** Confirmed real lift across both ensembles and tree-only retrains (`V5 NDCG 66.1 → 69.4%`, `HTML NDCG 82.2 → 85.0%`, both 95% CIs strictly > 0; zero-padding leak fixed).
- **Rust XGBoost Strict-`<` Binary-Split Bugfix (`explore_gbdt.rs`):** Fixed `<=` vs `<` for `version >= 2` XGBoost JSON dumps (had silently broken `1,030/2,153 = 47.8%` of V7 splits and `36.4%` of V6.2 splits).
- **Production Results (`transfer-core.exe`):** `ranking_gate` `603/690` right-first (`+10` vs V6.2), `7,263` links shown (`-19.7%` clutter); `own_open` `7/7` right-first, `28/28` (`100%`), `0` wrong, `0` faults; `hidden` `19/27` right-first, `12/14` stars right.

### Verified Issues Found in the Audit (Fix First Tomorrow)
1. **Remove hardcoded `-2.5` self-loop penalty (`explore_ranker.rs`) & soften `_is_self_loop_anchor` (`button_follower.py`):**
   - Verified: `4` hops in `test_v5` have a valid positive with `is_self_url == 1` (`3` hops where *all* positives are `is_self_url == 1` — JS-bound same-URL download triggers). Hard-penalizing all self-URLs dropped multi-hop Top-3 from `19/36 → 15/36` (`-4` journeys). Let `is_self_url` act as a learned feature in the 84-feat model instead of a blanket `-2.5` hammer; in `button_follower.py`, only reject self-loop `<a>` links that lack JS download/action triggers.
2. **Test M1-Only (84-feat) vs M1+M2 (`80/20`) on `release_score` (`open`, `own_open`, `hidden`) & `ranking_gate`:**
   - Verified 3-seed M1-only (84-feat, zero neural net) beat every M1+M2 variant on V5 multi-hop (`10/36` Top-1, `20/36` Top-3 vs `6/36`, `19/36` for `A1`), while M1+M2 won HTML Collection Recall (`82.86%` vs `77.47%`). Decide cleanly whether to keep `80/20`, raise `alpha_m1` (`0.85–0.90`), or use M1-only for route-heavy pages.
3. **Return to the Live-Site End-to-End Matrix (Stop Recycling `v6_manifest` Test Split):**
   - `v6_manifest.json` (`123` V5 hops with empty `page_title`, `112` HTML pages) has now been evaluated across V6.3, Tier S, Tier A, V7.2, and final export (`A5` was added after viewing `A1`'s test score). Treat it strictly as a **development benchmark** going forward.
   - Run fresh **15–20 unseen live-site end-to-end matrix rounds** (fetch → DOM clean → rank → click-through → solver → verified file delivery, capturing native 4-level traces with real `page_title` + Rust O(N) card headings).
4. **Do NOT trust offline VOI numbers:**
   - Offline VOI in `v7_train_tier_a.py` / `v72_multiroute_train.py` read the ground-truth label (`obs_ok = h["y"][rep] > 0.5`) — an **oracle upper bound**, not a real HTTP peek — and fired on only `0` V5 / `1` HTML pages in `A5`. Only evaluate VOI with real live HTTP peeks.

### Mandatory Adversarial Checklist Before Reporting Any Future Explore ML Results
- Always include the simplest baseline (**M1-only**) in the same comparison table.
- Always compare against the **best prior saved report** (e.g. original Tier S `17/36` multi-hop Top-3), never only a weaker local rerun (`A0` `12/36`).
- Before hardcoding *any* rule or penalty, print `((y > 0.5) & rule_fires).sum()` on `train`/`val` to measure positive collisions.
- Never put simulated/oracle metrics in real benchmark tables without explicit `[ORACLE CEILING]` labeling.
- Never add or select a model variant after viewing the held-out test split.

---

## V6.3 Empirical Baseline (Completed 2026-12-25)

| Area | Verified V6.3 Outcome | Implication for V7 |
|---|---|---|
| **Frozen Manifest & 3-State PU (`v6_manifest.py`)** | `bcacfe3d8e99e3cc` (`0` trajectory/entity/external leaks); sibling-masking protects `7,080` unexplored mirrors/episodes | Keep as immutable dev benchmark; add sealed 200+ journey vault (Track #8) |
| **Native 4-Level Capture (`v5_hop_recorder.py`)** | Live append-only SQLite schema for `G_0`, `D_t`, `C_i`, `L_i`, `page_state`, `candidates_digest` | All new traces & random-site audits automatically feed V7 |
| **Context-Aware `F6` (OS + arch) & `S1/S2`** | Cuts HTML FP/page by **44–50% at matched 70% recall** (`3.90 → 1.94–2.17`); HTML PR-AUC `37.5% → 48.7–52.6%` | Strongest accuracy ROI came from explicit artifact/user context |
| **ISAB $M=16$ (`v6_isab.py` + Rust v2)** | Beat Full Attention on V5 (`+2.6–3.8 pp` NDCG), `2e-6` Python↔Rust parity, **`9.6×` faster at `N=2000`** (`478 ms → 50 ms`) | Keep ISAB as default neural set backbone; defer hybrid local/global (Track #6) |
| **Ettin-32M INT8 (`S3–S6` ablation)** | **Definitive NO-GO** (`-1.87 pp` Top-1, `-0.36 pp` NDCG vs 64-feat zero-LM stack; `70.6 ms/top-12`, 31 MB) | Retire general-purpose LM rerankers; pursue DOM container & journey context instead |
| **Candidate Retrieval (`Top-24` recall)** | **`98.21%`** any-positive recall (110/112 unseen HTML pages; `94.64%` at Top-12) | Retrieval is mostly solved; bottleneck is **discrimination, abstention, and multi-hop (~42%)** |
| **Calibration & Empty-Page Stress Test** | Balanced `95–100%` → `60.6%` precision; removing labeled positives still leaves `77.5%` ≥ 70 / `50.5%` ≥ 90 | **Top V7 priority:** separate Visibility/Confidence/Automation (#12) + `P_answerable` (#3) |
| **RTX 4060 GPU Training (`scripts/ml_python.py`)** | Vectorized VRAM-resident BF16 training (`58.4s` for 4 models; `~12s` per M2/ISAB model) | Use `python scripts/ml_python.py -u -m ...` for all V7 training & sweeps |
| **Production Weights Status** | Verified 54-feat V6.2 weights held active (64-feat `V6.3_B` lifted 837-page gate `593→601` & `own_open 28/28`, but trailed on `hidden` `61/100` vs `91/100`) | Promote V6.3/V7 weights only once matched-recall & `hidden`/`own_open` criteria clear |

---

## Execution Order (Revised Priority Tiers)

### Pre-V7 Gate — 10–15 Random-Site Discovery & Failure-Class Audit (Run First)
Before freezing V7's schema or retraining, run a single time-boxed pass across **10–15 genuinely diverse unseen sites** (software releases, media/episode indexers, multi-hop lockers, mod hubs, directory listings, plus **2–3 genuinely empty / login / article-only pages**):
- Classify every failure by layer (`extraction` · `representation` · `supervision` · `decision_policy` · `presentation` · `provider` · `gate`).
- Fix only **general** upstream extraction/DOM/UI-policy bugs (with paired-opposite unit tests; zero site-specific ranking hacks).
- Record all runs via native 4-level capture (`v5_hop_recorder.py`) to immediately seed V7's negative-only and multi-hop data.

### Tier S — Start Immediately (Highest Product Impact)
1. **Track #12 — Separate Visibility, Confidence & Automation Policies** *(UI + decision policy; stops `70%` score inflation)*
2. **Track #3 — Page-State Classifier & Answerability / Abstention Head ($P_{\text{answerable}}$)** *(fixes empty-page overconfidence)*
3. **Track #9 — Richer DOM Container, Card & Variation Context ($V_{\text{anchor}} / V_{\text{context}}$)** *(supplies context missing from terse buttons & episode cards)*
4. **Track #10 — Unified Evidence → Learned Ranker → Explicit Decision Policy** *(stops downstream heuristics from fighting the ranker)*
5. **Track #8 — Sealed End-to-End Multi-Hop Journey Benchmark** *(directly measures the ~42% multi-hop delivery gap)*

### Tier A — High Value (After Tier S Foundation Lands)
- **Track #1** — Relationship Modeling & Submodular Set Selection (mirrors, collections, multipart, variants)
- **Track #2** — Multi-Factor Utility Decomposition (`Relevance × Action Utility × Deliverability`) & Lookahead
- **Track #5** — Evolving Multi-Hop Goal State ($G_t$)
- **Track #11** — Goal-Conditioned Document Role Taxonomy (start with 5–6 roles)
- **Track #13** — Smoothed Cross-Page Template & Boilerplate Detection ($\hat{B}(u, d)$)
- **Track #14** — Budgeted Value-of-Information (VOI) 1-Hop Lookahead & Anti-Whack-a-Mole Discipline

### Tier B — Defer Until Measured Failures Warrant It
- **Track #4** — Multilingual & Cross-Script Semantic Models *(collect specific multilingual failure clusters first)*
- **Track #6** — Hybrid Local-Group + Global-Summary Set Architecture *(ISAB $M=16$ already scales cleanly)*
- **Track #7** — Alternative GBDT Production Backends (CatBoost / LightGBM) *(XGBoost is not the bottleneck)*

---

## Detailed Track Specifications

## 1. Learned Pairwise Relationship Modeling & Submodular Set Selection

- **Problem:** A single `col_logit` and binary positive count (`>= 2` / `>= 3`) conflates distinct multi-link relationships:
  - **Interchangeable mirrors** (3 hosts for the same file → pick best, retain fallbacks)
  - **Complementary collection members** (12 episodes → preserve all 12)
  - **Required multipart volumes** (`.part1.rar` .. `.part5.rar` → completeness constraint)
  - **Mutually exclusive variants** (Windows / Linux / macOS / x64 / arm64 → pick intended variant)
  - **Optional additions** (subtitles, language packs, bonus OST → surface as optional)
  - **Versions & duplicates** (`v1.0` vs `v2.0`, duplicate button + anchor pointing to same file)
- **Target Formulation:**
  - Predict pairwise relation $P(r_{ij} \mid x_i, x_j, G)$ over plausible deterministic candidate groups, where $r_{ij} \in \{\text{mirror}, \text{member}, \text{required-part}, \text{variant}, \text{duplicate}, \text{unrelated}\}$.
  - Optimize displayed set utility with diminishing returns over mirrors plus a completeness constraint for required parts:
    $$U(S) = \sum_{g \in \mathcal{G}} w_g \max_{i \in S \cap g} p_i - \lambda \sum_{i \in S} c_i$$
- **Why Deferred from V6.3:** Pure-Rust deterministic entity resolution in `src-tauri/crates/transfer-core/src/transfer_core/explore_ranker.rs` (`PayloadRole`, `MirrorCluster`, `LogicalPayloadGroup`) already handles mirror grouping, multipart sets, and optional packs, and current test sets only have ~22 browser / ~46 HTML collection pages—insufficient to supervise a 6-class neural relation model.
- **Trigger to Start:** ≥ 250–300 verified multi-positive pages annotated with explicit pairwise/group relation types, or recurring deterministic grouping failures that rule refinements cannot cleanly fix.

---

## 2. Multi-Factor Utility Decomposition (`Relevance × Action Utility × Deliverability`) & Lookahead

- **Problem:** A scalar score cannot cleanly separate:
  - **Relevance** $R_i = P(\text{matches goal} \mid X)$ (high for both the movie file and a movie screenshot)
  - **Action utility** $A_i = P(\text{advances journey} \mid X)$ (high for a generic `"Continue"` button, low for a screenshot)
  - **Deliverability** $D_i = P(\text{successful delivery} \mid X, \text{route})$ (low for a dead/paywalled mirror)
- **Target Formulation:** Supervised expected-utility scoring for automatic navigation (kept strictly separate from deterministic security/safety rules):
  $$U(a_i) = \mathbb{E}[V(s_{t+1}) \mid s_t, a_i, G] - \lambda C(a_i) - \mu R_{\text{risk}}(a_i)$$
  where $V(s_{t+1})$ estimates downstream journey value, $C(a_i)$ penalizes extra hops/wait time, and $R_{\text{risk}}(a_i)$ penalizes ad/dead-end risk.
- **Why Deferred from V6.3:** M2 already separates `negative` / `payload` / `route_control` via `role_logits`, and current V5 shards lack enough verified multi-hop failure, dead-mirror, and step-cost supervision to fit $V(s_{t+1})$ reliably.
- **Trigger to Start:** ≥ 1,000 complete recorded multi-hop journeys (from V6.3 native 4-level capture) containing explicit terminal outcomes, dead-mirror tags, and hop-latency measurements.

---

## 3. Full Learned Page-State Classifier & Abstention Head ($P_{\text{answerable}}$)

- **Problem:** Training exclusively on pages with at least one positive candidate teaches the ranker that *every* page has a winner, leading to false positives on empty pages, ad-only pages, loading states, and verification/login gates.
- **Target Formulation:** Add a page-level answerability head $P_{\text{answerable}} = P(\exists i : Y_i = 1 \mid D, C, G)$ and a 7-way page-state classifier (`direct_downloads`, `intermediate_nav`, `collection`, `verification_gate`, `waiting_loading`, `no_useful_candidate`, `ambiguous`), evaluated via risk–coverage curves and empty-page false-positive rate.
- **V6.3 Evidence & Status (Tier S):** Native `page_state` logging landed in V6.3 Phase 1 (`v5_hop_recorder.py`), and the Phase 5 empty-page stress test confirmed the urgency (`77.5%` of HTML and `79.5%` of V5 pages still emitted a `>= 70` winner—and `50.5%` of HTML emitted `>= 90`—when labeled positives were removed). Do **not** dump the noisy 744 skipped V5 hops directly into negative training.
- **Trigger to Start:** Collect ≥ 200 cleanly audited non-positive pages (starting with the pre-V7 random-site audit) distinctly labeled as `genuinely_empty`, `verification_gate`, `waiting_js`, or `ambiguous` (strictly excluding capture errors/timeouts), then factor final confidence as $P(Y_i=1\mid X) = P(A=1\mid X)\,P(Y_i=1\mid A=1, X)$.

---

## 4. Multilingual & Cross-Script Semantic Understanding

- **Problem:** ASCII/Latin lexical overlap and character trigrams cannot match alternate-script or translated titles (e.g., `進撃の巨人` ↔ `Shingeki no Kyojin` ↔ `Attack on Titan`).
- **Target Formulation:** Compact multilingual bi-encoder / cross-encoder (or curated/romanized alias normalization) evaluated specifically on a multilingual + transliterated title slice.
- **V6.3 Evidence & Status (Tier B — Deferred):** V6.3 Phase 4 conclusively ruled out English Ettin-32M INT8 (`-1.87 pp` Top-1, `70.6 ms/top-12`, 31 MB) over our 64-feature pure-Rust `F0–F6 + S1/S2` stack. Do not add another general-purpose LM; revisit multilingual matching only if non-Latin/transliterated failures accumulate.
- **Trigger to Start:** Measured failure cluster on non-Latin / translated release pages in live `own_open` or user traces.

---

## 5. Evolving Multi-Hop Goal State ($G_t$)

- **Problem:** When a journey starts at a broad directory (`Software Directory → Video Editors → Blender → Blender 4.5 → Windows Installer`), the hop-0 goal $G_0$ is too coarse; intent sharpens over hops, yet an ad redirect must not overwrite the established goal.
- **Target Formulation:** Maintain both original anchor $G_0$ and cautiously updated state $G_t = f(G_0, G_{t-1}, D_t, a_{t-1})$ with drift-rejection checks.
- **Why Deferred from V6.3:** V6.3 starts by natively recording $G_0$, every hop's $D_t$, and the chosen action $a_{t-1}$—providing the raw trajectories needed before designing a stateful goal-update model.
- **Trigger to Start:** ≥ 200 multi-hop directory-to-installer trajectories captured with V6.3 native 4-level logging.

---

## 6. Hybrid Local-Group + Global-Summary Set Architecture

- **Problem:** Even with Inducing-Point Set Attention (ISAB, $M \in \{8, 16, 32, 64\}$), dense multi-product pages with 30+ distinct items and mirrors might benefit from exact local self-attention inside each sibling/template cluster combined with global page summary tokens.
- **V6.3 Evidence & Status (Tier B — Deferred):** V6.3 Phase 3's unconfounded 2×2 ablation confirmed standard ISAB ($M=16$) already beats Full Attention on V5 (`+2.58` to `+3.78 pp` NDCG) with `9.6×` pure-Rust speedup at `N=2000` (`478 ms → 50 ms`).
- **Trigger to Start:** Measured ISAB capacity regressions on dense multi-product pages (`>= 30` distinct products) in V7 evals.

---

## 7. Alternative GBDT Production Backends (CatBoost Oblivious Trees / LightGBM)

- **Problem:** CatBoost (`YetiRank` / `QuerySoftMax`) uses symmetric oblivious trees that regularize small-to-medium LTR datasets strongly and evaluate branchlessly in Rust; LightGBM (`lambdarank` / `rank_xendcg`) offers fast leaf-wise NDCG optimization.
- **V6.3 Evidence & Status (Tier B — Deferred):** V6.3 benchmarked `XGBoost rank:pairwise` vs `rank:ndcg` (`rank:pairwise` won HTML PR-AUC `48.7–52.6%` vs `47.5%` and produced smoother Platt calibration). XGBoost is not our bottleneck.
- **Trigger to Start:** XGBoost saturates on V7's richer container/page-state features and offline benchmarks show a consistent `> +1.5 pp` NDCG@10 lift from CatBoost or LightGBM across 3+ seeds.

---

## 8. Large-Scale Sealed End-to-End Journey Benchmark (200+ Journeys)

- **Problem:** A 30–50 trace sealed set is great as a sanity check (1 page = 2–3 pp) but cannot statistically power small 1–2 pp model differences or measure full multi-hop journey success rate and excess clicks with tight CIs.
- **Why Deferred from V6.3:** Requires ongoing native 4-level trace collection over time.
- **Trigger to Start:** Accumulate continuously once V6.3 Phase 1 native capture is live, sealing batches into an untouched V7 evaluation vault (`>= 200` unseen journeys across unseen domains & templates) tracking **Journey Success Rate**, **Unique Artifact Recall**, **Complete Collection Rate**, **Mirror Redundancy**, **Excess Clicks**, and **Worst-Domain Performance**.

---

## 9. DOM Container, Card Relationship & Variation Features *(Added 2026-12-24 · Critical)*

- **Problem:** Treating a webpage as a flat list of anchors discards unambiguous structure. On repeated-card pages (e.g. `Card → Heading: Episode 1 / Button: HSA 1`), anchor text is identical and uninformative while the parser has already extracted distinct surrounding context (`section_heading`, adjacent card/row labels, URL slug).
- **Target Formulation:**
  - Preserve already-extracted container context (`section_heading`, adjacent card/row text, DOM path) directly into ranker inputs before relying on host lists or keyword patches.
  - Score candidate-pair relatedness over repeated DOM components:
    $$S_{ij} = w_1 S_{\text{DOM}} + w_2 S_{\text{template}} + w_3 S_{\text{destination}} + w_4 S_{\text{container}}$$
  - Measure **anchor-vs-container variation contrast**:
    $$V_{\text{anchor}} = 1 - \text{sim}(\text{anchor labels}), \qquad V_{\text{context}} = 1 - \text{sim}(\text{container labels})$$
    Low $V_{\text{anchor}}$ paired with systematic $V_{\text{context}}$ and distinct destination URLs is strong, host- and language-agnostic evidence of a purposeful collection (episodes, version tables, albums, datasets, drivers, lectures, mods, updates).
- **Near-Term vs. Deferred:** Feeding existing `section_heading` / adjacent labels into `explore_ranker` is ready immediately. Full learned pairwise component graphs depend on Track #1 (`>= 250–300` relation-annotated multi-positive pages).
- **Trigger to Start (full version):** Promote `V_anchor` / `V_context` group features directly in V7 Tier S once Python/Rust parity and domain-grouped bootstrap CIs show lift on unseen templates (starting with container patterns uncovered in the pre-V7 random-site audit).

---

## 10. Unified Evidence → Learned Ranker → Explicit Decision Policy *(Added 2026-12-24 · Critical)*

- **Problem:** Multiple overlapping decision-makers (`heuristic → structural → M1+M2 → mirror promo → control promo → help demotion → bg-media demotion → explore_likely → UI thresholds`) contradict one another. For example, `is_help_page()` returned `true` on tutorial links that still ended up at score `100`, and `engine/explore_likely.py` (`winner.score = max(SHOWN_SCORE, ...)`) could promote a `5%` link to a starred `70%` winner once distractions were removed.
- **Target Architecture:**
  `Raw document → Evidence extraction (structural / semantic / relational) → Unified learned ranker → Explicit decision policy → UI presentation`
  - **Observations over hardcoded conclusions:** Export objective DOM attributes (`is_autoplay_video`, `is_muted`, `is_looping`, `has_controls`, `is_help_link`) as features rather than brittle caps like `if is_autoplay_video: score = min(score, 35)`.
  - Reserve deterministic overrides strictly for genuine invariants: invalid actions, unsupported protocols, explicit security boundaries, and confirmed duplicate identities.
- **Near-Term vs. Deferred:** Stopping `explore_likely.py` from fabricating `70%` winners on low-confidence pages can land immediately. Full retirement of legacy overrides must happen incrementally, measuring each override's marginal contribution on the frozen manifest + paired tests before removing it.
- **Trigger to Start:** Audit the 8 active-mode (`m1_m2`) test failures against `legacy` (separating stale threshold assertions from real regressions) before retiring any override.

---

## 11. Goal-Conditioned Document Role Taxonomy *(Added 2026-12-24 · High)*

- **Problem:** M2's 3-role head (`negative` / `payload` / `route_control`) is too coarse to distinguish tutorials, previews, decorative background media, navigation, auth, and ads. A tutorial link has the same **role** on every page, yet its **usefulness** depends on the user's goal (low for a season download, high when the user wants instructions/tutorials).
- **Target Formulation:**
  $$P(Y_i = 1 \mid G, D, C) = \sum_{r} P(Y_i = 1 \mid r, G, D, C)\, P(r_i = r \mid D, C)$$
  - Full taxonomy: `primary_payload`, `route_control`, `supporting_content`, `preview`, `decoration`, `navigation`, `authentication`, `verification`, `promotion`, `unknown`.
- **Phasing (Data-Budget Constraint):** With current V6 train size (~471 V5 train hops), start with **5–6 well-populated roles** (`payload`, `route_control`, `supporting/help`, `decoration/media`, `nav/auth/promo`, `unknown`) before splitting into 9–10 fine-grained classes so rare roles are not starved.
- **Trigger to Start:** `>= 500–800` reviewed hops carrying explicit role labels (prioritizing `supporting/help` and `decoration/media` distinctions), paired with V6.3 Level-4 goal capture (`G_0`).

---

## 12. Separate Visibility, Confidence & Automation Policies *(Added 2026-12-24 · Critical)*

- **Problem:** `exploreModel.ts` and `exploreView.ts` hide/collapse `low` rows whenever nothing hits `high_utility`, so an explicitly requested crawl can return `0/28` visible destinations even when misleading items are demoted or removed. Ranking confidence should never force the app to inflate a score to `70%` just to make a result visible.
- **Policy Separation:**
  - **Visibility:** Determines whether the user can discover an option. *Invariant: a successful, user-initiated exploration always displays its best cluster / discovered links, even at low confidence.*
  - **Confidence:** Determines how strongly Explore recommends or stars an item.
  - **Automation:** Determines whether Explore acts on a link unprompted.
- **Near-Term vs. Deferred:** Ready immediately as a UI presentation change in `src/figma/pages/explore/` (independent of model retraining); pairs directly with Track #3 (`P_answerable` abstention) so low-confidence pages explicitly say *"No confident download detected — showing possible next steps"*.

---

## 13. Smoothed Cross-Page Template & Boilerplate Detection *(Added 2026-12-24 · High)*

- **Problem:** Site-wide chrome (autoplay background videos, `"How To Download ?"`, `"Watch Video"`, Telegram/homepage promos) often lives outside `<nav>`/`<footer>` and recurs identically across pages of the same domain, while real release links change with the page subject.
- **Target Formulation:** Local, privacy-conscious per-domain recurrence estimate with Laplace/Beta smoothing:
  $$\hat{B}(u, d) = \frac{k + \alpha}{n + \alpha + \beta}$$
  where $k$ is distinct observed pages on domain $d$ containing $u$ (destination, DOM location, surrounding markup, or anchor text) and $n$ is total observed pages on $d$. Feed as a **soft feature** — never a hard ban, since legitimate shared installers, dependencies, or album-wide ZIPs can also recur.
- **Cold-Start Limit:** $\hat{B}$ only differentiates once $n \ge 2$ distinct pages on domain $d$ are observed; on a brand-new site ($n = 1$), container/DOM structure (Track #9) still has to carry ranking.
- **Trigger to Start:** Add minimal hashed/local domain recurrence storage with zero extra network requests, validate offline on multi-page domains (`n >= 2`), and keep strictly separate from sealed test splits.

---

## 14. Budgeted Value-of-Information (VOI) Lookahead & Anti-Whack-a-Mole Engineering Discipline *(Added 2026-12-24 · High)*

- **Problem:** On ambiguous intermediate pages (opaque button text, no primary payload, several structurally related links), a single cheap 1-hop investigation can resolve ambiguity across the whole group — while ad-hoc patches and unguarded auto-crawling create regressions, wasted requests, and brittle heuristics.
- **Target Formulation (complements Track #2):**
  $$\operatorname{VOI}(a) = \mathbb{E}_o\!\left[\max_b U(b \mid o)\right] - \max_b U(b) - C(a)$$
  Trigger a representative 1-hop HTTP-only peek **only** when confidence is low, multiple candidates appear structurally related, no convincing payload exists, and the request is cheap and permitted. Propagate observed structure cautiously across sibling links without marking unvisited destinations verified.
- **Hard Guardrails:** Strict request/latency budgets; preserve configured proxy/VPN routing; respect auth and origin boundaries; never auto-submit forms or hit state-changing/single-use URLs; loop prevention; reuse existing observations/sibling crawls first; never launch browsers speculatively; never start an unintended download.
- **Anti-Whack-a-Mole Rule (applies immediately):**
  1. **Classify every failure before coding:** `extraction` · `representation` · `supervision` · `decision_policy` · `presentation` · `exploration_policy` · `provider` · `gate`.
  2. **Mine false positives from `train` only** — never from sealed test sets (`test_html`, `test_unseen`, `hidden`, `own_open`).
  3. **Require paired opposite regression tests:**
     - Background video beside episodes → episodes prioritized; standalone looping video page → video remains available.
     - Tutorial beside downloads → tutorial secondary; tutorial as requested target → tutorial prioritized.
     - Unknown host replacing a known host → collection still recognized.
     - Identical buttons with sequential headings → distinct items recognized; identical navigation buttons → no false collection.
     - Remove all genuine destinations → abstain appropriately (never promote login/junk to `70%`).
     - Successful low-confidence crawls → results remain discoverable.
     - Non-English headings → structural evidence survives.
     - +100 irrelevant nav links / duplicated single mirror → rankings remain stable without artificial inflation.
- **Trigger to Start (VOI policy):** Start with a simple rule-based 1-hop HTTP-only peek prototype after Track #12 lands; graduate to learned $\operatorname{VOI}(a)$ once `>= 1,000` multi-hop journeys exist (same trigger as Track #2).
