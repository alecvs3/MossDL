//! Compact, deterministic GBDT evaluator for Explore element ranking.
//! Embeds `explore_ranker_model.json` with `OnceLock` lazy parsing.
//! Exact parity with `engine/explore_gbdt.py`.

use std::cmp::Ordering;
use std::sync::OnceLock;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::explore_features::{
    extract_page_features, ExploreFeatureCandidate, ExploreFeaturePageContext, FEATURE_COUNT, FEATURE_NAMES,
};

const EMBEDDED_MODEL_JSON: &str = include_str!("explore_ranker_model.json");

#[derive(Debug, Clone, Deserialize)]
pub struct GbdtNode {
    pub feature: i32,
    pub threshold: f64,
    pub left: i32,
    pub right: i32,
    pub value: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct GbdtTree {
    pub nodes: Vec<GbdtNode>,
    #[serde(skip)]
    expectations: Vec<f64>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct GbdtModel {
    pub version: u32,
    pub feature_names: Vec<String>,
    pub base_score: f64,
    pub learning_rate: f64,
    pub trees: Vec<GbdtTree>,
}

impl GbdtTree {
    fn compute_expectations(&mut self) {
        let n = self.nodes.len();
        let mut exp = vec![0.0_f64; n];
        for i in (0..n).rev() {
            let node = &self.nodes[i];
            if node.feature < 0 || node.left < 0 || node.right < 0 {
                exp[i] = node.value;
            } else {
                let lv = exp.get(node.left as usize).copied().unwrap_or(node.value);
                let rv = exp.get(node.right as usize).copied().unwrap_or(node.value);
                exp[i] = 0.5 * (lv + rv);
            }
        }
        self.expectations = exp;
    }

    fn eval(&self, features: &[f64]) -> f64 {
        if self.nodes.is_empty() { return 0.0; }
        let mut idx: usize = 0;
        for _ in 0..self.nodes.len() {
            let node = &self.nodes[idx];
            if node.feature < 0 || node.left < 0 || node.right < 0 { return node.value; }
            let fval = features.get(node.feature as usize).copied().unwrap_or(0.0);
            let next = if fval.is_nan() || fval <= node.threshold { node.left } else { node.right };
            if next < 0 || (next as usize) >= self.nodes.len() { return node.value; }
            idx = next as usize;
        }
        self.nodes[idx].value
    }

    fn accumulate_attribution(&self, features: &[f64], lr: f64, contribs: &mut [f64]) {
        if self.nodes.is_empty() { return; }
        let mut idx: usize = 0;
        for _ in 0..self.nodes.len() {
            let node = &self.nodes[idx];
            if node.feature < 0 || node.left < 0 || node.right < 0 { return; }
            let fidx = node.feature as usize;
            let fval = features.get(fidx).copied().unwrap_or(0.0);
            let next = if fval.is_nan() || fval <= node.threshold { node.left } else { node.right };
            if next < 0 || (next as usize) >= self.nodes.len() { return; }
            let next_idx = next as usize;
            if fidx < contribs.len() {
                contribs[fidx] += lr * (self.expectations.get(next_idx).copied().unwrap_or(0.0)
                    - self.expectations.get(idx).copied().unwrap_or(0.0));
            }
            idx = next_idx;
        }
    }
}

impl GbdtModel {
    pub fn from_json_str(raw: &str) -> Result<Self, String> {
        let mut model: GbdtModel = serde_json::from_str(raw).map_err(|e| format!("invalid gbdt model json: {e}"))?;
        if model.version != 1 { return Err(format!("unsupported gbdt model version: {}", model.version)); }
        if model.feature_names.len() != FEATURE_COUNT {
            return Err(format!("feature_names length mismatch: expected {FEATURE_COUNT}, got {}", model.feature_names.len()));
        }
        for (i, expected) in FEATURE_NAMES.iter().enumerate() {
            if model.feature_names[i] != *expected {
                return Err(format!("feature_names[{i}] mismatch: expected {expected}, got {}", model.feature_names[i]));
            }
        }
        for tree in &mut model.trees { tree.compute_expectations(); }
        Ok(model)
    }

    pub fn predict_raw(&self, features: &[f64]) -> f64 {
        self.base_score + self.learning_rate * self.trees.iter().map(|t| t.eval(features)).sum::<f64>()
    }

    pub fn predict_score_0_100(&self, features: &[f64]) -> u32 {
        let raw = self.predict_raw(features).clamp(-30.0, 30.0);
        ((1.0 / (1.0 + (-raw).exp())) * 100.0).round().clamp(0.0, 100.0) as u32
    }

    pub fn explain_top_features(&self, features: &[f64], k: usize) -> Vec<(String, f64)> {
        if k == 0 { return Vec::new(); }
        let mut contribs = vec![0.0_f64; self.feature_names.len()];
        for tree in &self.trees { tree.accumulate_attribution(features, self.learning_rate, &mut contribs); }
        let mut pairs: Vec<(String, f64)> = self.feature_names.iter().zip(contribs)
            .filter(|(_, v)| v.abs() > 1e-12)
            .map(|(n, v)| (n.clone(), v)).collect();
        pairs.sort_by(|a, b| b.1.abs().partial_cmp(&a.1.abs()).unwrap_or(Ordering::Equal).then_with(|| a.0.cmp(&b.0)));
        pairs.truncate(k);
        pairs
    }
}

static DEFAULT_MODEL: OnceLock<GbdtModel> = OnceLock::new();

pub fn default_model() -> &'static GbdtModel {
    DEFAULT_MODEL.get_or_init(|| GbdtModel::from_json_str(EMBEDDED_MODEL_JSON).expect("embedded explore_ranker_model.json must be valid"))
}

fn default_explain_k() -> usize { 3 }

#[derive(Debug, Deserialize)]
pub struct ExploreGbdtRequest {
    #[serde(default)] pub context: ExploreFeaturePageContext,
    #[serde(default)] pub candidates: Vec<ExploreFeatureCandidate>,
    #[serde(default = "default_explain_k")] pub explain_k: usize,
}

#[derive(Debug, Serialize)]
pub struct ExploreGbdtCandidateScore {
    pub id: String,
    pub raw_score: f64,
    pub score: u32,
    pub features: Vec<f64>,
    pub top_features: Vec<(String, f64)>,
}

#[derive(Debug, Serialize)]
pub struct ExploreGbdtResponse {
    pub feature_names: Vec<String>,
    pub results: Vec<ExploreGbdtCandidateScore>,
}

pub fn handle_request(params: &Value) -> Result<Value, String> {
    let req: ExploreGbdtRequest = serde_json::from_value(params.clone()).map_err(|e| format!("invalid explore_gbdt_score params: {e}"))?;
    let model = default_model();
    let feats = extract_page_features(&req.candidates, &req.context);
    let results = req.candidates.iter().zip(feats).map(|(c, fv)| ExploreGbdtCandidateScore {
        id: c.id.clone(),
        raw_score: model.predict_raw(&fv),
        score: model.predict_score_0_100(&fv),
        features: fv.to_vec(),
        top_features: model.explain_top_features(&fv, req.explain_k),
    }).collect();
    serde_json::to_value(ExploreGbdtResponse { feature_names: model.feature_names.clone(), results }).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explore_gbdt_ranks_real_download_above_chrome_and_explains() {
        let model = default_model();
        let cands = vec![
            ExploreFeatureCandidate {
                id: "real".into(), url: "https://fuckingfast.co/x1?token=abc#Game_Setup_v1.2.rar".into(),
                text: "Download Game Setup v1.2 (2.4 GB)".into(), dom_region: "main".into(),
                element_classes: vec!["btn-download".into()], base_score: 95.0, is_known_hoster: true, bbox_top: Some(250.0), ..Default::default()
            },
            ExploreFeatureCandidate {
                id: "ad".into(), url: "https://ads.doubleclick.net/click".into(),
                text: "Upgrade to Premium High-Speed Download".into(), dom_region: "aside".into(), base_score: 15.0, is_ad: true, ..Default::default()
            },
        ];
        let ctx = ExploreFeaturePageContext { page_title: "Game Setup v1.2".into(), source_url: "https://example.org/game".into(), ..Default::default() };
        let feats = extract_page_features(&cands, &ctx);
        let (s_real, s_ad) = (model.predict_score_0_100(&feats[0]), model.predict_score_0_100(&feats[1]));
        assert!(s_real >= 85, "expected real download >= 85, got {s_real}");
        assert!(s_ad <= 15, "expected ad/chrome <= 15, got {s_ad}");
        let top3 = model.explain_top_features(&feats[0], 3);
        assert_eq!(top3.len(), 3);
        assert!(top3[0].1.abs() >= top3[1].1.abs());
    }
}
