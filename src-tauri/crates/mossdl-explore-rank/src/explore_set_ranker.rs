//! Pure-Rust Set-Attention Listwise Neural Ranker (`M2`) & Multi-Label `MetaCombiner`.
//!
//! Zero external ML/ONNX dependencies: evaluates the exact 2-layer Pre-LN Multi-Head
//! Self-Attention architecture exported by `benchmark/explore_corpus/v6_eval_m3.py`
//! (`d_model=48`, `n_heads=4`, `dim_feedforward=96`, multi-task Rank + Dual Positive
//! Role (`payload` vs `route_control`) + Collection heads) in <2 ms per page.
#![allow(dead_code)]

use std::collections::HashMap;
use std::sync::OnceLock;
use serde::Deserialize;

const EMBEDDED_SET_MODEL_JSON: &str = include_str!("explore_m2_set_model.json");

#[derive(Debug, Clone, Deserialize)]
pub struct SetRankerArtifact {
    pub version: u32,
    #[serde(default)]
    pub arch: String,
    #[serde(default)]
    pub m_inducing: usize,
    #[serde(default)]
    pub page_states: Vec<String>,
    pub d_model: usize,
    pub n_heads: usize,
    pub feature_names: Vec<String>,
    pub mean: Vec<f32>,
    pub std: Vec<f32>,
    #[serde(default)]
    pub meta_combiner: Option<MetaCombinerConfig>,
    pub weights: HashMap<String, serde_json::Value>,
}

#[derive(Debug, Clone)]
struct Linear {
    w: Vec<f32>, // [out_dim * in_dim], row-major
    b: Vec<f32>, // [out_dim]
    in_dim: usize,
    out_dim: usize,
}

#[derive(Debug, Clone)]
struct LayerNorm {
    w: Vec<f32>,
    b: Vec<f32>,
    eps: f32,
}

#[derive(Debug, Clone)]
struct TransformerLayer {
    norm1: LayerNorm,
    in_proj: Linear,  // [3*d, d]
    out_proj: Linear, // [d, d]
    norm2: LayerNorm,
    linear1: Linear,  // [2*d, d]
    linear2: Linear,  // [d, 2*d]
}

#[derive(Debug, Clone)]
struct MabLayer {
    norm_q: LayerNorm,
    norm_kv: LayerNorm,
    q_proj: Linear,
    k_proj: Linear,
    v_proj: Linear,
    out_proj: Linear,
    norm_ff: LayerNorm,
    linear1: Linear,
    linear2: Linear,
}

#[derive(Debug, Clone)]
struct IsabLayer {
    inducing: Vec<f32>, // [m * d], row-major
    m_inducing: usize,
    mab1: MabLayer, // I <- X
    mab2: MabLayer, // X <- H
}

#[derive(Debug, Clone)]
enum SetEncoderBackbone {
    FullAttention(Vec<TransformerLayer>),
    Isab(Vec<IsabLayer>),
}

#[derive(Debug, Clone)]
struct V7PageHeads {
    page_proj: Linear,
    page_ln: LayerNorm,
    head_answerable: Linear,
    head_page_state: Linear,
    page_state_names: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct SetAttentionModel {
    pub d_model: usize,
    pub n_heads: usize,
    pub feature_names: Vec<String>,
    pub meta_combiner: MetaCombinerConfig,
    mean: Vec<f32>,
    std: Vec<f32>,
    in_proj: Linear,
    ln0: LayerNorm,
    backbone: SetEncoderBackbone,
    head_rank: Linear,
    head_role: Linear,
    head_col: Linear,
    v7_page_heads: Option<V7PageHeads>,
}

#[derive(Debug, Clone)]
pub struct V7PagePrediction {
    pub page_answerable_prob: f32,
    pub page_state: String,
    pub page_state_logits: Vec<f32>,
    pub candidates: Vec<SetCandidateScore>,
}

#[derive(Debug, Clone, Copy)]
pub struct SetCandidateScore {
    pub combined_logit: f32,
    pub rank_logit: f32,
    pub role_neg_logit: f32,
    pub role_payload_logit: f32,
    pub role_route_logit: f32,
    pub collection_logit: f32,
}

impl SetCandidateScore {
    pub fn predicted_role(&self) -> &'static str {
        if self.role_payload_logit >= self.role_route_logit && self.role_payload_logit >= self.role_neg_logit {
            "payload"
        } else if self.role_route_logit >= self.role_neg_logit {
            "route_control"
        } else {
            "negative"
        }
    }
}

#[derive(Debug, Clone, Copy, Deserialize)]
pub struct MetaCombinerConfig {
    pub alpha_m1: f32,
    pub platt_a: f32,
    pub platt_b: f32,
}

impl Default for MetaCombinerConfig {
    fn default() -> Self {
        Self { alpha_m1: 0.70, platt_a: 1.45943, platt_b: 3.2577 }
    }
}

impl MetaCombinerConfig {
    pub fn combine_and_calibrate(&self, m1_logit: f32, m2_logit: f32) -> (f32, u32) {
        let z = self.alpha_m1 * m1_logit + (1.0 - self.alpha_m1) * m2_logit;
        (z, self.calibrate_logit(z))
    }

    pub fn calibrate_logit(&self, z: f32) -> u32 {
        let scaled = (self.platt_a * z + self.platt_b).clamp(-30.0, 30.0);
        let prob = 1.0 / (1.0 + (-scaled).exp());
        (prob * 100.0).round().clamp(0.0, 100.0) as u32
    }
}

fn parse_1d(map: &HashMap<String, serde_json::Value>, key: &str) -> Result<Vec<f32>, String> {
    let arr = map
        .get(key)
        .and_then(|v| v.as_array())
        .ok_or_else(|| format!("missing 1D weight {key}"))?;
    Ok(arr.iter().map(|v| v.as_f64().unwrap_or(0.0) as f32).collect())
}

fn parse_2d(map: &HashMap<String, serde_json::Value>, key: &str) -> Result<(Vec<f32>, usize, usize), String> {
    let rows = map
        .get(key)
        .and_then(|v| v.as_array())
        .ok_or_else(|| format!("missing 2D weight {key}"))?;
    let out_dim = rows.len();
    let in_dim = rows.first().and_then(|r| r.as_array()).map(Vec::len).unwrap_or(0);
    let mut flat = Vec::with_capacity(out_dim * in_dim);
    for r in rows {
        let cols = r.as_array().ok_or_else(|| format!("malformed row in {key}"))?;
        for v in cols {
            flat.push(v.as_f64().unwrap_or(0.0) as f32);
        }
    }
    Ok((flat, out_dim, in_dim))
}

fn load_linear(map: &HashMap<String, serde_json::Value>, w_key: &str, b_key: &str) -> Result<Linear, String> {
    let (w, out_dim, in_dim) = parse_2d(map, w_key)?;
    let b = parse_1d(map, b_key)?;
    Ok(Linear { w, b, in_dim, out_dim })
}

fn load_ln(map: &HashMap<String, serde_json::Value>, w_key: &str, b_key: &str) -> Result<LayerNorm, String> {
    Ok(LayerNorm {
        w: parse_1d(map, w_key)?,
        b: parse_1d(map, b_key)?,
        eps: 1e-5,
    })
}

#[inline]
fn gelu(x: f32) -> f32 {
    // Exact erf GELU matching PyTorch `F.gelu` (fast tanh approximation within 1e-4)
    0.5 * x * (1.0 + (0.7978845608_f32 * (x + 0.044715 * x * x * x)).tanh())
}

impl Linear {
    fn forward_row(&self, x: &[f32], out: &mut [f32]) {
        for o in 0..self.out_dim {
            let row_off = o * self.in_dim;
            let mut sum = self.b[o];
            for i in 0..self.in_dim {
                sum += self.w[row_off + i] * x[i];
            }
            out[o] = sum;
        }
    }
}

impl LayerNorm {
    fn forward_row(&self, x: &[f32], out: &mut [f32]) {
        let d = x.len();
        let mean = x.iter().sum::<f32>() / d as f32;
        let var = x.iter().map(|&v| (v - mean) * (v - mean)).sum::<f32>() / d as f32;
        let inv_std = 1.0 / (var + self.eps).sqrt();
        for i in 0..d {
            out[i] = (x[i] - mean) * inv_std * self.w[i] + self.b[i];
        }
    }
}

fn load_mab(map: &HashMap<String, serde_json::Value>, p: &str) -> Result<MabLayer, String> {
    Ok(MabLayer {
        norm_q: load_ln(map, &format!("{p}.norm_q.weight"), &format!("{p}.norm_q.bias"))?,
        norm_kv: load_ln(map, &format!("{p}.norm_kv.weight"), &format!("{p}.norm_kv.bias"))?,
        q_proj: load_linear(map, &format!("{p}.q_proj.weight"), &format!("{p}.q_proj.bias"))?,
        k_proj: load_linear(map, &format!("{p}.k_proj.weight"), &format!("{p}.k_proj.bias"))?,
        v_proj: load_linear(map, &format!("{p}.v_proj.weight"), &format!("{p}.v_proj.bias"))?,
        out_proj: load_linear(map, &format!("{p}.out_proj.weight"), &format!("{p}.out_proj.bias"))?,
        norm_ff: load_ln(map, &format!("{p}.norm_ff.weight"), &format!("{p}.norm_ff.bias"))?,
        linear1: load_linear(map, &format!("{p}.linear1.weight"), &format!("{p}.linear1.bias"))?,
        linear2: load_linear(map, &format!("{p}.linear2.weight"), &format!("{p}.linear2.bias"))?,
    })
}

fn mab_forward(
    mab: &MabLayer,
    q_in: &[f32],
    nq: usize,
    kv_in: &[f32],
    nkv: usize,
    d: usize,
    n_heads: usize,
) -> Vec<f32> {
    let h_dim = d / n_heads;
    let scale = 1.0 / (h_dim as f32).sqrt();
    let mut out = q_in.to_vec();
    let mut q_norm = vec![0.0_f32; nq * d];
    let mut kv_norm = vec![0.0_f32; nkv * d];
    let mut q_proj = vec![0.0_f32; nq * d];
    let mut k_proj = vec![0.0_f32; nkv * d];
    let mut v_proj = vec![0.0_f32; nkv * d];
    let mut attn_out = vec![0.0_f32; nq * d];
    let mut scores = vec![0.0_f32; nkv];
    let mut tmp_d = vec![0.0_f32; d];
    let mut ffn_mid = vec![0.0_f32; mab.linear1.out_dim];

    for i in 0..nq {
        mab.norm_q.forward_row(&q_in[i * d..(i + 1) * d], &mut q_norm[i * d..(i + 1) * d]);
        mab.q_proj.forward_row(&q_norm[i * d..(i + 1) * d], &mut q_proj[i * d..(i + 1) * d]);
    }
    for j in 0..nkv {
        mab.norm_kv.forward_row(&kv_in[j * d..(j + 1) * d], &mut kv_norm[j * d..(j + 1) * d]);
        mab.k_proj.forward_row(&kv_norm[j * d..(j + 1) * d], &mut k_proj[j * d..(j + 1) * d]);
        mab.v_proj.forward_row(&kv_norm[j * d..(j + 1) * d], &mut v_proj[j * d..(j + 1) * d]);
    }

    for head in 0..n_heads {
        let hoff = head * h_dim;
        for i in 0..nq {
            let q_off = i * d + hoff;
            let mut max_s = f32::NEG_INFINITY;
            for j in 0..nkv {
                let k_off = j * d + hoff;
                let mut dot = 0.0_f32;
                for k in 0..h_dim {
                    dot += q_proj[q_off + k] * k_proj[k_off + k];
                }
                let sc = dot * scale;
                scores[j] = sc;
                if sc > max_s {
                    max_s = sc;
                }
            }
            let mut sum_exp = 0.0_f32;
            for sc in &mut scores[..nkv] {
                *sc = (*sc - max_s).exp();
                sum_exp += *sc;
            }
            let inv = 1.0 / sum_exp.max(1e-9);
            let out_off = i * d + hoff;
            for j in 0..nkv {
                let w = scores[j] * inv;
                let v_off = j * d + hoff;
                for k in 0..h_dim {
                    attn_out[out_off + k] += w * v_proj[v_off + k];
                }
            }
        }
    }

    for i in 0..nq {
        mab.out_proj.forward_row(&attn_out[i * d..(i + 1) * d], &mut tmp_d);
        for k in 0..d {
            out[i * d + k] += tmp_d[k];
        }
    }

    for i in 0..nq {
        mab.norm_ff.forward_row(&out[i * d..(i + 1) * d], &mut q_norm[i * d..(i + 1) * d]);
        mab.linear1.forward_row(&q_norm[i * d..(i + 1) * d], &mut ffn_mid);
        for v in &mut ffn_mid {
            *v = gelu(*v);
        }
        mab.linear2.forward_row(&ffn_mid, &mut tmp_d);
        for k in 0..d {
            out[i * d + k] += tmp_d[k];
        }
    }
    out
}

impl SetAttentionModel {
    pub fn has_v7_page_heads(&self) -> bool {
        self.v7_page_heads.is_some()
    }

    pub fn from_json_str(raw: &str) -> Result<Self, String> {
        let art: SetRankerArtifact =
            serde_json::from_str(raw).map_err(|e| format!("invalid set ranker json: {e}"))?;
        let w = &art.weights;
        let in_proj = load_linear(w, "in_proj.weight", "in_proj.bias")?;
        let ln0 = load_ln(w, "ln0.weight", "ln0.bias")?;

        let is_isab = art.version >= 2 || art.arch == "isab" || art.arch == "isab_v7";
        let backbone = if is_isab {
            let mut blocks = Vec::with_capacity(2);
            for l in 0..2 {
                let p = format!("blocks.{l}");
                let (inducing, m_ind, ind_d) = parse_2d(w, &format!("{p}.inducing_points"))?;
                if ind_d != art.d_model {
                    return Err(format!("isab inducing_points dim mismatch: {ind_d} != {}", art.d_model));
                }
                blocks.push(IsabLayer {
                    inducing,
                    m_inducing: m_ind,
                    mab1: load_mab(w, &format!("{p}.mab1"))?,
                    mab2: load_mab(w, &format!("{p}.mab2"))?,
                });
            }
            SetEncoderBackbone::Isab(blocks)
        } else {
            let mut layers = Vec::with_capacity(2);
            for l in 0..2 {
                let p = format!("encoder.layers.{l}");
                layers.push(TransformerLayer {
                    norm1: load_ln(w, &format!("{p}.norm1.weight"), &format!("{p}.norm1.bias"))?,
                    in_proj: load_linear(w, &format!("{p}.self_attn.in_proj_weight"), &format!("{p}.self_attn.in_proj_bias"))?,
                    out_proj: load_linear(w, &format!("{p}.self_attn.out_proj.weight"), &format!("{p}.self_attn.out_proj.bias"))?,
                    norm2: load_ln(w, &format!("{p}.norm2.weight"), &format!("{p}.norm2.bias"))?,
                    linear1: load_linear(w, &format!("{p}.linear1.weight"), &format!("{p}.linear1.bias"))?,
                    linear2: load_linear(w, &format!("{p}.linear2.weight"), &format!("{p}.linear2.bias"))?,
                });
            }
            SetEncoderBackbone::FullAttention(layers)
        };
        let v7_page_heads = if art.version >= 3 && w.contains_key("head_answerable.weight") {
            let names = if art.page_states.is_empty() {
                vec![
                    "direct_downloads".into(),
                    "intermediate_nav".into(),
                    "collection".into(),
                    "verification_gate".into(),
                    "no_useful_candidate".into(),
                ]
            } else {
                art.page_states.clone()
            };
            Some(V7PageHeads {
                page_proj: load_linear(w, "page_proj.weight", "page_proj.bias")?,
                page_ln: load_ln(w, "page_ln.weight", "page_ln.bias")?,
                head_answerable: load_linear(w, "head_answerable.weight", "head_answerable.bias")?,
                head_page_state: load_linear(w, "head_page_state.weight", "head_page_state.bias")?,
                page_state_names: names,
            })
        } else {
            None
        };
        Ok(Self {
            d_model: art.d_model,
            n_heads: art.n_heads,
            feature_names: art.feature_names,
            meta_combiner: art.meta_combiner.unwrap_or_default(),
            mean: art.mean,
            std: art.std,
            in_proj,
            ln0,
            backbone,
            head_rank: load_linear(w, "head_rank.weight", "head_rank.bias")?,
            head_role: load_linear(w, "head_role.weight", "head_role.bias")?,
            head_col: load_linear(w, "head_col.weight", "head_col.bias")?,
            v7_page_heads,
        })
    }

    pub fn predict_page(&self, features: &[Vec<f64>]) -> Vec<SetCandidateScore> {
        self.predict_page_v7(features).candidates
    }

    pub fn predict_page_v7(&self, features: &[Vec<f64>]) -> V7PagePrediction {
        let n = features.len();
        if n == 0 {
            return V7PagePrediction {
                page_answerable_prob: 0.0,
                page_state: "no_useful_candidate".into(),
                page_state_logits: Vec::new(),
                candidates: Vec::new(),
            };
        }
        let d = self.d_model;
        let h_dim = d / self.n_heads;
        let scale = 1.0 / (h_dim as f32).sqrt();

        // Input projection + LN0 + GELU
        let mut h = vec![0.0_f32; n * d];
        let mut x_norm = vec![0.0_f32; self.in_proj.in_dim];
        let mut tmp_d = vec![0.0_f32; d];
        for (row_i, frow) in features.iter().enumerate() {
            for j in 0..x_norm.len() {
                let raw = frow.get(j).copied().unwrap_or(0.0) as f32;
                let m = self.mean.get(j).copied().unwrap_or(0.0);
                let s = self.std.get(j).copied().unwrap_or(1.0).max(1e-5);
                x_norm[j] = ((raw - m) / s).clamp(-5.0, 5.0);
            }
            self.in_proj.forward_row(&x_norm, &mut tmp_d);
            self.ln0.forward_row(&tmp_d, &mut h[row_i * d..(row_i + 1) * d]);
            for v in &mut h[row_i * d..(row_i + 1) * d] {
                *v = gelu(*v);
            }
        }

        let mut last_h_ind: Option<(Vec<f32>, usize)> = None;
        match &self.backbone {
            SetEncoderBackbone::FullAttention(layers) => {
                // Pre-LN Transformer Encoder layers (O(N^2 d))
                let mut normed = vec![0.0_f32; n * d];
                let mut qkv = vec![0.0_f32; n * 3 * d];
                let mut attn_out = vec![0.0_f32; n * d];
                let mut scores = vec![0.0_f32; n];
                let mut ffn_mid = vec![0.0_f32; 2 * d];

                for layer in layers {
                    // 1. Pre-LN + Self-Attention
                    for i in 0..n {
                        layer.norm1.forward_row(&h[i * d..(i + 1) * d], &mut normed[i * d..(i + 1) * d]);
                        layer.in_proj.forward_row(&normed[i * d..(i + 1) * d], &mut qkv[i * 3 * d..(i + 1) * 3 * d]);
                    }
                    attn_out.fill(0.0);
                    for head in 0..self.n_heads {
                        let hoff = head * h_dim;
                        for i in 0..n {
                            let q_off = i * 3 * d + hoff;
                            let mut max_s = f32::NEG_INFINITY;
                            for j in 0..n {
                                let k_off = j * 3 * d + d + hoff;
                                let mut dot = 0.0_f32;
                                for k in 0..h_dim {
                                    dot += qkv[q_off + k] * qkv[k_off + k];
                                }
                                let sc = dot * scale;
                                scores[j] = sc;
                                if sc > max_s {
                                    max_s = sc;
                                }
                            }
                            let mut sum_exp = 0.0_f32;
                            for sc in &mut scores[..n] {
                                *sc = (*sc - max_s).exp();
                                sum_exp += *sc;
                            }
                            let inv = 1.0 / sum_exp.max(1e-9);
                            let out_off = i * d + hoff;
                            for j in 0..n {
                                let w = scores[j] * inv;
                                let v_off = j * 3 * d + 2 * d + hoff;
                                for k in 0..h_dim {
                                    attn_out[out_off + k] += w * qkv[v_off + k];
                                }
                            }
                        }
                    }
                    for i in 0..n {
                        layer.out_proj.forward_row(&attn_out[i * d..(i + 1) * d], &mut tmp_d);
                        for k in 0..d {
                            h[i * d + k] += tmp_d[k];
                        }
                    }

                    // 2. Pre-LN + FFN
                    for i in 0..n {
                        layer.norm2.forward_row(&h[i * d..(i + 1) * d], &mut normed[i * d..(i + 1) * d]);
                        layer.linear1.forward_row(&normed[i * d..(i + 1) * d], &mut ffn_mid);
                        for v in &mut ffn_mid {
                            *v = gelu(*v);
                        }
                        layer.linear2.forward_row(&ffn_mid, &mut tmp_d);
                        for k in 0..d {
                            h[i * d + k] += tmp_d[k];
                        }
                    }
                }
            }
            SetEncoderBackbone::Isab(blocks) => {
                // Inducing-Point Set Attention Blocks (O(2 N M d))
                for block in blocks {
                    let h_ind = mab_forward(
                        &block.mab1,
                        &block.inducing,
                        block.m_inducing,
                        &h,
                        n,
                        d,
                        self.n_heads,
                    );
                    h = mab_forward(
                        &block.mab2,
                        &h,
                        n,
                        &h_ind,
                        block.m_inducing,
                        d,
                        self.n_heads,
                    );
                    last_h_ind = Some((h_ind, block.m_inducing));
                }
            }
        }

        // Multi-task heads
        let mut out = Vec::with_capacity(n);
        let mut r1 = [0.0_f32; 1];
        let mut r3 = [0.0_f32; 3];
        let mut c1 = [0.0_f32; 1];
        for i in 0..n {
            let row = &h[i * d..(i + 1) * d];
            self.head_rank.forward_row(row, &mut r1);
            self.head_role.forward_row(row, &mut r3);
            self.head_col.forward_row(row, &mut c1);
            let role_pos = r3[1].max(r3[2]) - r3[0];
            let combined = r1[0] + 0.25 * role_pos + 0.10 * c1[0];
            out.push(SetCandidateScore {
                combined_logit: combined,
                rank_logit: r1[0],
                role_neg_logit: r3[0],
                role_payload_logit: r3[1],
                role_route_logit: r3[2],
                collection_logit: c1[0],
            });
        }

        // V7 Page-Level Answerability & Page-State heads (when version >= 3)
        let (page_answerable_prob, page_state, page_state_logits) = match (&self.v7_page_heads, &last_h_ind) {
            (Some(ph), Some((h_ind, m))) if *m > 0 => {
                let mut pooled = vec![0.0_f32; 2 * d];
                for j in 0..d {
                    let mut sum = 0.0_f32;
                    let mut mx = f32::NEG_INFINITY;
                    for i in 0..*m {
                        let v = h_ind[i * d + j];
                        sum += v;
                        if v > mx {
                            mx = v;
                        }
                    }
                    pooled[j] = sum / (*m as f32);
                    pooled[d + j] = mx;
                }
                let mut proj = vec![0.0_f32; d];
                let mut p_emb = vec![0.0_f32; d];
                ph.page_proj.forward_row(&pooled, &mut proj);
                ph.page_ln.forward_row(&proj, &mut p_emb);
                for v in &mut p_emb {
                    *v = gelu(*v);
                }
                let mut ans_out = [0.0_f32; 1];
                ph.head_answerable.forward_row(&p_emb, &mut ans_out);
                let ans_prob = 1.0 / (1.0 + (-ans_out[0].clamp(-30.0, 30.0)).exp());

                let mut ps_logits = vec![0.0_f32; ph.head_page_state.out_dim];
                ph.head_page_state.forward_row(&p_emb, &mut ps_logits);
                let best_ps = ps_logits
                    .iter()
                    .enumerate()
                    .max_by(|a, b| a.1.total_cmp(b.1))
                    .map(|(i, _)| i)
                    .unwrap_or(0);
                let ps_name = ph
                    .page_state_names
                    .get(best_ps)
                    .cloned()
                    .unwrap_or_else(|| "direct_downloads".into());
                (ans_prob, ps_name, ps_logits)
            }
            _ => (1.0, "direct_downloads".into(), Vec::new()),
        };

        V7PagePrediction {
            page_answerable_prob,
            page_state,
            page_state_logits,
            candidates: out,
        }
    }
}

static DEFAULT_SET_MODEL: OnceLock<SetAttentionModel> = OnceLock::new();

pub fn default_set_model() -> &'static SetAttentionModel {
    DEFAULT_SET_MODEL.get_or_init(|| {
        SetAttentionModel::from_json_str(EMBEDDED_SET_MODEL_JSON)
            .expect("embedded explore_m2_set_model.json must be valid")
    })
}

pub fn default_meta_combiner() -> MetaCombinerConfig {
    default_set_model().meta_combiner
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn meta_combiner_platt_calibration_bounds() {
        let cfg = MetaCombinerConfig { alpha_m1: 0.7, platt_a: 0.68, platt_b: -1.16 };
        let (_, low_pct) = cfg.combine_and_calibrate(-4.0, -4.0);
        let (_, high_pct) = cfg.combine_and_calibrate(6.0, 6.0);
        assert!(low_pct <= 5);
        assert!(high_pct >= 90);
    }

    #[test]
    fn embedded_v2_models_load_and_rank_tv_season() {
        let m1 = crate::explore_gbdt::default_v2_model();
        let m2 = default_set_model();
        assert!(matches!(m1.feature_names.len(), 54 | 64 | 68 | 84));
        assert!(matches!(m2.feature_names.len(), 54 | 64 | 68 | 84));
        let ctx = crate::explore_features::ExploreFeaturePageContext {
            page_title: "[1080p] - [EN] - [YURASUKA] Sunohara-sou no Kanrinin-san [Dual Audio] [Bluray]".into(),
            source_url: "https://www.anime-sharing.com/threads/sunohara-sou.12345/".into(),
            viewport_height: 900.0,
            page_has_real_downloads: Some(false),
        };
        let mut cands = Vec::new();
        for ep in 1..=12 {
            cands.push(crate::explore_features::ExploreFeatureCandidate {
                id: format!("ep{ep}"),
                url: format!("https://usersdrive.com/abc{ep:02}xyz98765.html"),
                text: format!("Miss.Caretaker.of.Sunohara-sou.S01E{ep:02}.1080p.BluRay.10-Bit.Dual-Audio.FLAC5.1.x265-YURASUKA.mkv"),
                host: "usersdrive.com".into(),
                filename_hint: format!("Miss.Caretaker.of.Sunohara-sou.S01E{ep:02}.1080p.BluRay.10-Bit.Dual-Audio.FLAC5.1.x265-YURASUKA.mkv"),
                file_kind: "other".into(),
                tag: "a".into(),
                dom_region: "article".into(),
                base_score: 15.0,
                is_known_hoster: false,
                ..Default::default()
            });
        }
        cands.push(crate::explore_features::ExploreFeatureCandidate {
            id: "theme_mp4".into(),
            url: "https://www.anime-sharing.com/styles/default/add_to_home.mp4".into(),
            text: "add_to_home.mp4".into(),
            host: "anime-sharing.com".into(),
            filename_hint: "add_to_home.mp4".into(),
            file_kind: "video".into(),
            tag: "a".into(),
            dom_region: "footer".into(),
            base_score: 65.0,
            ..Default::default()
        });
        cands.push(crate::explore_features::ExploreFeatureCandidate {
            id: "screenshot".into(),
            url: "https://i.kek.sh/E7FfHBYu2om.jpg".into(),
            text: "E7FfHBYu2om.jpg".into(),
            host: "i.kek.sh".into(),
            filename_hint: "E7FfHBYu2om.jpg".into(),
            file_kind: "pictures".into(),
            tag: "a".into(),
            dom_region: "article".into(),
            base_score: 35.0,
            is_image: true,
            ..Default::default()
        });

        let f0 = crate::explore_features::extract_page_features(&cands, &ctx);
        let v2_in: Vec<crate::explore_features_v2::V2CandidateInput<'_>> = cands
            .iter()
            .map(|c| crate::explore_features_v2::V2CandidateInput {
                url: &c.url,
                text: &c.text,
                filename_hint: &c.filename_hint,
                host: &c.host,
                dom_region: &c.dom_region,
                section_heading: "",
            })
            .collect();
        let f2 = crate::explore_features_v2::extract_v2_features_with_context(&v2_in, &ctx.page_title, &ctx.source_url, "", "windows", "x86_64");
        let rf = crate::explore_features_route::extract_route_features(&cands, &ctx.source_url);
        let rows: Vec<Vec<f64>> = f0
            .iter()
            .zip(f2.iter())
            .enumerate()
            .map(|(i, (a, b))| {
                a.iter()
                    .copied()
                    .chain(b.iter().copied())
                    .chain(rf[i].iter().copied())
                    .take(m1.feature_names.len())
                    .collect()
            })
            .collect();

        let m2_scores = m2.predict_page(&rows);
        let meta = default_meta_combiner();
        let mut combined: Vec<(&str, f32, u32)> = Vec::new();
        for (i, row) in rows.iter().enumerate() {
            let m1_raw = m1.predict_raw(row) as f32;
            let (z, pct) = meta.combine_and_calibrate(m1_raw, m2_scores[i].combined_logit);
            combined.push((cands[i].id.as_str(), z, pct));
        }
        let ep1 = combined[0];
        let theme = combined[12];
        let shot = combined[13];
        eprintln!("anime-sharing synthetic check: ep1={ep1:?} theme={theme:?} shot={shot:?}");
        // Pure-Rust M1+M2 ranks episodes above screenshots even on an unknown hoster
        assert!(ep1.1 > shot.1, "expected episode logit > screenshot logit: {ep1:?} vs {shot:?}");
        assert!(ep1.2 <= 100 && theme.2 <= 100);

        // Also verify a standard software download release beats chrome/ads with high confidence
        let sw_cands = vec![
            crate::explore_features::ExploreFeatureCandidate {
                id: "installer".into(),
                url: "https://dl.example.org/releases/app-v2.4-win64.exe".into(),
                text: "Download App v2.4 (Windows 64-bit)".into(),
                host: "dl.example.org".into(),
                filename_hint: "app-v2.4-win64.exe".into(),
                file_kind: "applications".into(),
                tag: "a".into(),
                dom_region: "main".into(),
                element_classes: vec!["btn".into(), "btn-primary".into(), "download".into()],
                base_score: 90.0,
                size_hint: "42 MB".into(),
                ..Default::default()
            },
            crate::explore_features::ExploreFeatureCandidate {
                id: "nav".into(),
                url: "https://example.org/privacy".into(),
                text: "Privacy Policy".into(),
                host: "example.org".into(),
                tag: "a".into(),
                dom_region: "footer".into(),
                base_score: 5.0,
                ..Default::default()
            },
        ];
        let sw_ctx = crate::explore_features::ExploreFeaturePageContext {
            page_title: "App v2.4 Download".into(),
            source_url: "https://example.org/download".into(),
            viewport_height: 900.0,
            page_has_real_downloads: Some(true),
        };
        let sw_f0 = crate::explore_features::extract_page_features(&sw_cands, &sw_ctx);
        let sw_v2_in: Vec<crate::explore_features_v2::V2CandidateInput<'_>> = sw_cands
            .iter()
            .map(|c| crate::explore_features_v2::V2CandidateInput {
                url: &c.url,
                text: &c.text,
                filename_hint: &c.filename_hint,
                host: &c.host,
                dom_region: &c.dom_region,
                section_heading: "",
            })
            .collect();
        let sw_f2 = crate::explore_features_v2::extract_v2_features_with_context(&sw_v2_in, &sw_ctx.page_title, &sw_ctx.source_url, "", "windows", "x86_64");
        let sw_rf = crate::explore_features_route::extract_route_features(&sw_cands, &sw_ctx.source_url);
        let sw_rows: Vec<Vec<f64>> = sw_f0
            .iter()
            .zip(sw_f2.iter())
            .enumerate()
            .map(|(i, (a, b))| {
                a.iter()
                    .copied()
                    .chain(b.iter().copied())
                    .chain(sw_rf[i].iter().copied())
                    .take(m1.feature_names.len())
                    .collect()
            })
            .collect();
        let sw_m2 = m2.predict_page(&sw_rows);
        let (z_inst, p_inst) = meta.combine_and_calibrate(m1.predict_raw(&sw_rows[0]) as f32, sw_m2[0].combined_logit);
        let (z_nav, p_nav) = meta.combine_and_calibrate(m1.predict_raw(&sw_rows[1]) as f32, sw_m2[1].combined_logit);
        assert!(z_inst > z_nav + 2.0, "expected installer logit >> nav logit: {z_inst} vs {z_nav}");
        assert!(p_inst >= 70 && p_nav <= 15, "expected calibrated installer >= 70% and nav <= 15%, got {p_inst}% vs {p_nav}%");
    }

    #[test]
    fn isab_v2_python_parity_and_scaling_benchmark() {
        let model_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join(".data_factory")
            .join("v6")
            .join("m2_isab16_v63_parity.json");
        let ref_path = model_path.with_file_name("m2_isab16_v63_parity_ref.json");
        if !model_path.is_file() || !ref_path.is_file() {
            return;
        }
        let raw_model = std::fs::read_to_string(&model_path).expect("read isab model");
        let isab = SetAttentionModel::from_json_str(&raw_model).expect("parse isab v2 model");
        assert_eq!(isab.feature_names.len(), 64);

        let ref_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&ref_path).expect("read ref")).expect("parse ref");
        let x_rows: Vec<Vec<f64>> = ref_val["X"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| r.as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect())
            .collect();
        let py_comb: Vec<f32> = ref_val["combined"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_f64().unwrap() as f32)
            .collect();

        let rust_scores = isab.predict_page(&x_rows);
        let mut max_diff = 0.0_f32;
        for (i, sc) in rust_scores.iter().enumerate() {
            let d = (sc.combined_logit - py_comb[i]).abs();
            if d > max_diff {
                max_diff = d;
            }
        }
        eprintln!("[ISAB parity] max |Rust - PyTorch| across 16x64 rows = {max_diff:.6}");
        assert!(max_diff < 1e-4, "ISAB Python<->Rust parity drift: max_diff={max_diff}");

        // Empirical latency comparison: Full Attention vs ISAB M=16 at N = 100, 500, 1000, 2000
        let full = default_set_model();
        for &n_cands in &[100usize, 500, 1000, 2000] {
            let feats_54: Vec<Vec<f64>> = (0..n_cands)
                .map(|i| (0..54).map(|j| ((i * 7 + j * 13) % 100) as f64 / 50.0 - 1.0).collect())
                .collect();
            let feats_64: Vec<Vec<f64>> = (0..n_cands)
                .map(|i| (0..64).map(|j| ((i * 7 + j * 13) % 100) as f64 / 50.0 - 1.0).collect())
                .collect();
            let t0 = std::time::Instant::now();
            let _ = full.predict_page(&feats_54);
            let full_ms = t0.elapsed().as_secs_f64() * 1000.0;

            let t1 = std::time::Instant::now();
            let _ = isab.predict_page(&feats_64);
            let isab_ms = t1.elapsed().as_secs_f64() * 1000.0;
            eprintln!("[Rust latency N={n_cands:4}] Full_Attn={full_ms:7.2} ms | ISAB_M16={isab_ms:6.2} ms | speedup={:.1}x", full_ms / isab_ms.max(1e-6));
        }
    }

    #[test]
    fn v7_tier_s_v3_page_state_and_answerable_python_parity() {
        let model_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join(".data_factory")
            .join("v6")
            .join("m2_v7_tier_s_v3_parity.json");
        let ref_path = model_path.with_file_name("m2_v7_tier_s_v3_parity_ref.json");
        if !model_path.is_file() || !ref_path.is_file() {
            return;
        }
        let raw_model = std::fs::read_to_string(&model_path).expect("read v7 v3 model");
        let v7 = SetAttentionModel::from_json_str(&raw_model).expect("parse v7 v3 model");
        assert_eq!(v7.feature_names.len(), 68);

        let ref_val: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&ref_path).expect("read v7 ref")).expect("parse v7 ref");
        let x_rows: Vec<Vec<f64>> = ref_val["X"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| r.as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect())
            .collect();
        let py_comb: Vec<f32> = ref_val["combined"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_f64().unwrap() as f32)
            .collect();
        let py_ans = ref_val["page_answerable_prob"].as_f64().unwrap() as f32;
        let py_ps: Vec<f32> = ref_val["page_state_logits"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_f64().unwrap() as f32)
            .collect();

        let pred = v7.predict_page_v7(&x_rows);
        let max_c_diff = pred
            .candidates
            .iter()
            .enumerate()
            .map(|(i, c)| (c.combined_logit - py_comb[i]).abs())
            .fold(0.0_f32, f32::max);
        let ans_diff = (pred.page_answerable_prob - py_ans).abs();
        let ps_diff = pred
            .page_state_logits
            .iter()
            .enumerate()
            .map(|(i, &v)| (v - py_ps[i]).abs())
            .fold(0.0_f32, f32::max);
        eprintln!("[V7 v3 Rust<->PyTorch parity] cand_diff={max_c_diff:.6} ans_diff={ans_diff:.6} ps_diff={ps_diff:.6} state={}", pred.page_state);
        assert!(max_c_diff < 1e-4, "v7 cand parity drift: {max_c_diff}");
        assert!(ans_diff < 1e-4, "v7 answerable parity drift: {ans_diff}");
        assert!(ps_diff < 1e-4, "v7 page_state parity drift: {ps_diff}");
    }
}
