//! What the user chose to see: filters, grouping, and the counts beside them.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

use crate::explore_node::*;
use crate::explore_rows::Shown;
use crate::explore_search::Search;
use crate::file_kind::kind_named;

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum GroupBy {
    #[default]
    Site,
    Page,
    Kind,
    Host,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum SizeBucket {
    #[default]
    Any,
    Small,
    Medium,
    Large,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum SortKey {
    Name,
    Kind,
    Size,
    Host,
    Match,
}

#[derive(Clone, Debug)]
pub struct View {
    /// File category to show; empty means all.
    pub kind: String,
    /// Hosts to show; empty means every host.
    pub hosts: Vec<String>,
    pub query: String,
    pub size: SizeBucket,
    pub group_by: GroupBy,
    pub show_low: bool,
    pub sort: Option<(SortKey, bool)>,
    pub open: HashMap<String, bool>,
    pub removed: HashSet<String>,
}

impl Default for View {
    fn default() -> Self {
        Self {
            kind: String::new(), hosts: vec![], query: String::new(), size: SizeBucket::Any, group_by: GroupBy::Site,
            show_low: true, sort: None, open: HashMap::new(), removed: HashSet::new(),
        }
    }
}

impl View {
    pub fn faceted(&self) -> bool {
        !self.kind.is_empty() || !self.hosts.is_empty() || self.size != SizeBucket::Any
    }

    pub fn filtering(&self) -> bool {
        self.faceted() || !Search::new(&self.query).is_empty()
    }

    pub fn files_only(&self) -> bool {
        matches!(self.group_by, GroupBy::Kind | GroupBy::Host)
    }

    pub fn clear_filters(&mut self) {
        self.kind.clear();
        self.hosts.clear();
        self.size = SizeBucket::Any;
    }
}

/// `low`: the row, or a heading above it, is marked low confidence.
pub fn has_host_facet(n: &Node, low: bool) -> bool {
    n.is_downloadable() || (!low && n.is_follow_target())
}

pub fn facets_match(n: &Node, view: &View, low: bool) -> bool {
    const MB: u64 = 1024 * 1024;
    // Types and sizes describe files only.
    if !has_host_facet(n, low) || (!n.is_downloadable() && (!view.kind.is_empty() || view.size != SizeBucket::Any)) {
        return false;
    }
    let size = |test: fn(u64) -> bool| n.size.is_some_and(test);
    (view.kind.is_empty() || n.kind == view.kind)
        && (view.hosts.is_empty() || view.hosts.contains(&n.host))
        && match view.size {
            SizeBucket::Any => true,
            SizeBucket::Small => size(|b| b < MB),
            SizeBucket::Medium => size(|b| (MB..=100 * MB).contains(&b)),
            SizeBucket::Large => size(|b| b > 100 * MB),
        }
}

/// Grouping by type or host puts the same file rows under other headings.
pub fn regroup(tree: &[Arc<Node>], view: &View) -> Vec<Arc<Node>> {
    let by_kind = view.group_by == GroupBy::Kind;
    match view.group_by {
        GroupBy::Page => return tree.to_vec(),
        GroupBy::Site => return by_site(tree),
        _ => {}
    }
    let mut groups: Vec<(String, Vec<Arc<Node>>)> = Vec::new();
    let mut at: HashMap<String, usize> = HashMap::new();
    walk(tree, &mut |n, _| {
        if !n.is_downloadable() {
            return;
        }
        let key = if by_kind { &n.kind } else { &n.host };
        let key = if key.is_empty() { "other".to_string() } else { key.clone() };
        let index = *at.entry(key.clone()).or_insert_with(|| {
            groups.push((key, vec![]));
            groups.len() - 1
        });
        groups[index].1.push(n.clone());
    });
    let row = |(key, children): (String, Vec<Arc<Node>>)| {
        let label = if by_kind { kind_named(&key).name().to_string() } else { key.clone() };
        let id = format!("by-{}:{key}", if by_kind { "kind" } else { "host" });
        Arc::new(Node { children, open_by_default: true, ..Node::new(id, NodeType::Group, label, Origin::None) })
    };
    groups.into_iter().map(row).collect()
}

/// A site with several pages gets a heading; one with a single page shows that page.
fn by_site(tree: &[Arc<Node>]) -> Vec<Arc<Node>> {
    let mut sites: Vec<(String, Vec<Arc<Node>>)> = Vec::new();
    for root in tree {
        let key = if root.url.is_empty() { root.id.clone() } else { site_of(&root.url) };
        match sites.iter_mut().find(|(site, _)| *site == key) {
            Some((_, pages)) => pages.push(root.clone()),
            None => sites.push((key, vec![root.clone()])),
        }
    }
    let row = |(key, mut pages): (String, Vec<Arc<Node>>)| {
        if pages.len() == 1 {
            return pages.remove(0);
        }
        Arc::new(Node {
            host: key.clone(),
            url: format!("https://{key}"),
            hot: pages.iter().any(|p| p.hot),
            added_at: pages.iter().filter_map(|p| p.added_at).max_by(f64::total_cmp),
            batch_ids: pages.iter().flat_map(|p| p.batch_ids.clone()).collect(),
            children: pages,
            ..Node::new(format!("site:{key}"), NodeType::Site, key, Origin::None)
        })
    };
    sites.into_iter().map(row).collect()
}

/// What the filter column offers: files for each type, and the rows each host would leave.
#[derive(Clone, Debug, Default)]
pub struct Counts {
    pub files: usize,
    pub kinds: BTreeMap<String, usize>,
    pub hosts: BTreeMap<String, usize>,
}

pub fn facet_counts(tree: &[Arc<Node>], view: &View) -> Counts {
    let mut counts = Counts::default();
    Shown { view, filtering: false, ids: None }.walk(tree, false, &mut |n, low| {
        // Noise (bot challenges, analytics) is not something to filter by.
        let noise = matches!(&n.origin, Origin::Capture { candidate, .. } if !candidate.noise.is_empty());
        let file = n.is_downloadable();
        if noise || !has_host_facet(n, low) || (view.files_only() && !file) {
            return;
        }
        if !n.host.is_empty() {
            *counts.hosts.entry(n.host.clone()).or_default() += 1;
        }
        if file {
            counts.files += 1;
            *counts.kinds.entry(if n.kind.is_empty() { "other".into() } else { n.kind.clone() }).or_default() += 1;
        }
    });
    counts
}

/// A type or host filter without a row left has no button to turn it off, so it must not filter.
pub fn keep_live_facets(view: &mut View, counts: &Counts) {
    if !counts.kinds.contains_key(&view.kind) {
        view.kind.clear();
    }
    view.hosts.retain(|h| counts.hosts.contains_key(h));
}

/// Ids to hide for some rows. A heading without an engine item of its own hides what it holds
/// now, so something added under it later still shows.
pub fn cleared_ids(nodes: &[Arc<Node>]) -> Vec<String> {
    let ids = |n: &Arc<Node>| match n.origin {
        Origin::None if !n.children.is_empty() => cleared_ids(&n.children),
        _ => vec![n.id.clone()],
    };
    nodes.iter().flat_map(ids).collect()
}

/// The tree without cleared rows, and without headings left empty.
pub fn without_cleared(nodes: Vec<Arc<Node>>, removed: &HashSet<String>) -> Vec<Arc<Node>> {
    if removed.is_empty() {
        return nodes;
    }
    let keep = |mut n: Arc<Node>| {
        if removed.contains(&n.id) {
            return None;
        }
        if !n.children.is_empty() {
            let node = Arc::make_mut(&mut n);
            node.children = without_cleared(std::mem::take(&mut node.children), removed);
            if node.children.is_empty() && matches!(node.origin, Origin::None) {
                return None;
            }
        }
        Some(n)
    };
    nodes.into_iter().filter_map(keep).collect()
}
