//! Pure-math Explore content prioritization, archive-set clustering, and cross-host
//! mirror entity resolution for complex release pages (e.g., FitGirl Repacks).
//!
//! Runs deterministically in Rust with zero GIL overhead and produces Option A's
//! nested Payload -> Hoster hierarchy (`Cyberpunk 2077 / FuckingFast`, `DataNodes`,
//! `FileKeeper`) while cleanly separating `Optional & Language Packs` and pruning
//! `<aside>`/`<nav>`/`<footer>` chrome noise.

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PayloadRole {
    CorePayload,
    UpdatePatch,
    SelectiveLanguage,
    OptionalBonus,
    PageMedia,
    Other,
}

impl PayloadRole {
    fn role_prior(self) -> f64 {
        match self {
            Self::CorePayload => 3.5,
            Self::UpdatePatch => -0.6,
            Self::SelectiveLanguage => -2.2,
            Self::OptionalBonus => -3.0,
            Self::PageMedia => -5.0,
            Self::Other => -1.5,
        }
    }

    fn score_cap(self, page_has_real_downloads: bool) -> u32 {
        match self {
            Self::CorePayload => 100,
            Self::UpdatePatch => 78,
            Self::SelectiveLanguage => 72,
            Self::OptionalBonus => 68,
            Self::PageMedia => if page_has_real_downloads { 35 } else { 45 },
            Self::Other => 65,
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ExploreElementInput {
    pub id: String,
    pub url: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub host: String,
    #[serde(default)]
    pub filename_hint: String,
    #[serde(default)]
    pub file_kind: String,
    #[serde(default)]
    pub dom_region: String,
    #[serde(default)]
    pub section_heading: String,
    #[serde(default)]
    pub spoiler_depth: u32,
    #[serde(default)]
    pub is_image: bool,
    #[serde(default)]
    pub is_direct_file: bool,
    #[serde(default)]
    pub is_known_hoster: bool,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    #[serde(default)]
    pub base_score: f64,
    #[serde(default)]
    pub tag: String,
    #[serde(default)]
    pub method: String,
    #[serde(default)]
    pub is_shortlink: bool,
    #[serde(default)]
    pub size_hint: String,
    #[serde(default)]
    pub element_classes: Vec<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ExploreRankRequest {
    #[serde(default)]
    pub page_title: String,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub goal_title: String,
    #[serde(default)]
    pub target_os: String,
    #[serde(default)]
    pub target_arch: String,
    #[serde(default)]
    pub elements: Vec<ExploreElementInput>,
    #[serde(default)]
    pub host_quality: HashMap<String, f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MirrorCluster {
    pub host: String,
    pub score: u32,
    pub raw_score: f64,
    pub is_best: bool,
    pub part_count: usize,
    pub contiguity: f64,
    pub element_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LogicalPayloadGroup {
    pub group_id: String,
    pub display_name: String,
    pub role: PayloadRole,
    pub score: u32,
    pub is_best: bool,
    pub total_parts: usize,
    pub mirrors: Vec<MirrorCluster>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RankerMode {
    Legacy,
    Shadow,
    M1,
    M2,
    M1M2,
}

impl RankerMode {
    pub fn from_env() -> Self {
        match std::env::var("MOSSDL_RANKER_MODE")
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "legacy" => Self::Legacy,
            "shadow" => Self::Shadow,
            "m1" => Self::M1,
            "m2" => Self::M2,
            _ => Self::M1M2,
        }
    }

    pub fn is_authoritative(self) -> bool {
        matches!(self, Self::M1 | Self::M2 | Self::M1M2)
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Legacy => "legacy",
            Self::Shadow => "shadow",
            Self::M1 => "m1",
            Self::M2 => "m2",
            Self::M1M2 => "m1_m2",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ElementAnnotation {
    pub id: String,
    pub score: u32,
    pub role: PayloadRole,
    pub is_chrome: bool,
    pub logical_group_id: Option<String>,
    pub package_name: Option<String>,
    pub mirror_host: Option<String>,
    pub part_number: Option<u32>,
    pub is_best: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gbdt_score: Option<u32>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub gbdt_top_features: Vec<(String, f64)>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub v2_score: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub v2_logit: Option<f32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub v2_role: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ExploreRankResponse {
    pub payload_groups: Vec<LogicalPayloadGroup>,
    pub element_annotations: Vec<ElementAnnotation>,
    pub winner_group_id: Option<String>,
    pub winner_host: Option<String>,
    pub page_has_real_downloads: bool,
    #[serde(default)]
    pub v2_authoritative: bool,
    #[serde(default)]
    pub ranker_mode: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_answerable_prob: Option<f32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_state: Option<String>,
}

pub fn handle_request(params: &Value) -> Result<Value, String> {
    let req: ExploreRankRequest =
        serde_json::from_value(params.clone()).map_err(|e| format!("invalid explore_rank params: {e}"))?;
    let resp = rank_explore(&req);
    serde_json::to_value(resp).map_err(|e| e.to_string())
}

pub fn rank_explore(req: &ExploreRankRequest) -> ExploreRankResponse {
    let title_tokens = tokenize(&req.page_title);

    let is_dl_button_fn = |el: &ExploreElementInput| -> bool {
        if !el.tag.eq_ignore_ascii_case("button") {
            return false;
        }
        let lower_text = el.text.to_lowercase();
        [
            "download", "get file", "generate link", "create link",
            "telecharger", "télécharger", "descargar", "herunterladen",
            "baixar", "scarica", "scaricare", "pobierz", "indir",
            "скачать", "загрузить", "завантажити",
            "下载", "下載", "ダウンロード", "다운로드", "تحميل",
        ]
        .iter()
        .any(|kw| lower_text.contains(kw))
    };

    let is_related_nav = |el: &ExploreElementInput| -> bool {
        is_related_section_heading(&el.section_heading)
            && !el.is_direct_file
            && !el.is_known_hoster
            && !el.is_shortlink
            && !el.method.eq_ignore_ascii_case("POST")
            && !is_dl_button_fn(el)
    };

    // Pre-pass: detect whether the page contains real archive/binary/hoster downloads
    // or high-intent download buttons/shortlinks/POST forms (including sidebar download accordions).
    let page_has_real_downloads = req.elements.iter().any(|el| {
        let is_dl_button = is_dl_button_fn(el);
        let in_aside_dl = el.dom_region.eq_ignore_ascii_case("aside") && is_dl_button;
        (!is_chrome_region(&el.dom_region) || in_aside_dl)
            && !is_related_nav(el)
            && !el.is_image
            && el.file_kind != "pictures"
            && (el.file_kind == "archives"
                || el.file_kind == "applications"
                || el.file_kind == "disk_images"
                || el.is_known_hoster
                || el.is_shortlink
                || is_dl_button
                || el.method.eq_ignore_ascii_case("POST")
                || el.base_score >= 65.0
                || has_download_extension(&effective_filename(el)))
    });

    // Stage 1 & 2: parse filename, classify role, and cluster by (canon_stem, role, host).
    struct ParsedElem<'a> {
        el: &'a ExploreElementInput,
        is_chrome: bool,
        role: PayloadRole,
        filename: String,
        display_name: String,
        part_num: Option<u32>,
    }

    let mut parsed: Vec<ParsedElem<'_>> = Vec::with_capacity(req.elements.len());
    // Key: (canon_stem, role, host) -> indices into `parsed`
    let mut host_clusters: BTreeMap<(String, String, String), Vec<usize>> = BTreeMap::new();

    for el in &req.elements {
        let lower_url = el.url.to_ascii_lowercase();
        let is_theme_icon = (el.is_image || el.file_kind == "pictures")
            && (lower_url.contains("/wp-content/themes/")
                || lower_url.contains("safari-pinned-tab")
                || lower_url.contains("/favicon")
                || lower_url.ends_with(".svg")
                || lower_url.ends_with(".ico")
                || lower_url.contains("/img/view.")
                || lower_url.contains("/img/comments.")
                || lower_url.contains("/img/time.")
                || lower_url.contains("thumbnail"));
        let is_hls_preview = lower_url.ends_with(".m3u8")
            || lower_url.ends_with(".ts")
            || (lower_url.contains(".b-cdn.net/") && (lower_url.contains("playlist") || lower_url.contains("video")));
        let in_aside_dl = el.dom_region.eq_ignore_ascii_case("aside") && is_dl_button_fn(el);
        let is_chrome = (is_chrome_region(&el.dom_region) && !in_aside_dl)
            || is_theme_icon
            || is_related_nav(el)
            || is_submit_link(&el.text, &lower_url);
        let filename = effective_filename(el);
        let (raw_stem, part_num) = split_multipart_filename(&filename);
        let role = if is_hls_preview {
            PayloadRole::PageMedia
        } else {
            classify_role(el, &filename, is_chrome)
        };
        let canon_stem = canonicalize_stem(&raw_stem);
        let display_name = humanize_stem(&raw_stem, &canon_stem);
        let is_downloadable = !is_chrome
            && !matches!(role, PayloadRole::PageMedia | PayloadRole::Other)
            && (part_num.is_some()
                || el.is_direct_file
                || el.is_known_hoster
                || has_download_extension(&filename));

        let idx = parsed.len();
        parsed.push(ParsedElem {
            el,
            is_chrome,
            role,
            filename,
            display_name,
            part_num,
        });

        if is_downloadable && !canon_stem.is_empty() {
            let host = normalize_host(&el.host, &el.url);
            let role_key = format!("{:?}", role);
            host_clusters.entry((canon_stem, role_key, host)).or_default().push(idx);
        }
    }

    // Stage 3: Group cross-host mirror clusters by (canon_stem, role).
    struct PendingGroup {
        group_id: String,
        display_name: String,
        role: PayloadRole,
        mirrors: Vec<MirrorCluster>,
        best_raw: f64,
    }

    let mut grouped_by_logical: BTreeMap<(String, String), PendingGroup> = BTreeMap::new();

    for ((canon_stem, role_key, host), indices) in &host_clusters {
        let first = &parsed[indices[0]];
        let part_count = indices.len();
        let contiguity = compute_contiguity(indices.iter().filter_map(|&i| parsed[i].part_num));
        let est_mass_mb: f64 = indices
            .iter()
            .map(|&i| {
                parsed[i]
                    .el
                    .size_bytes
                    .map(|b| (b as f64) / (1024.0 * 1024.0))
                    .unwrap_or(if parsed[i].part_num.is_some() { 500.0 } else { 100.0 })
            })
            .sum();

        let title_overlap = jaccard(&tokenize(&canon_stem), &title_tokens);
        let sec_prior = section_prior(&first.el.section_heading);
        let host_q = default_host_quality(host, &req.host_quality);

        // Non-saturating composite set score.
        let raw_score = 2.2 * (1.0 + est_mass_mb / 100.0).log2()
            + 2.8 * (1.0 + part_count as f64).log2() * contiguity
            + 6.0 * title_overlap
            + 1.5 * sec_prior
            + 3.0 * first.role.role_prior()
            + 1.2 * host_q;

        // Sort elements inside a mirror by part_number ascending.
        let mut sorted_indices = indices.clone();
        sorted_indices.sort_by_key(|&i| (parsed[i].part_num.unwrap_or(u32::MAX), parsed[i].filename.clone()));
        let element_ids: Vec<String> = sorted_indices.iter().map(|&i| parsed[i].el.id.clone()).collect();

        let mirror = MirrorCluster {
            host: host.clone(),
            score: 0, // normalized after max raw is known
            raw_score,
            is_best: false,
            part_count,
            contiguity,
            element_ids,
        };

        let logical_key = (canon_stem.clone(), role_key.clone());
        let entry = grouped_by_logical.entry(logical_key).or_insert_with(|| PendingGroup {
            group_id: format!("{}::{}", role_key.to_lowercase(), canon_stem.replace(' ', "_")),
            display_name: first.display_name.clone(),
            role: first.role,
            mirrors: Vec::new(),
            best_raw: f64::NEG_INFINITY,
        });
        if raw_score > entry.best_raw {
            entry.best_raw = raw_score;
        }
        entry.mirrors.push(mirror);
    }

    // Stage 4: Normalize scores cleanly without saturating optional/selective packs at 100.
    let mut groups: Vec<PendingGroup> = grouped_by_logical.into_values().collect();
    let max_core_raw = groups
        .iter()
        .filter(|g| g.role == PayloadRole::CorePayload)
        .map(|g| g.best_raw)
        .fold(1.0_f64, f64::max);

    let mut payload_groups: Vec<LogicalPayloadGroup> = Vec::with_capacity(groups.len());
    for g in &mut groups {
        g.mirrors.sort_by(|a, b| {
            b.raw_score
                .partial_cmp(&a.raw_score)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.host.cmp(&b.host))
        });
        let cap = g.role.score_cap(page_has_real_downloads);
        for m in &mut g.mirrors {
            m.score = map_raw_to_pct(m.raw_score, max_core_raw, cap);
        }
        let group_score = g.mirrors.first().map(|m| m.score).unwrap_or(0);
        let total_parts: usize = g.mirrors.iter().map(|m| m.part_count).sum();
        payload_groups.push(LogicalPayloadGroup {
            group_id: g.group_id.clone(),
            display_name: g.display_name.clone(),
            role: g.role,
            score: group_score,
            is_best: false,
            total_parts,
            mirrors: g.mirrors.clone(),
        });
    }

    // Sort groups: CorePayload first, then highest score, then highest part count, then name.
    payload_groups.sort_by(|a, b| {
        let role_ord = role_sort_rank(a.role).cmp(&role_sort_rank(b.role));
        role_ord
            .then_with(|| b.score.cmp(&a.score))
            .then_with(|| b.total_parts.cmp(&a.total_parts))
            .then_with(|| a.display_name.cmp(&b.display_name))
    });

    // Star ONLY the single top core payload group and its #1 hoster mirror.
    let mut winner_group_id = None;
    let mut winner_host = None;
    if let Some(best_group) = payload_groups.iter_mut().find(|g| g.role == PayloadRole::CorePayload) {
        best_group.is_best = true;
        winner_group_id = Some(best_group.group_id.clone());
        if let Some(best_mirror) = best_group.mirrors.first_mut() {
            best_mirror.is_best = true;
            winner_host = Some(best_mirror.host.clone());
        }
    }

    // Build element annotations map for fast lookup.
    let mut elem_to_group: HashMap<String, (String, String, String, u32, bool)> = HashMap::new();
    for g in &payload_groups {
        for m in &g.mirrors {
            for eid in &m.element_ids {
                elem_to_group.insert(
                    eid.clone(),
                    (g.group_id.clone(), g.display_name.clone(), m.host.clone(), m.score, m.is_best),
                );
            }
        }
    }

    // Evaluate page-relative 36-feature GBDT ranker for every element.
    let feat_cands: Vec<crate::explore_features::ExploreFeatureCandidate> = parsed
        .iter()
        .map(|p| crate::explore_features::ExploreFeatureCandidate {
            id: p.el.id.clone(),
            url: p.el.url.clone(),
            text: p.el.text.clone(),
            host: p.el.host.clone(),
            filename_hint: p.el.filename_hint.clone(),
            file_kind: p.el.file_kind.clone(),
            tag: if p.el.tag.is_empty() { "a".to_string() } else { p.el.tag.clone() },
            method: if p.el.method.is_empty() { "GET".to_string() } else { p.el.method.clone() },
            dom_region: p.el.dom_region.clone(),
            element_classes: p.el.element_classes.clone(),
            spoiler_depth: p.el.spoiler_depth,
            base_score: p.el.base_score,
            is_image: p.el.is_image,
            is_known_hoster: p.el.is_known_hoster,
            is_shortlink: p.el.is_shortlink,
            size_hint: p.el.size_hint.clone(),
            size_bytes: p.el.size_bytes,
            ..Default::default()
        })
        .collect();
    let feat_ctx = crate::explore_features::ExploreFeaturePageContext {
        page_title: req.page_title.clone(),
        source_url: req.source_url.clone(),
        viewport_height: 900.0,
        page_has_real_downloads: Some(page_has_real_downloads),
    };
    let feat_vecs = crate::explore_features::extract_page_features(&feat_cands, &feat_ctx);
    let gbdt_model = crate::explore_gbdt::default_model();
    let mode = RankerMode::from_env();

    // Evaluate V2 Context-GBDT (M1) + Set-Attention (M2) + Platt MetaCombiner when not in `legacy` mode.
    let v2_eval: Option<(Vec<u32>, Vec<f32>, Vec<&'static str>, Vec<bool>, Option<(f32, String)>)> = if mode != RankerMode::Legacy && !parsed.is_empty() {
        let v2_inputs: Vec<crate::explore_features_v2::V2CandidateInput<'_>> = parsed
            .iter()
            .map(|p| crate::explore_features_v2::V2CandidateInput {
                url: &p.el.url,
                text: &p.el.text,
                filename_hint: &p.el.filename_hint,
                host: &p.el.host,
                dom_region: &p.el.dom_region,
                section_heading: &p.el.section_heading,
            })
            .collect();
        let m1_v2 = crate::explore_gbdt::default_v2_model();
        let m2_set = crate::explore_set_ranker::default_set_model();
        let meta = crate::explore_set_ranker::default_meta_combiner();
        let m1_dim = m1_v2.feature_names.len();
        let m2_dim = m2_set.feature_names.len();
        // Legacy 54-feature V6.2 artifacts were calibrated against the legacy argument order;
        // 64-feature V6.3+ artifacts use the fixed (page_title, source_url, goal_title, target_os) path.
        let v2_feats = if m1_dim >= 64 {
            crate::explore_features_v2::extract_v2_features_with_context(
                &v2_inputs,
                &req.page_title,
                &req.source_url,
                &req.goal_title,
                &req.target_os,
                &req.target_arch,
            )
        } else {
            crate::explore_features_v2::extract_v2_features(
                &v2_inputs,
                &req.source_url,
                &req.page_title,
            )
        };
        let route_feats = if m1_dim >= 84 || m2_dim >= 84 {
            Some(crate::explore_features_route::extract_route_features(&feat_cands, &req.source_url))
        } else {
            None
        };
        let rows_full: Vec<Vec<f64>> = feat_vecs
            .iter()
            .zip(v2_feats.iter())
            .enumerate()
            .map(|(i, (f0, f2))| {
                let mut row: Vec<f64> = f0.iter().copied().chain(f2.iter().copied()).collect();
                if let Some(ref rf) = route_feats {
                    row.extend_from_slice(&rf[i]);
                }
                row
            })
            .collect();
        let rows_m2: Vec<Vec<f64>> = rows_full
            .iter()
            .map(|r| r[..m2_dim.min(r.len())].to_vec())
            .collect();
        let v7_pred = m2_set.predict_page_v7(&rows_m2);
        let m2_scores = v7_pred.candidates;
        let has_v7_heads = m2_set.has_v7_page_heads();
        let page_ans_prob = v7_pred.page_answerable_prob;
        let page_state_str = v7_pred.page_state;

        let mut pcts = Vec::with_capacity(rows_full.len());
        let mut logits = Vec::with_capacity(rows_full.len());
        let mut roles = Vec::with_capacity(rows_full.len());
        let mut ext_payload_like = Vec::with_capacity(rows_full.len());
        for (i, row) in rows_full.iter().enumerate() {
            let m1_raw = m1_v2.predict_raw(&row[..m1_dim.min(row.len())]) as f32;
            let m2_s = m2_scores[i];
            let is_self_loop = route_feats.as_ref().map(|rf| rf[i][0] > 0.5).unwrap_or(false);
            let is_fragment_anchor = parsed[i].el.tag.eq_ignore_ascii_case("a")
                && parsed[i].el.url.contains('#');
            let self_pen = if is_self_loop && is_fragment_anchor { 2.5_f32 } else { 0.0_f32 };
            let (comb_logit, pct) = match mode {
                RankerMode::M1 => {
                    let z = m1_raw - self_pen;
                    (z, meta.calibrate_logit(z))
                }
                RankerMode::M2 => {
                    let z = m2_s.combined_logit - self_pen;
                    (z, meta.calibrate_logit(z))
                }
                RankerMode::M1M2 | RankerMode::Shadow => {
                    let z = meta.alpha_m1 * m1_raw + (1.0 - meta.alpha_m1) * m2_s.combined_logit - self_pen;
                    (z, meta.calibrate_logit(z))
                }
                RankerMode::Legacy => (0.0, 0),
            };
            pcts.push(pct);
            logits.push(comb_logit);
            roles.push(m2_s.predicted_role());
            // External link advertising a payload extension or hoster-ID path (e.g. usersdrive.com/*.mkv)
            let is_same_origin = feat_vecs[i][25] > 0.5;
            let anchor_payload = v2_feats[i][3] > 0.5;
            let hoster_id = v2_feats[i][17] > 0.5;
            let is_seq = v2_feats[i][13] > 0.5;
            ext_payload_like.push(!is_same_origin && (anchor_payload || hoster_id || is_seq));
        }
        let v7_meta = if has_v7_heads {
            Some((page_ans_prob, page_state_str))
        } else {
            None
        };
        Some((pcts, logits, roles, ext_payload_like, v7_meta))
    } else {
        None
    };

    let element_annotations: Vec<ElementAnnotation> = parsed
        .iter()
        .enumerate()
        .map(|(idx, p)| {
            let fvec = &feat_vecs[idx];
            let g_score = gbdt_model.predict_score_0_100(fvec);
            let g_top = gbdt_model.explain_top_features(fvec, 3);
            let v2_pct = v2_eval.as_ref().map(|(pcts, _, _, _, _)| pcts[idx]);
            let v2_logit = v2_eval.as_ref().map(|(_, logits, _, _, _)| logits[idx]);
            let v2_role_str = v2_eval.as_ref().map(|(_, _, roles, _, _)| roles[idx]);
            let is_ext_payload = v2_eval.as_ref().map(|(_, _, _, ext, _)| ext[idx]).unwrap_or(false);
            let v2_role = v2_role_str.map(str::to_string);

            let (mut score, is_chrome, logical_group_id, package_name, mirror_host, is_best) =
                if let Some((gid, pkg_name, mhost, mscore, is_best)) = elem_to_group.get(&p.el.id) {
                    (
                        *mscore,
                        false,
                        Some(gid.clone()),
                        Some(pkg_name.clone()),
                        Some(mhost.clone()),
                        *is_best,
                    )
                } else {
                    let cap = p.role.score_cap(page_has_real_downloads);
                    let s = if p.is_chrome {
                        (p.el.base_score as u32).min(15)
                    } else if matches!(p.role, PayloadRole::Other)
                        && p.el.base_score >= 25.0
                        && g_score >= 75
                        && (p.el.tag.eq_ignore_ascii_case("button")
                            || p.el.method.eq_ignore_ascii_case("POST")
                            || p.el.is_shortlink
                            || p.el.is_known_hoster)
                    {
                        // Only break close races between plausible controls. A rank score
                        // isn't a calibrated probability of a successful download.
                        let base = p.el.base_score as u32;
                        (base + (g_score.saturating_sub(base) / 4).min(10)).min(cap)
                    } else {
                        (p.el.base_score as u32).min(cap)
                    };
                    (s, p.is_chrome, None, None, None, false)
                };

            if mode.is_authoritative() {
                if let Some(vp) = v2_pct {
                    let cap = p.role.score_cap(page_has_real_downloads);
                    let is_interactive_control = p.el.tag.eq_ignore_ascii_case("button")
                        || p.el.method.eq_ignore_ascii_case("POST")
                        || p.el.is_shortlink
                        || p.el.is_known_hoster
                        || p.el.base_score >= 65.0;
                    if is_chrome {
                        score = vp.min(15);
                    } else if p.role == PayloadRole::Other
                        && p.el.base_score <= 0.0
                        && !p.el.is_known_hoster
                        && !p.el.is_shortlink
                        && !is_ext_payload
                    {
                        // Deterministic non-download traps penalized to base_score=0 (e.g. GitHub
                        // /issues, /reactions POST forms, premium upsells, UI chrome) never outrank real downloads.
                        score = vp.min(20);
                    } else if is_self_get_url(&req.source_url, &p.el.url, &p.el.method)
                        && !p.el.is_known_hoster
                        && !p.el.is_shortlink
                        && !is_ext_payload
                    {
                        // Self-referential GET anchors reload the current page and never outrank downloads.
                        score = (p.el.base_score as u32).min(20);
                    } else if p.role == PayloadRole::PageMedia {
                        score = if !page_has_real_downloads && v2_role_str == Some("payload") {
                            vp
                        } else {
                            vp.min(cap)
                        };
                    } else if p.role == PayloadRole::Other && page_has_real_downloads && !is_interactive_control && !is_ext_payload {
                        // Never promote same-origin article/navigation/homepage links into
                        // Detected downloads (>=70) when the page already has real downloads.
                        score = vp.min(cap);
                    } else if matches!(
                        p.role,
                        PayloadRole::UpdatePatch | PayloadRole::SelectiveLanguage | PayloadRole::OptionalBonus
                    ) {
                        score = vp.min(cap);
                    } else {
                        score = vp;
                    }
                }
            }

            ElementAnnotation {
                id: p.el.id.clone(),
                score,
                role: p.role,
                is_chrome,
                logical_group_id,
                package_name,
                mirror_host,
                part_number: p.part_num,
                is_best,
                gbdt_score: Some(g_score),
                gbdt_top_features: g_top,
                v2_score: v2_pct,
                v2_logit,
                v2_role,
            }
        })
        .collect();

    let (page_answerable_prob, page_state) = match v2_eval.and_then(|(_, _, _, _, vm)| vm) {
        Some((p, st)) => (Some(p), Some(st)),
        None => (None, None),
    };

    ExploreRankResponse {
        payload_groups,
        element_annotations,
        winner_group_id,
        winner_host,
        page_has_real_downloads,
        v2_authoritative: mode.is_authoritative(),
        ranker_mode: mode.as_str().to_string(),
        page_answerable_prob,
        page_state,
    }
}

fn role_sort_rank(role: PayloadRole) -> u8 {
    match role {
        PayloadRole::CorePayload => 0,
        PayloadRole::UpdatePatch => 1,
        PayloadRole::SelectiveLanguage => 2,
        PayloadRole::OptionalBonus => 3,
        PayloadRole::Other => 4,
        PayloadRole::PageMedia => 5,
    }
}

fn map_raw_to_pct(raw: f64, max_core_raw: f64, cap: u32) -> u32 {
    let norm = if max_core_raw > 0.0 {
        ((raw / max_core_raw) * 100.0).clamp(10.0, 100.0)
    } else {
        50.0
    };
    (norm.round() as u32).min(cap)
}

fn is_chrome_region(region: &str) -> bool {
    matches!(
        region.trim().to_lowercase().as_str(),
        "aside" | "nav" | "header" | "footer" | "sidebar" | "comments" | "related"
    )
}

fn is_related_section_heading(heading: &str) -> bool {
    let h = heading.trim().to_lowercase();
    if h.is_empty() {
        return false;
    }
    contains_any(
        &h,
        &[
            "similar roms",
            "similar games",
            "similar files",
            "similar posts",
            "similar apps",
            "similar software",
            "similar mods",
            "similar titles",
            "similar downloads",
            "similar movies",
            "similar videos",
            "related roms",
            "related games",
            "related posts",
            "related articles",
            "related apps",
            "related software",
            "related mods",
            "related downloads",
            "you may also like",
            "you might also like",
            "also like",
            "more roms",
            "more games",
            "popular roms",
            "popular games",
            "recommended roms",
            "recommended games",
            "trending roms",
            "trending games",
        ],
    )
}

fn section_prior(heading: &str) -> f64 {
    let h = heading.to_lowercase();
    if h.is_empty() {
        return 0.0;
    }
    if contains_any(&h, &["download mirror", "direct link", "filehoster", "fast link", "main game"]) {
        return 2.5;
    }
    if contains_any(&h, &["optional", "bonus", "soundtrack", "ost", "artbook", "credits"]) {
        return -2.8;
    }
    if contains_any(&h, &["selective", "language", "voiceover", "speech"]) {
        return -1.8;
    }
    if contains_any(&h, &["update", "hotfix", "patch", "crackfix"]) {
        return -0.8;
    }
    0.0
}

fn default_host_quality(host: &str, overrides: &HashMap<String, f64>) -> f64 {
    if let Some(&q) = overrides.get(host) {
        return q.clamp(-2.0, 2.0);
    }
    // Fast, quota-free native plugins outrank IP-quota-walled or throttled hosts.
    if host.contains("fuckingfast") || host.contains("buzzheavier") {
        1.4
    } else if host.contains("mediafire")
        || host.contains("gofile")
        || host.contains("pixeldrain")
        || host.contains("filekeeper")
        || host.contains("vikingfile")
    {
        1.1
    } else if host.contains("datanodes") {
        0.9
    } else if host.contains("mega.nz") || host.contains("mega.co.nz") {
        -1.2
    } else if host.contains("rapidgator")
        || host.contains("1fichier")
        || host.contains("nitroflare")
        || host.contains("turbobit")
        || host.contains("katfile")
        || host.contains("ddownload")
        || host.contains("megaup")
    {
        -1.0
    } else {
        0.0
    }
}

fn normalize_host(host: &str, url: &str) -> String {
    let h = host.trim().to_lowercase();
    if !h.is_empty() {
        return h.strip_prefix("www.").unwrap_or(&h).to_string();
    }
    if let Ok(parsed) = url::Url::parse(url) {
        if let Some(d) = parsed.host_str() {
            let d = d.to_lowercase();
            return d.strip_prefix("www.").unwrap_or(&d).to_string();
        }
    }
    "unknown".to_string()
}

fn effective_filename(el: &ExploreElementInput) -> String {
    if !el.filename_hint.trim().is_empty() {
        return el.filename_hint.trim().to_string();
    }
    if let Ok(parsed) = url::Url::parse(&el.url) {
        if let Some(frag) = parsed.fragment() {
            let frag = frag.trim();
            if frag.contains('.') && frag.len() >= 4 {
                return frag.to_string();
            }
        }
        if let Some(seg) = parsed.path_segments().and_then(|s| s.last()) {
            if seg.contains('.') && seg.len() >= 4 {
                return seg.to_string();
            }
        }
    }
    el.text.trim().to_string()
}

fn contains_word_token(haystack: &str, needle: &str) -> bool {
    haystack
        .split(|c: char| !c.is_alphanumeric())
        .any(|tok| tok == needle)
}

fn is_self_get_url(source_url: &str, target_url: &str, method: &str) -> bool {
    if source_url.is_empty() || target_url.is_empty() || method.eq_ignore_ascii_case("POST") {
        return false;
    }
    fn norm(u: &str) -> &str {
        u.split('#').next().unwrap_or(u).trim_end_matches('/')
    }
    norm(source_url) == norm(target_url)
}

fn is_submit_link(text: &str, lower_url: &str) -> bool {
    let words: Vec<String> = text
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(|w| w.to_lowercase())
        .collect();
    if words.len() >= 2 {
        let verbs = ["send", "submit", "upload", "share", "suggest", "add", "request"];
        let fillers = ["us", "a", "an", "the", "your", "new", "my"];
        let nouns = [
            "release", "releases", "album", "albums", "music", "track", "tracks",
            "demo", "demos", "file", "files", "mod", "mods", "app", "apps",
            "game", "games", "link", "links", "torrent", "torrents", "program", "software",
        ];
        if verbs.contains(&words[0].as_str()) {
            let mut idx = 1;
            while idx < words.len() && fillers.contains(&words[idx].as_str()) {
                idx += 1;
            }
            if idx == words.len() - 1 && nouns.contains(&words[idx].as_str()) {
                return true;
            }
        }
    }
    contains_any(
        lower_url,
        &[
            "/send-a-release", "/submit-a-release", "/submit-release",
            "/upload-a-file", "/submit-link", "/request-a-",
        ],
    )
}

fn has_download_extension(name: &str) -> bool {
    let lower = name.to_lowercase();
    [".rar", ".zip", ".7z", ".bin", ".iso", ".exe", ".msi", ".tar", ".gz", ".xz", ".001", ".r00", ".apk", ".dmg", ".deb", ".rpm"]
        .iter()
        .any(|ext| lower.ends_with(ext))
}

fn classify_role(el: &ExploreElementInput, filename: &str, is_chrome: bool) -> PayloadRole {
    let lower_fn = filename.to_lowercase();
    let lower_url = el.url.to_lowercase();
    let lower_txt = el.text.to_lowercase();
    let combined = format!("{lower_fn} {lower_txt}");

    if is_chrome || el.is_image || el.file_kind == "pictures"
        || contains_any(&lower_url, &["i0.wp.com", "riotpixels.net", "torrent-stats.info", "imageban.ru", "microtrailer"])
    {
        return PayloadRole::PageMedia;
    }
    if contains_any(
        &combined,
        &[
            "fg-selective-", "selective-", "-vo.bin", "-vo.", "voiceover", "language pack",
            "speech", "brazilian-vo", "chinese-vo", "english-vo", "french-vo", "german-vo",
            "italian-vo", "japanese-vo", "korean-vo", "polish-vo", "russian-vo", "spanish-vo",
        ],
    ) {
        return PayloadRole::SelectiveLanguage;
    }
    if contains_any(
        &combined,
        &["fg-optional-", "optional-", "bonus-content", "bonus content", "credits.bin", "soundtrack", "artbook", "4k-videos"],
    ) || contains_word_token(&combined, "ost")
    {
        return PayloadRole::OptionalBonus;
    }
    if contains_any(&combined, &["hotfix", "crackfix", "update-only", "patch-only", "_hotfix", "update_v", "v2.5_hotfix"]) {
        return PayloadRole::UpdatePatch;
    }
    if el.file_kind == "checksums"
        || [".sig", ".asc", ".gpg", ".minisig", ".sha256", ".sha512", ".sha1", ".md5", ".sfv"]
            .iter()
            .any(|ext| lower_fn.ends_with(ext))
    {
        return PayloadRole::Other;
    }
    if el.file_kind == "archives"
        || el.file_kind == "applications"
        || el.file_kind == "disk_images"
        || el.is_known_hoster
        || has_download_extension(filename)
    {
        return PayloadRole::CorePayload;
    }
    PayloadRole::Other
}

fn split_multipart_filename(name: &str) -> (String, Option<u32>) {
    let trimmed = name.trim();
    let lower = trimmed.to_lowercase();
    // Pattern 1: <stem>.part01.rar / <stem>_part1.zip / <stem>.bin.part2.rar
    if let Some(pos) = lower.rfind("part") {
        if pos > 0 {
            let prev = trimmed.as_bytes()[pos - 1] as char;
            if matches!(prev, '.' | '_' | '-' | ' ') {
                let after = &trimmed[pos + 4..];
                let digits: String = after.chars().take_while(|c| c.is_ascii_digit()).collect();
                if !digits.is_empty() {
                    if let Ok(num) = digits.parse::<u32>() {
                        let stem = trimmed[..pos - 1].trim_end_matches(['.', '_', '-', ' ']);
                        return (stem.to_string(), Some(num));
                    }
                }
            }
        }
    }
    // Pattern 2: <stem>.7z.001 / <stem>.zip.002 / <stem>.001
    if let Some(dot) = trimmed.rfind('.') {
        let ext = &trimmed[dot + 1..];
        if ext.len() == 3 && ext.chars().all(|c| c.is_ascii_digit()) {
            if let Ok(num) = ext.parse::<u32>() {
                let mut stem = &trimmed[..dot];
                for archive_ext in [".7z", ".zip", ".rar", ".tar", ".bin"] {
                    if stem.to_lowercase().ends_with(archive_ext) {
                        stem = &stem[..stem.len() - archive_ext.len()];
                        break;
                    }
                }
                return (stem.to_string(), Some(num));
            }
        }
    }
    // Single-file stem (strip final archive extension if present).
    for ext in [".rar", ".zip", ".7z", ".iso", ".exe", ".msi"] {
        if lower.ends_with(ext) && trimmed.len() > ext.len() {
            return (trimmed[..trimmed.len() - ext.len()].to_string(), None);
        }
    }
    (trimmed.to_string(), None)
}

fn canonicalize_stem(raw: &str) -> String {
    let mut s = raw.to_lowercase();
    // Normalize unicode dashes / watermarks so datanodes `_--_` and fuckingfast `_-_` match identically.
    s = s.replace(['\u{2013}', '\u{2014}'], "-");
    for watermark in [
        "fitgirl-repacks.site",
        "fitgirl-repacks",
        "fitgirl",
        "dodi-repacks.site",
        "dodi-repacks",
    ] {
        s = s.replace(watermark, " ");
    }
    let cleaned: String = s
        .chars()
        .map(|c| if c.is_alphanumeric() { c } else { ' ' })
        .collect();
    cleaned.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn humanize_stem(raw: &str, canon: &str) -> String {
    let mut s = raw.replace(['\u{2013}', '\u{2014}'], "-");
    for watermark in [
        "--_fitgirl-repacks.site_--",
        "_-_fitgirl-repacks.site_-_",
        "fitgirl-repacks.site",
        "fitgirl-repacks",
    ] {
        // Case-insensitive strip via lowercase index scan
        while let Some(idx) = s.to_lowercase().find(watermark) {
            s.replace_range(idx..idx + watermark.len(), " ");
        }
    }
    let s = s.replace('_', " ");
    let trimmed = s.trim_matches(|c: char| c.is_whitespace() || c == '-' || c == '.');
    let collapsed = trimmed.split_whitespace().collect::<Vec<_>>().join(" ");
    if collapsed.is_empty() {
        canon.to_string()
    } else {
        collapsed
    }
}

fn compute_contiguity(nums: impl Iterator<Item = u32>) -> f64 {
    let set: HashSet<u32> = nums.collect();
    if set.len() < 2 {
        return 1.0;
    }
    let min_v = *set.iter().min().unwrap();
    let max_v = *set.iter().max().unwrap();
    let span = (max_v.saturating_sub(min_v) + 1) as f64;
    (set.len() as f64 / span).clamp(0.1, 1.0)
}

fn tokenize(s: &str) -> HashSet<String> {
    s.to_lowercase()
        .chars()
        .map(|c| if c.is_alphanumeric() { c } else { ' ' })
        .collect::<String>()
        .split_whitespace()
        .filter(|w| w.len() >= 2 && !matches!(*w, "the" | "and" | "for" | "bin" | "rar" | "zip" | "site" | "repacks" | "fitgirl"))
        .map(str::to_string)
        .collect()
}

fn jaccard(a: &HashSet<String>, b: &HashSet<String>) -> f64 {
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    let inter = a.intersection(b).count() as f64;
    let union = a.union(b).count() as f64;
    inter / union
}

fn contains_any(haystack: &str, needles: &[&str]) -> bool {
    needles.iter().any(|n| haystack.contains(n))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_el(id: &str, url: &str, host: &str, fname: &str, dom_region: &str, is_img: bool) -> ExploreElementInput {
        ExploreElementInput {
            id: id.into(),
            url: url.into(),
            text: fname.into(),
            host: host.into(),
            filename_hint: fname.into(),
            file_kind: if is_img { "pictures".into() } else { "archives".into() },
            dom_region: dom_region.into(),
            section_heading: "Download Mirrors (Direct Links)".into(),
            spoiler_depth: 1,
            is_image: is_img,
            is_direct_file: !is_img,
            is_known_hoster: !is_img,
            size_bytes: None,
            base_score: 95.0,
            ..Default::default()
        }
    }

    #[test]
    fn fitgirl_cyberpunk_stars_main_game_splits_hosters_and_prunes_sidebar() {
        let mut elements = Vec::new();
        // 23 main parts across 3 hosters (with fuckingfast using single-dash en-dash normalization)
        for p in 1..=23 {
            elements.push(mk_el(
                &format!("dn-{p}"),
                &format!("https://datanodes.to/x{p}/Cyberpunk_2077_--_fitgirl-repacks.site_--_.part{p:02}.rar"),
                "datanodes.to",
                &format!("Cyberpunk_2077_--_fitgirl-repacks.site_--_.part{p:02}.rar"),
                "main",
                false,
            ));
            elements.push(mk_el(
                &format!("ff-{p}"),
                &format!("https://fuckingfast.co/f{p}#Cyberpunk_2077_-_fitgirl-repacks.site_-_.part{p:02}.rar"),
                "fuckingfast.co",
                &format!("Cyberpunk_2077_-_fitgirl-repacks.site_-_.part{p:02}.rar"),
                "main",
                false,
            ));
            elements.push(mk_el(
                &format!("fk-{p}"),
                &format!("https://filekeeper.net/k{p}/Cyberpunk_2077_--_fitgirl-repacks.site_--_.part{p:02}.rar"),
                "filekeeper.net",
                &format!("Cyberpunk_2077_--_fitgirl-repacks.site_--_.part{p:02}.rar"),
                "main",
                false,
            ));
        }
        // Spanish selective voiceover (previously starred #1!)
        for p in 1..=4 {
            elements.push(mk_el(
                &format!("es-{p}"),
                &format!("https://datanodes.to/es{p}/fg-selective-spanish-vo.bin.part{p}.rar"),
                "datanodes.to",
                &format!("fg-selective-spanish-vo.bin.part{p}.rar"),
                "main",
                false,
            ));
        }
        // Unrelated sidebar cover thumbnail (previously 95%!)
        elements.push(mk_el(
            "aside-rdr2",
            "https://i0.wp.com/fitgirl-repacks.site/rdr2.jpg",
            "i0.wp.com",
            "rdr2.jpg",
            "aside",
            true,
        ));

        let req = ExploreRankRequest {
            page_title: "Cyberpunk 2077: Ultimate Edition - v2.5 + All DLCs - FitGirl Repacks".into(),
            source_url: "https://fitgirl-repacks.site/cyberpunk-2077/".into(),
            elements,
            host_quality: HashMap::new(),
            ..Default::default()
        };
        let resp = rank_explore(&req);

        assert!(resp.page_has_real_downloads);
        let top = &resp.payload_groups[0];
        assert_eq!(top.role, PayloadRole::CorePayload);
        assert_eq!(top.display_name, "Cyberpunk 2077");
        assert!(top.is_best);
        // All 3 hoster mirrors resolved into 3 separate subfolders under Cyberpunk 2077!
        assert_eq!(top.mirrors.len(), 3);
        assert!(top.mirrors.iter().all(|m| m.part_count == 23));
        assert_eq!(top.mirrors[0].host, "fuckingfast.co");
        assert!(top.mirrors[0].is_best);
        assert!(!top.mirrors[1].is_best);
        assert!(!top.mirrors[2].is_best);

        // Selective Spanish VO must rank strictly below main game and NOT be starred.
        let spanish = resp
            .payload_groups
            .iter()
            .find(|g| g.role == PayloadRole::SelectiveLanguage)
            .expect("Spanish VO group present");
        assert!(!spanish.is_best);
        assert!(spanish.score < top.score);

        // Sidebar thumbnail must be chrome-pruned (<= 15).
        let aside = resp
            .element_annotations
            .iter()
            .find(|a| a.id == "aside-rdr2")
            .unwrap();
        assert!(aside.is_chrome);
        assert!(aside.score <= 15);
    }

    #[test]
    fn similar_roms_card_with_zip_in_title_does_not_outrank_page_download() {
        let mut gow = mk_el(
            "gow-dl",
            "https://www.consoleroms.com/roms/psp/god-of-war-chains-of-olympus/download",
            "consoleroms.com",
            "",
            "",
            false,
        );
        gow.text = "DOWNLOAD God Of War - Chains Of Olympus ROM".into();
        gow.file_kind = "other".into();
        gow.is_direct_file = false;
        gow.is_known_hoster = false;
        gow.section_heading = "God Of War - Chains Of Olympus".into();
        gow.base_score = 25.0;

        let mut metal_slug = mk_el(
            "similar-ms",
            "https://www.consoleroms.com/roms/psp/metal-slug-anthology-europe-v1-01-zip",
            "consoleroms.com",
            "",
            "",
            false,
        );
        metal_slug.text = "Metal Slug Anthology (Europe) (v1.01).zip".into();
        metal_slug.file_kind = "other".into();
        metal_slug.is_direct_file = false;
        metal_slug.is_known_hoster = false;
        metal_slug.section_heading = "Similar ROMs".into();
        metal_slug.base_score = 15.0;

        let req = ExploreRankRequest {
            page_title: "God Of War - Chains Of Olympus ROM Free Download for PSP - ConsoleRoms".into(),
            source_url: "https://www.consoleroms.com/roms/psp/god-of-war-chains-of-olympus".into(),
            elements: vec![gow, metal_slug],
            host_quality: HashMap::new(),
            ..Default::default()
        };
        let resp = rank_explore(&req);

        let gow_ann = resp.element_annotations.iter().find(|a| a.id == "gow-dl").unwrap();
        let ms_ann = resp.element_annotations.iter().find(|a| a.id == "similar-ms").unwrap();
        assert!(ms_ann.is_chrome, "Similar ROMs card should be demoted as chrome");
        assert!(ms_ann.score <= 15, "Similar ROMs card score={}", ms_ann.score);
        assert!(
            gow_ann.score > ms_ann.score,
            "God of War ({}) must outrank Similar ROMs card ({})",
            gow_ann.score,
            ms_ann.score
        );
    }
}
