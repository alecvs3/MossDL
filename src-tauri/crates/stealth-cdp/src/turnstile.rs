//! OOPIF / Shadow-DOM Cloudflare Turnstile interaction helper.
//!
//! Uses `Target.setAutoAttach(flatten: true)`, `DOM.getDocument(depth: -1, pierce: true)`,
//! `DOM.getContentQuads`, and human-like jittered `Input.dispatchMouseEvent` sequences
//! without ever calling `Runtime.enable`.

use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::transport::CdpTransport;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BoundingBox {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

impl BoundingBox {
    pub fn center(&self) -> (f64, f64) {
        (self.x + self.width / 2.0, self.y + self.height / 2.0)
    }
}

/// Enable flattened OOPIF auto-attach on a page session so cross-origin Turnstile
/// iframes can be inspected without pausing debugger execution.
pub async fn enable_oopif_auto_attach(
    transport: &CdpTransport,
    session_id: &str,
) -> Result<(), String> {
    transport
        .send(
            "Target.setAutoAttach",
            json!({
                "autoAttach": true,
                "waitForDebuggerOnStart": false,
                "flatten": true,
            }),
            Some(session_id),
        )
        .await?;
    Ok(())
}

/// Fetch the full DOM tree piercing both Shadow DOM roots and iframes.
pub async fn get_pierced_document(
    transport: &CdpTransport,
    session_id: &str,
) -> Result<Value, String> {
    let res = transport
        .send(
            "DOM.getDocument",
            json!({
                "depth": -1,
                "pierce": true,
            }),
            Some(session_id),
        )
        .await?;
    Ok(res.get("root").cloned().unwrap_or(res))
}

/// Fetch CDP content quads for a given `nodeId`.
pub async fn get_content_quads(
    transport: &CdpTransport,
    session_id: &str,
    node_id: i64,
) -> Result<Vec<Vec<f64>>, String> {
    let res = transport
        .send(
            "DOM.getContentQuads",
            json!({ "nodeId": node_id }),
            Some(session_id),
        )
        .await?;
    let mut quads = Vec::new();
    if let Some(arr) = res.get("quads").and_then(|v| v.as_array()) {
        for q in arr {
            if let Some(nums) = q.as_array() {
                let parsed: Vec<f64> = nums.iter().filter_map(|n| n.as_f64()).collect();
                if parsed.len() == 8 {
                    quads.push(parsed);
                }
            }
        }
    }
    Ok(quads)
}

/// Compute the bounding box of an 8-element CDP quad `[x1, y1, x2, y2, x3, y3, x4, y4]`.
pub fn quad_bounding_box(quad: &[f64]) -> Option<BoundingBox> {
    if quad.len() != 8 || quad.iter().any(|v| !v.is_finite()) {
        return None;
    }
    let xs = [quad[0], quad[2], quad[4], quad[6]];
    let ys = [quad[1], quad[3], quad[5], quad[7]];
    let min_x = xs.iter().copied().fold(f64::INFINITY, f64::min);
    let max_x = xs.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let min_y = ys.iter().copied().fold(f64::INFINITY, f64::min);
    let max_y = ys.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let width = max_x - min_x;
    let height = max_y - min_y;
    if width <= 0.0 || height <= 0.0 {
        return None;
    }
    Some(BoundingBox {
        x: min_x,
        y: min_y,
        width,
        height,
    })
}

/// Compute a deterministic, human-like jittered click point inside the inner 40%
/// of `bbox` (never dead-center, always strictly inside the box).
pub fn jittered_point_in_box(bbox: BoundingBox, seed: u64) -> (f64, f64) {
    // SplitMix64 mixing for clean uniform distribution from any seed
    let h1 = splitmix64(seed ^ 0x9E37_79B9_7F4A_7C15);
    let h2 = splitmix64(h1);
    let u1 = (h1 >> 11) as f64 / ((1u64 << 53) as f64); // [0, 1)
    let u2 = (h2 >> 11) as f64 / ((1u64 << 53) as f64); // [0, 1)

    let (cx, cy) = bbox.center();
    // Map [0, 1) to [-0.2, +0.2] of box dimensions
    let dx = (u1 - 0.5) * 0.4 * bbox.width;
    let dy = (u2 - 0.5) * 0.4 * bbox.height;
    // Avoid exact zero offset
    let dx = if dx.abs() < 0.25 && bbox.width >= 4.0 {
        0.5
    } else {
        dx
    };
    (cx + dx, cy + dy)
}

/// Compute human-like pre-press and hold delays (in milliseconds) from a seed.
pub fn human_click_delays_ms(seed: u64) -> (u64, u64) {
    let h1 = splitmix64(seed ^ 0xBF58_476D_1CE4_E5B9);
    let h2 = splitmix64(h1);
    let move_to_press = 35 + (h1 % 61); // 35..=95 ms
    let press_to_release = 40 + (h2 % 71); // 40..=110 ms
    (move_to_press, press_to_release)
}

/// Points of a slightly bent, decelerating way to the target, each with the pause after it. Ends exactly on the target.
pub fn human_path(x: f64, y: f64, seed: u64) -> Vec<(f64, f64, u64)> {
    let unit = |n: u64| (splitmix64(seed ^ n) >> 11) as f64 / (1u64 << 53) as f64;
    let steps = 8 + (splitmix64(seed) % 6) as usize;
    let (from_x, from_y) = ((x + 120.0 + 260.0 * unit(1)).max(1.0), (y + 60.0 + 160.0 * unit(2)).max(1.0));
    let bend = (unit(3) - 0.5) * 70.0;
    (1..=steps)
        .map(|i| {
            let t = i as f64 / steps as f64;
            let eased = 1.0 - (1.0 - t).powi(3);
            let off = bend * (std::f64::consts::PI * eased).sin();
            let point = if i == steps { (x, y) } else { (from_x + (x - from_x) * eased + off * 0.4, from_y + (y - from_y) * eased + off) };
            (point.0.max(0.0), point.1.max(0.0), 7 + (splitmix64(seed ^ (i as u64 + 10)) % 14))
        })
        .collect()
}

/// Dispatch a human-like trusted mouse click sequence:
/// `mouseMoved` -> jittered delay -> `mousePressed` -> jittered delay -> `mouseReleased`.
pub async fn dispatch_human_click(
    transport: &CdpTransport,
    session_id: &str,
    x: f64,
    y: f64,
    seed: Option<u64>,
) -> Result<(), String> {
    let s = seed.unwrap_or_else(default_time_seed);
    let (d1, d2) = human_click_delays_ms(s);

    for (px, py, pause) in human_path(x, y, s) {
        transport
            .send(
                "Input.dispatchMouseEvent",
                json!({ "type": "mouseMoved", "x": px, "y": py, "button": "none" }),
                Some(session_id),
            )
            .await?;
        tokio::time::sleep(Duration::from_millis(pause)).await;
    }

    tokio::time::sleep(Duration::from_millis(d1)).await;

    transport
        .send(
            "Input.dispatchMouseEvent",
            json!({
                "type": "mousePressed",
                "x": x,
                "y": y,
                "button": "left",
                "clickCount": 1,
            }),
            Some(session_id),
        )
        .await?;

    tokio::time::sleep(Duration::from_millis(d2)).await;

    transport
        .send(
            "Input.dispatchMouseEvent",
            json!({
                "type": "mouseReleased",
                "x": x,
                "y": y,
                "button": "left",
                "clickCount": 1,
            }),
            Some(session_id),
        )
        .await?;

    Ok(())
}

/// Recursively locate candidate Turnstile node IDs inside a pierced CDP DOM tree
/// (checks `children`, `shadowRoots`, and `contentDocument`).
pub fn find_turnstile_node_ids(node: &Value) -> Vec<i64> {
    let mut out = Vec::new();
    walk_dom_for_turnstile(node, false, &mut out);
    out
}

/// `inside`: within a check's own frame. A checkbox elsewhere is a newsletter or an agreement.
fn walk_dom_for_turnstile(node: &Value, inside: bool, out: &mut Vec<i64>) {
    if is_turnstile_node(node, inside) {
        if let Some(id) = node.get("nodeId").and_then(|v| v.as_i64()) {
            if !out.contains(&id) {
                out.push(id);
            }
        }
    }
    for key in ["children", "shadowRoots"] {
        if let Some(arr) = node.get(key).and_then(|v| v.as_array()) {
            for child in arr {
                walk_dom_for_turnstile(child, inside, out);
            }
        }
    }
    if let Some(doc) = node.get("contentDocument") {
        walk_dom_for_turnstile(doc, inside || crate::challenge::is_check_frame(node), out);
    }
}

fn is_turnstile_node(node: &Value, inside: bool) -> bool {
    let name = node
        .get("nodeName")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let attrs = node.get("attributes").and_then(|v| v.as_array());
    if let Some(pairs) = attrs {
        let mut iter = pairs.iter().filter_map(|v| v.as_str());
        while let (Some(k), Some(v)) = (iter.next(), iter.next()) {
            let kl = k.to_ascii_lowercase();
            let vl = v.to_ascii_lowercase();
            if name == "iframe" && kl == "src" && vl.contains("challenges.cloudflare.com") {
                return true;
            }
            if (kl == "class" || kl == "id")
                && (vl.contains("cf-turnstile") || vl.contains("turnstile-wrapper"))
            {
                return true;
            }
            if inside && name == "input" && kl == "type" && vl == "checkbox" {
                return true;
            }
        }
    }
    false
}

/// High-level helper: pierce DOM, locate first Turnstile node with valid quad,
/// and perform a jittered human click inside its checkbox region.
pub async fn click_turnstile_widget(
    transport: &CdpTransport,
    session_id: &str,
    seed: Option<u64>,
) -> Result<(f64, f64), String> {
    enable_oopif_auto_attach(transport, session_id).await?;
    let root = get_pierced_document(transport, session_id).await?;
    let candidates = find_turnstile_node_ids(&root);
    if candidates.is_empty() {
        return Err("No Turnstile widget nodes found in pierced DOM".to_owned());
    }
    for node_id in candidates {
        if let Ok(quads) = get_content_quads(transport, session_id, node_id).await {
            if let Some(bbox) = quads.first().and_then(|q| quad_bounding_box(q)) {
                let s = seed.unwrap_or_else(default_time_seed);
                let (x, y) = jittered_point_in_box(bbox, s);
                dispatch_human_click(transport, session_id, x, y, Some(s)).await?;
                return Ok((x, y));
            }
        }
    }
    Err("Turnstile nodes found, but none had a visible content quad".to_owned())
}

fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = x;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

pub(crate) fn default_time_seed() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos() as u64
}
