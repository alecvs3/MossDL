//! What Explore shows: the engine's answers as typed records, and one row of the tree.

use std::sync::Arc;

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::Value;

pub use crate::explore_url::*;

/// The engine sends `null` for fields it does not know.
fn or_default<'de, D: Deserializer<'de>, T: Deserialize<'de> + Default>(d: D) -> Result<T, D::Error> {
    Ok(Option::<T>::deserialize(d)?.unwrap_or_default())
}

macro_rules! record {
    ($(#[$doc:meta])* $name:ident { $($(#[$fdoc:meta])* $field:ident: $ty:ty,)* }) => {
        $(#[$doc])*
        #[derive(Clone, Debug, Default, Serialize, Deserialize)]
        pub struct $name {
            $($(#[$fdoc])* #[serde(default, deserialize_with = "or_default")] pub $field: $ty,)*
        }
    };
}

record! {
    /// One link or button of a page (`MatrixElement` in src/api.ts).
    Element {
        id: String,
        tag: String,
        text: String,
        target_url: String,
        source_url: String,
        host: String,
        score: f64,
        category: String,
        is_shortlink: bool,
        method: String,
        form_data: Value,
        filename_hint: String,
        size_hint: String,
        is_multipart: bool,
        multipart_base: String,
        multipart_part: Option<u32>,
        multipart_total: Option<u32>,
        multipart_format: String,
        package_name: String,
        file_kind: String,
        payload_role: String,
        logical_group_id: String,
        mirror_host: String,
        is_best: bool,
        section_heading: String,
        element_id: String,
        element_classes: Vec<String>,
        is_chrome: bool,
        followable: Option<bool>,
        unfollowable_reason: Option<String>,
        item_id: String,
        group_path: Vec<String>,
        collection_subtype: String,
        track_number: Option<i64>,
        media_options: Value,
        /// Chance (0-1) that this is the requested file; only set after a request.
        chance: Option<f64>,
        chance_reasons: Vec<String>,
        found_on: String,
        supported_site: bool,
        mirrors: Vec<Mirror>,
    }
}

record! { Mirror { host: String, url: String, found_on: String, } }
record! { Gate { url: String, page_url: String, chance: f64, gate_type: String, } }
record! { Pick { pages: Vec<String>, stopped: String, buttons: Vec<String>, gates: Vec<Gate>, } }

record! {
    /// The answer of `crawl_page_matrix`.
    Page {
        url: String,
        verification_url: String,
        title: String,
        total_elements: usize,
        ads_stripped: usize,
        used_headless: bool,
        has_countdown_timer: bool,
        elements: Vec<Arc<Element>>,
        tier_used: String,
        gated: bool,
        gate_type: String,
        terminal: bool,
        terminal_reason: String,
        password_hints: Vec<String>,
        pick: Option<Pick>,
        pick_unavailable: String,
    }
}

record! { Hop { input_url: String, output_url: String, strategy: String, captcha_encountered: bool, error: String, } }

record! {
    /// The answer of `follow_download` and `shortlink_resolve`.
    Followed {
        final_url: String,
        hops: Vec<Hop>,
        direct_url: String,
        filename: String,
        captcha: bool,
        gated: bool,
        outcome: String,
        error: String,
        parts: Vec<Arc<Element>>,
    }
}

record! {
    /// What a plugin says a link holds.
    Details { name: String, size: Option<u64>, files: u32, kind: String, scores: std::collections::HashMap<String, f64>, dead: bool, status: Option<u32>, error: String, }
}

record! {
    Candidate {
        candidate_id: String,
        url: String,
        mime: String,
        filename: String,
        size: Option<u64>,
        confidence: Option<f64>,
        file_kind: String,
        noise: String,
        referrer: String,
        headers: Value,
    }
}
record! { Batch { batch_id: String, page_origin: String, page_url: String, session_ref: String, state: String, candidates: Vec<Arc<Candidate>>, created_at: f64, } }
record! {
    /// A link in the link grabber: pasted, from the clipboard or from Click'N'Load.
    Entry { id: String, url: String, normalized_url: String, source: String, source_context: String, state: String, title: String, error: String, created_at: f64, file_kind: String, }
}

/// A list of records from the engine; one it cannot read is logged and left out.
pub fn records<T: for<'de> Deserialize<'de>>(list: &Value) -> Vec<T> {
    let read = |one: &Value| match T::deserialize(one) {
        Ok(record) => Some(record),
        Err(error) => {
            eprintln!("[mossdl-ui] explore: unreadable item: {error}");
            None
        }
    };
    list.as_array().into_iter().flatten().filter_map(read).collect()
}

/// One look-up the user asked for.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Crawl {
    pub id: String,
    pub url: String,
    /// Row this was started from, when following a link.
    pub parent: Option<String>,
    /// Page this one was opened from.
    pub source_url: Option<String>,
    pub page: Option<Arc<Page>>,
    pub error: Option<String>,
    pub loading: bool,
    pub headless: bool,
    pub started_at: f64,
    pub request: Option<String>,
    /// Number of the running request, so an answer to an earlier one is dropped.
    pub turn: u64,
}

impl Crawl {
    /// The address the look-up ended on.
    pub fn page_url(&self) -> &str {
        self.page.as_ref().map(|p| p.url.as_str()).filter(|u| !u.is_empty()).unwrap_or(&self.url)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum NodeType {
    Site,
    Source,
    Group,
    Button,
    Step,
    Folder,
    #[default]
    Link,
    File,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Tone {
    Ok,
    Warn,
    Info,
    Danger,
    Muted,
}

#[derive(Clone, Debug, Default)]
pub enum Origin {
    Matrix { element: Arc<Element>, crawl: String },
    Capture { batch: String, candidate: Arc<Candidate>, index: usize },
    Entry { id: String },
    Crawl(String),
    #[default]
    None,
}

/// A row of the tree. Built from engine answers only.
#[derive(Clone, Debug, Default)]
pub struct Node {
    pub id: String,
    pub kind_of_row: NodeType,
    pub label: String,
    pub sub: String,
    /// What would be downloaded or opened for this row.
    pub url: String,
    pub host: String,
    /// File category, empty when the row is not a file.
    pub kind: String,
    pub ext: String,
    pub size: Option<u64>,
    pub size_text: String,
    pub score: Option<i64>,
    pub chance: Option<f64>,
    pub reasons: Vec<String>,
    pub best: bool,
    pub via: &'static str,
    pub meta: String,
    pub tag: Option<(Tone, String)>,
    pub followable: bool,
    pub terminal_reason: Option<String>,
    /// Ended without a usable link.
    pub stuck: bool,
    /// Engine work in flight for this row.
    pub busy: Option<String>,
    pub low: bool,
    /// Holds a high-scoring download, so it starts open.
    pub hot: bool,
    pub open_by_default: bool,
    pub batch_ids: Vec<String>,
    /// When the engine found it, in ms since the epoch.
    pub added_at: Option<f64>,
    /// The label is the link's text, not a file name.
    pub link_text: bool,
    pub release: String,
    /// The host's own name, when the label shows the release instead.
    pub host_name: String,
    pub children: Vec<Arc<Node>>,
    pub origin: Origin,
}

impl Node {
    pub fn new(id: impl Into<String>, row: NodeType, label: impl Into<String>, origin: Origin) -> Self {
        Self { id: id.into(), kind_of_row: row, label: label.into(), origin, ..Default::default() }
    }

    pub fn is(&self, row: NodeType) -> bool {
        self.kind_of_row == row
    }

    pub fn is_header(&self) -> bool {
        matches!(self.kind_of_row, NodeType::Site | NodeType::Source)
    }

    pub fn element(&self) -> Option<&Arc<Element>> {
        match &self.origin {
            Origin::Matrix { element, .. } => Some(element),
            _ => None,
        }
    }

    /// Can go to Downloads as a file.
    pub fn is_downloadable(&self) -> bool {
        self.is(NodeType::File) && !self.url.is_empty()
    }

    /// A link or button that leads on to a file.
    pub fn is_follow_target(&self) -> bool {
        self.followable && !self.is(NodeType::File) && (!self.url.is_empty() || self.is(NodeType::Button))
    }

    pub fn score(&self) -> i64 {
        self.score.unwrap_or(0)
    }
}

/// Visits every row with its parent.
pub fn walk<'a>(nodes: &'a [Arc<Node>], visit: &mut dyn FnMut(&'a Arc<Node>, Option<&'a Arc<Node>>)) {
    fn inner<'a>(nodes: &'a [Arc<Node>], parent: Option<&'a Arc<Node>>, visit: &mut dyn FnMut(&'a Arc<Node>, Option<&'a Arc<Node>>)) {
        for node in nodes {
            visit(node, parent);
            inner(&node.children, Some(node), visit);
        }
    }
    inner(nodes, None, visit)
}

/// Changes every row in place, also the ones attached during the walk.
pub fn walk_mut(nodes: &mut [Arc<Node>], visit: &mut dyn FnMut(&mut Node)) {
    for node in nodes {
        let node = Arc::make_mut(node);
        visit(node);
        walk_mut(&mut node.children, visit);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn null_fields_do_not_lose_a_page() {
        let page: Page = serde_json::from_value(serde_json::json!({
            "url": "https://a.test", "title": null, "gate_type": null,
            "elements": [{ "id": "1", "tag": "a", "filename_hint": null, "followable": null, "score": 80 }],
        }))
        .unwrap();
        assert_eq!(page.elements[0].score, 80.0);
        assert_eq!(page.elements[0].followable, None);
    }
}
