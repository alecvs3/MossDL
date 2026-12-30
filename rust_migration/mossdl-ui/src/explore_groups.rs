//! Folders inside an explored page: archives by package and mirror, albums, and rated files.

use std::cmp::Reverse;
use std::collections::{BTreeSet, HashMap};
use std::sync::Arc;

use crate::explore_node::*;
use crate::i18n::{fill, t};

pub type Row = Arc<Node>;

const MOST_SURFACED: usize = 40;

fn part_number(node: &Node) -> u32 {
    node.element().and_then(|e| e.multipart_part).filter(|p| *p > 0).unwrap_or(u32::MAX)
}

fn folder(id: String, label: &str, children: Vec<Row>) -> Node {
    Node { children, ..Node::new(id, NodeType::Folder, label, Origin::None) }
}

/// The parts of one archive on one host.
#[derive(Default)]
pub struct Mirror {
    host: String,
    parts: Vec<Row>,
    best: bool,
    score: i64,
    expected: usize,
    seen: BTreeSet<u32>,
}

impl Mirror {
    fn count(&self) -> String {
        if self.expected > self.seen.len() {
            fill("native.partsLinked", &[("linked", &self.seen.len().to_string()), ("total", &self.expected.to_string())])
        } else {
            plural(self.parts.len(), "part")
        }
    }
}

pub struct Package {
    pub key: String,
    pub label: String,
    pub kind: String,
    pub optional: bool,
    pub mirrors: Vec<Mirror>,
}

impl Package {
    pub fn add(&mut self, node: Row, el: &Element, optional: bool) {
        self.optional &= optional;
        let named = [&el.mirror_host, &el.host].into_iter().find(|h| !h.is_empty()).cloned().unwrap_or_else(|| host_of(&el.target_url));
        let host = if named.is_empty() { "mirror".into() } else { named.to_lowercase() };
        let at = self.mirrors.iter().position(|m| m.host == host).unwrap_or_else(|| {
            self.mirrors.push(Mirror { host, ..Default::default() });
            self.mirrors.len() - 1
        });
        let mirror = &mut self.mirrors[at];
        mirror.best |= el.is_best;
        mirror.score = mirror.score.max(node.score());
        mirror.parts.push(node);
        if el.multipart_format == "linked_parts" {
            mirror.expected = mirror.expected.max(el.multipart_total.unwrap_or(0) as usize);
            mirror.seen.insert(el.multipart_part.unwrap_or(0));
        }
    }

    /// One host: its parts sit in the package. Several: one subfolder for each, best first.
    pub fn into_node(mut self, crawl: &str) -> Node {
        self.mirrors.sort_by(|a, b| (b.best, b.score, b.parts.len()).cmp(&(a.best, a.score, a.parts.len())).then_with(|| a.host.cmp(&b.host)));
        let id = format!("{crawl}/pkg:{}", self.key);
        let single = self.mirrors.len() == 1;
        let sub = if single { self.mirrors[0].count() } else { format!("{} · {}", plural(self.mirrors.len(), "mirror"), self.mirrors[0].count()) };
        let score = self.mirrors.iter().map(|m| m.score).max();
        let core = !self.optional;
        let mut hosts: Vec<Node> = self
            .mirrors
            .into_iter()
            .map(|mut m| {
                m.parts.sort_by(|a, b| part_number(a).cmp(&part_number(b)).then_with(|| a.label.cmp(&b.label)));
                let best = m.best && core;
                Node {
                    kind: self.kind.clone(),
                    host: m.host.clone(),
                    sub: m.count(),
                    score: Some(m.score),
                    best,
                    tag: best.then(|| (Tone::Ok, t("native.recommendedMirror").into())),
                    ..folder(format!("{id}/{}", m.host), &m.host, m.parts)
                }
            })
            .collect();
        if single {
            let only = hosts.remove(0);
            return Node { id, label: self.label, tag: None, open_by_default: core, ..only };
        }
        let children = hosts.into_iter().map(Arc::new).collect();
        Node { kind: self.kind, sub, score, open_by_default: core, hot: core, ..folder(id, &self.label, children) }
    }
}

/// Folders for albums, galleries and buckets, in the engine's own nesting.
pub fn add_to_collection(level: &mut Vec<Row>, crawl: &str, path: &[String], done: &str, node: Row) {
    let Some((segment, rest)) = path.split_first() else { return level.push(node) };
    let here = if done.is_empty() { segment.clone() } else { format!("{done}/{segment}") };
    let id = format!("{crawl}/grp:{here}");
    let at = level.iter().position(|n| n.id == id).unwrap_or_else(|| {
        level.push(Arc::new(Node { open_by_default: true, hot: true, score: Some(95), ..folder(id, segment, vec![]) }));
        level.len() - 1
    });
    add_to_collection(&mut Arc::make_mut(&mut level[at]).children, crawl, rest, &here, node);
}

/// Subfolders first, then album order. Returns how many items lie inside.
pub fn finish_collection(node: &mut Node) -> usize {
    let track = |n: &Row| n.element().and_then(|e| e.track_number).unwrap_or(i64::MAX);
    node.children.sort_by(|a, b| (!a.is(NodeType::Folder), track(a)).cmp(&(!b.is(NodeType::Folder), track(b))).then_with(|| a.label.cmp(&b.label)));
    let inside = |c: &mut Row| if c.is(NodeType::Folder) { finish_collection(Arc::make_mut(c)) } else { 1 };
    let count = node.children.iter_mut().map(inside).sum();
    node.sub = plural(count, "item");
    count
}

/// Optional single files offered on several hosts sit in one subfolder per host.
pub fn by_mirror_host(crawl: &str, items: Vec<Row>) -> Vec<Row> {
    let mut hosts: Vec<(String, Vec<Row>)> = Vec::new();
    for n in &items {
        let named = n.element().map(|e| e.mirror_host.clone()).filter(|h| !h.is_empty()).unwrap_or_else(|| n.host.clone());
        let host = if named.is_empty() { "other".into() } else { named.to_lowercase() };
        match hosts.iter_mut().find(|(h, _)| *h == host) {
            Some((_, files)) => files.push(n.clone()),
            None => hosts.push((host, vec![n.clone()])),
        }
    }
    if hosts.len() < 2 {
        return items;
    }
    hosts.sort_by(|a, b| b.1.len().cmp(&a.1.len()).then_with(|| a.0.cmp(&b.0)));
    let row = |(host, files): (String, Vec<Row>)| {
        let (sub, score) = (plural(files.len(), "file"), files.iter().map(|f| f.score()).max());
        Arc::new(Node { host: host.clone(), sub, score, ..folder(format!("{crawl}/opt:{host}"), &host, files) })
    };
    hosts.into_iter().map(row).collect()
}

/// Parts of one archive are one choice, so they sit in one folder with one chance.
pub fn rated_packages(crawl: &str, files: Vec<Row>) -> Vec<Row> {
    let mut out: Vec<Row> = Vec::new();
    for n in files {
        let Some(el) = n.element().filter(|e| e.is_multipart && !e.multipart_base.is_empty()).cloned() else {
            out.push(n);
            continue;
        };
        let id = format!("{crawl}/rated:{}", el.multipart_base);
        let at = out.iter().position(|f| f.id == id).unwrap_or_else(|| {
            let label = if el.package_name.is_empty() { &el.multipart_base } else { &el.package_name };
            let like = (*n).clone();
            out.push(Arc::new(Node { kind: like.kind, host: like.host, score: like.score, chance: like.chance, reasons: like.reasons, tag: like.tag, ..folder(id, label, vec![]) }));
            out.len() - 1
        });
        let package = Arc::make_mut(&mut out[at]);
        package.children.push(n);
        package.sub = plural(package.children.len(), "part");
    }
    out
}

/// The likeliest files, shown open under a heading that says how sure it is, and the rest.
pub fn rated_groups(files: Vec<Row>) -> (&'static str, Vec<Row>, Vec<Row>) {
    let chance = |n: &Row| n.chance.unwrap_or(0.0);
    let top = files.first().map_or(0.0, chance);
    let label = t(if top >= 0.85 { "native.strongMatch" } else if top >= 0.6 { "native.likelyMatch" } else { "native.notSure" });
    let (mut shown, mut rest) = (Vec::new(), Vec::new());
    for (i, mut n) in files.into_iter().enumerate() {
        if i == 0 {
            Arc::make_mut(&mut n).best = top >= 0.85;
            shown.push(n);
        } else if i < 3 && chance(&n) >= 0.05 {
            shown.push(n);
        } else {
            Arc::make_mut(&mut n).low = true;
            rest.push(n);
        }
    }
    (label, shown, rest)
}

/// Links worth showing on a page without any clear download: all of them when there is nothing
/// else, or a host that several of them lead to.
pub fn surface(other: &[Row], nothing_else: bool, site: &str) -> Vec<Row> {
    let picture = |n: &Node| n.kind == "pictures" || n.element().is_some_and(|e| e.file_kind == "pictures" || e.payload_role == "page_media");
    let mut fit: Vec<&Row> = other.iter().filter(|n| n.element().is_some_and(|e| !e.is_chrome) && (n.followable || n.is(NodeType::File))).collect();
    if nothing_else {
        fit.sort_by_key(|n| (picture(n), Reverse(n.score())));
    } else {
        let mut counts: HashMap<&str, usize> = HashMap::new();
        for n in fit.iter().filter(|n| !n.host.is_empty() && site_of(&n.url) != site && !picture(n)) {
            *counts.entry(n.host.as_str()).or_default() += 1;
        }
        let of = |n: &Row| counts.get(n.host.as_str()).copied().unwrap_or(0);
        fit.retain(|n| of(n) >= 3 && !picture(n));
        fit.sort_by_key(|n| (Reverse(of(n)), Reverse(n.score())));
    }
    fit.into_iter().take(MOST_SURFACED).cloned().collect()
}
