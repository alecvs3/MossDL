//! Links that did not come from a look-up (browser captures, pasted links), and the whole tree.
//! Same rules as src/figma/pages/explore/exploreModel.ts.

use std::collections::HashMap;
use std::sync::Arc;

use crate::explore_crawl::crawl_node;
use crate::explore_elements::Facts;
use crate::explore_node::*;
use crate::explore_release::name_by_release;
use crate::i18n::{fill, t};

/// High enough that a row is worth showing without being asked.
const HOT_SCORE: i64 = 85;

/// Groups by key and keeps the order in which keys first came.
fn grouped<'a, T>(list: &'a [T], key: impl Fn(&'a T) -> &'a str) -> Vec<(&'a str, Vec<&'a T>)> {
    let mut at: HashMap<&str, usize> = HashMap::new();
    let mut groups: Vec<(&str, Vec<&T>)> = Vec::new();
    for one in list {
        let key = key(one);
        let index = *at.entry(key).or_insert_with(|| {
            groups.push((key, vec![]));
            groups.len() - 1
        });
        groups[index].1.push(one);
    }
    groups
}

/// One row per captured page. Requests are merged by address; those the engine marked as noise
/// sit in a closed group.
fn capture_nodes(batches: &[Batch]) -> Vec<(f64, Node)> {
    grouped(batches, |b| if b.page_url.is_empty() { &b.page_origin } else { &b.page_url })
        .into_iter()
        .map(|(page, group)| {
            let mut by_url: HashMap<String, usize> = HashMap::new();
            let (mut files, mut noise) = (Vec::<Node>::new(), Vec::new());
            for batch in &group {
                for (index, c) in batch.candidates.iter().enumerate() {
                    let node = candidate_node(batch, c, index);
                    if node.low {
                        noise.push(Arc::new(node));
                        continue;
                    }
                    match by_url.get(&c.url) {
                        Some(&at) if node.score() > files[at].score() => files[at] = node,
                        Some(_) => {}
                        None => {
                            by_url.insert(c.url.clone(), files.len());
                            files.push(node);
                        }
                    }
                }
            }
            files.sort_by_key(|n| std::cmp::Reverse(n.score()));
            if let Some(first) = files.first_mut() {
                first.best = true;
            }
            let other = if noise.is_empty() { String::new() } else { format!(" · {}", fill("native.otherCount", &[("count", &noise.len().to_string())])) };
            let meta = fill("native.fromYourBrowser", &[("files", &format!("{}{other}", plural(files.len(), "file")))]);
            let mut children: Vec<Arc<Node>> = files.into_iter().map(Arc::new).collect();
            if !noise.is_empty() {
                let heading = Node::new(format!("capture:{page}/noise"), NodeType::Group, t("native.otherRequests"), Origin::None);
                children.push(Arc::new(Node { children: noise, low: true, ..heading }));
            }
            let host = host_of(page);
            let label = if host.is_empty() { t("native.browserCapture").into() } else { host.clone() };
            let imported = group.iter().all(|b| b.state == "imported");
            let at = group.iter().map(|b| b.created_at).fold(0.0, f64::max) * 1000.0;
            let node = Node {
                sub: short_url(page),
                url: page.into(),
                host,
                via: "Captured",
                meta,
                children,
                batch_ids: group.iter().map(|b| b.batch_id.clone()).collect(),
                tag: imported.then(|| (Tone::Ok, t("native.tagImported").into())),
                ..Node::new(format!("capture:{page}"), NodeType::Source, label, Origin::None)
            };
            (at, node)
        })
        .collect()
}

fn candidate_node(batch: &Batch, c: &Arc<Candidate>, index: usize) -> Node {
    let leaf = leaf_name(&c.url);
    let name = [&c.filename, &leaf].into_iter().find(|n| !n.is_empty()).cloned().unwrap_or_else(|| short_url(&c.url));
    let key = if c.candidate_id.is_empty() { index.to_string() } else { c.candidate_id.clone() };
    let ext = Some(extension_of(&name)).filter(|e| !e.is_empty()).or_else(|| c.mime.split('/').nth(1).map(str::to_string));
    let origin = Origin::Capture { batch: batch.batch_id.clone(), candidate: c.clone(), index };
    Node {
        url: c.url.clone(),
        host: host_of(&c.url),
        kind: display_kind(&c.file_kind),
        ext: ext.unwrap_or_default(),
        size: c.size,
        score: c.confidence.map(|s| (s * 100.0).round() as i64),
        tag: (!c.noise.is_empty()).then(|| (Tone::Muted, c.noise.clone())),
        low: !c.noise.is_empty(),
        added_at: Some(batch.created_at * 1000.0),
        ..Node::new(format!("c:{}:{key}", batch.batch_id), NodeType::File, name, origin)
    }
}

fn entry_node(e: &Entry, facts: &Facts) -> Node {
    let url = if e.normalized_url.is_empty() { &e.url } else { &e.normalized_url };
    let leaf = leaf_name(url);
    let name = if e.title.is_empty() { &leaf } else { &e.title };
    let kind = display_kind(&e.file_kind);
    let id = format!("e:{}", e.id);
    let ended = facts.ended.get(&id).cloned();
    let is_file = kind != "other";
    let http = is_http(url);
    let tag = match () {
        _ if ended.is_some() => Some((Tone::Muted, t("native.tagFinal").into())),
        _ if e.state == "failed" => Some((Tone::Danger, if e.error.is_empty() { "failed".into() } else { e.error.clone() })),
        _ => None,
    };
    let label = if name.is_empty() { short_url(url) } else { name.clone() };
    Node {
        url: url.clone(),
        host: host_of(url),
        kind: if is_file { kind } else { String::new() },
        ext: extension_of(name),
        added_at: Some(e.created_at * 1000.0),
        followable: !is_file && ended.is_none() && http,
        terminal_reason: ended.or_else(|| (!is_file && !http).then(|| t("native.notHttp").into())),
        tag,
        busy: facts.following.contains(&id).then(|| facts.progress.get(&id).cloned().unwrap_or_else(|| t("native.following").into())),
        ..Node::new(id, if is_file { NodeType::File } else { NodeType::Link }, label, Origin::Entry { id: e.id.clone() })
    }
}

fn entry_nodes(facts: &Facts) -> Vec<Node> {
    let source = |e: &'_ Entry| -> String {
        [&e.source_context, &e.source].into_iter().find(|s| !s.is_empty()).cloned().unwrap_or_else(|| t("native.pastedLinks").into())
    };
    let mut groups: Vec<(String, Vec<Arc<Node>>)> = Vec::new();
    for entry in &facts.entries {
        let (key, node) = (source(entry), Arc::new(entry_node(entry, facts)));
        match groups.iter_mut().find(|(k, _)| *k == key) {
            Some((_, list)) => list.push(node),
            None => groups.push((key, vec![node])),
        }
    }
    let row = |(source, children): (String, Vec<Arc<Node>>)| {
        let label = if source == "clipboard" { t("native.fromClipboard") } else { &source };
        let row = Node::new(format!("entries:{source}"), NodeType::Source, label, Origin::None);
        Node { via: "Pasted", meta: plural(children.len(), "link"), children, ..row }
    };
    groups.into_iter().map(row).collect()
}

/// Rows without their own time take the time their page was found.
fn inherit_added_at(n: &mut Node, at: Option<f64>) {
    n.added_at = n.added_at.or(at);
    let at = n.added_at;
    n.children.iter_mut().for_each(|c| inherit_added_at(Arc::make_mut(c), at));
}

/// Siblings with the same name get their distinguishing path as a hint.
fn disambiguate(n: &mut Node) {
    let mut seen: HashMap<String, usize> = HashMap::new();
    for c in n.children.iter().filter(|c| !c.url.is_empty()) {
        *seen.entry(c.label.clone()).or_default() += 1;
    }
    for c in &mut n.children {
        if c.url.is_empty() || !c.sub.is_empty() || seen.get(&c.label).copied().unwrap_or(0) < 2 {
            continue;
        }
        let hint = url::Url::parse(&c.url).map_or_else(|_| c.url.clone(), |u| {
            let mut dirs: Vec<&str> = u.path().split('/').filter(|d| !d.is_empty()).collect();
            dirs.pop();
            let query: String = u.query().map(|q| format!(" ?{q}").chars().take(25).collect()).unwrap_or_default();
            format!("{}/{}{query}", host_of(&c.url), dirs[dirs.len().saturating_sub(2)..].join("/"))
        });
        Arc::make_mut(c).sub = hint;
    }
}

/// Marks every row that is, or holds, a high-scoring real download.
fn mark_hot(n: &mut Node) -> bool {
    let own = !n.low && !matches!(n.kind_of_row, NodeType::Group | NodeType::Source) && n.score() >= HOT_SCORE;
    let mut inside = false;
    for c in &mut n.children {
        inside |= mark_hot(Arc::make_mut(c)) && !c.low;
    }
    n.hot = own || inside;
    n.hot
}

/// Newest first: captures and explored pages interleave by time, pasted links come last.
pub fn build_tree(facts: &Facts) -> Vec<Arc<Node>> {
    let mut roots = capture_nodes(&facts.batches);
    let mut followed: HashMap<String, Vec<Arc<Node>>> = HashMap::new();
    for crawl in &facts.crawls {
        let node = crawl_node(crawl, facts);
        match &crawl.parent {
            Some(parent) => followed.entry(parent.clone()).or_default().push(Arc::new(node)),
            None => roots.push((crawl.started_at, node)),
        }
    }
    roots.sort_by(|a, b| b.0.total_cmp(&a.0));
    let dated = roots.into_iter().map(|(at, node)| Node { added_at: node.added_at.or(Some(at)), ..node });
    let mut tree: Vec<Arc<Node>> = dated.chain(entry_nodes(facts)).map(Arc::new).collect();
    // A look-up started from a row hangs under it, so a path of several steps reads top to bottom.
    if !followed.is_empty() {
        walk_mut(&mut tree, &mut |n| {
            if let Some(kids) = followed.remove(&n.id) {
                n.children.extend(kids);
                n.open_by_default = true;
                n.low = false;
            }
        });
    }
    name_by_release(&mut tree, &facts.crawls);
    for root in &mut tree {
        let root = Arc::make_mut(root);
        mark_hot(root);
        inherit_added_at(root, None);
    }
    walk_mut(&mut tree, &mut disambiguate);
    tree
}
