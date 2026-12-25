//! Which link on a page most likely leads to the program for this computer, when nothing was described.
//!
//! Uses the same link clues as the described search, with only the kind of computer as the request.
//! `lead` is how far the first link is ahead of the second; callers act only on a clear lead.

use std::sync::LazyLock;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::clues::{link_rows, Link, MATCH_COLUMNS};
use super::{text, trees::Forest, LinkIn, MAX_LINKS};

const MODEL_JSON: &str = include_str!("explore_likely_model.json");
/// Columns that mark a way to downloads: a link to the site's download page, or a download word in the link text.
const DOWNLOAD_WORD: [usize; 2] = [16, MATCH_COLUMNS + 5];

#[derive(Debug, Deserialize)]
struct Model {
    version: u32,
    /// Smallest lead that counts as clear. Chosen on held-out training sites.
    lead: f64,
    links: Forest,
}

static MODEL: LazyLock<Result<Model, String>> = LazyLock::new(|| {
    let model: Model = serde_json::from_str(MODEL_JSON).map_err(|e| format!("explore_likely model: {e}"))?;
    if model.version != 1 {
        return Err(format!("unsupported explore_likely model version {}", model.version));
    }
    model.links.check()?;
    Ok(model)
});

#[derive(Debug, Deserialize)]
struct Request {
    /// The page the links came from.
    here: String,
    links: Vec<LinkIn>,
    /// "windows", "macos" or "linux"; this computer when left out.
    #[serde(default)]
    system: Option<String>,
    #[serde(default)]
    chip: Option<String>,
}

#[derive(Debug, Serialize)]
struct Response {
    /// Position of the likeliest link in the request, or null when there are none.
    first: Option<usize>,
    lead: f64,
    clear: bool,
    is_file: bool,
    /// The link's text speaks of a download, or it opens the site's download page.
    download_word: bool,
}

/// The wording the model was trained with.
fn computer(system: &str, chip: &str) -> &'static str {
    match (system, chip) {
        ("windows", "aarch64") => "for arm64 Windows",
        ("windows", _) => "for 64-bit Windows",
        // Universal and Apple silicon builds both suit an Apple silicon Mac; Intel Macs need the other one.
        ("macos", "aarch64") => "for arm64 macOS",
        ("macos", _) => "for 64-bit macOS",
        _ => "for 64-bit Linux",
    }
}

pub fn handle_request(params: &Value) -> Result<Value, String> {
    let mut req = Request::deserialize(params).map_err(|e| format!("invalid explore_likely params: {e}"))?;
    let model = MODEL.as_ref().map_err(Clone::clone)?;
    req.links.truncate(MAX_LINKS);
    let goal = computer(
        req.system.as_deref().unwrap_or(std::env::consts::OS),
        req.chip.as_deref().unwrap_or(std::env::consts::ARCH),
    );
    let links: Vec<Link> = req.links.iter().map(|l| Link { url: &l.url, text: &l.text }).collect();
    let rows = link_rows(goal, &links, &req.here, &text::page_key(&req.here));
    let (mut first, mut top, mut second) = (None, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for (i, row) in rows.iter().enumerate() {
        let score = model.links.score(row);
        if score > top {
            (first, second, top) = (Some(i), top, score);
        } else if score > second {
            second = score;
        }
    }
    let lead = if second.is_finite() { top - second } else { 0.0 };
    let row = first.map(|i| &rows[i]);
    serde_json::to_value(Response {
        first,
        lead,
        clear: lead >= model.lead,
        is_file: first.is_some_and(|i| text::is_file_path(text::split_address(&req.links[i].url).path)),
        download_word: row.is_some_and(|r| DOWNLOAD_WORD.iter().any(|c| r[*c] > 0.0)),
    }).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn ask(system: &str, links: &[(&str, &str)]) -> Value {
        let links: Vec<Value> = links.iter().map(|(url, text)| json!({"url": url, "text": text})).collect();
        handle_request(&json!({"here": "https://tool.example/", "links": links, "system": system, "chip": "x86_64"})).unwrap()
    }

    const BUILDS: [(&str, &str); 4] = [
        ("https://tool.example/about", "About"),
        ("https://tool.example/files/tool-2.1-setup-x64.exe", "Download for Windows"),
        ("https://tool.example/files/tool-2.1-x86_64.AppImage", "Download for Linux"),
        ("https://tool.example/blog", "Blog"),
    ];

    #[test]
    fn follows_the_kind_of_computer() {
        assert_eq!(ask("windows", &BUILDS)["first"], 1);
        assert_eq!(ask("linux", &BUILDS)["first"], 2);
    }

    #[test]
    fn identical_links_never_have_a_clear_lead() {
        let answer = ask("windows", &[]);
        assert!(answer["first"].is_null());
        assert_eq!(answer["clear"], false);
        assert_eq!(ask("windows", &BUILDS[..1])["clear"], false, "one link has nothing to lead");
    }
}
