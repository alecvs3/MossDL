//! Tests of the tree and the list: from the engine's answer to the rows on screen.

use std::collections::HashSet;
use std::sync::Arc;

use serde_json::{json, Value};

use crate::explore_checks::*;
use crate::explore_elements::Facts;
use crate::explore_filter::*;
use crate::explore_node::*;
use crate::explore_rows::*;
use crate::explore_search::Probe;
use crate::explore_sources::build_tree;

pub fn file(id: &str, name: &str, host: &str, score: u32) -> Value {
    json!({ "id": id, "tag": "a", "text": name, "target_url": format!("https://{host}/{name}"), "host": host,
        "score": score, "category": "high_utility", "file_kind": "archives", "filename_hint": name })
}

pub fn crawled(elements: Value) -> Facts {
    let page = json!({ "url": "https://site.test/page", "title": "A page", "total_elements": 9, "elements": elements });
    let page = Some(Arc::new(serde_json::from_value(page).unwrap()));
    Facts { crawls: vec![Crawl { id: "x1".into(), url: "https://site.test/page".into(), page, ..Default::default() }], ..Default::default() }
}

fn lines(tree: &[Arc<Node>], view: &View) -> Vec<String> {
    let shown = apply(tree, view, &Probe::default());
    shown.rows(tree).iter().map(|r| format!("{}{}", "  ".repeat(r.depth), r.node.label)).collect()
}

#[test]
fn a_page_becomes_groups_with_the_best_file_starred() {
    let facts = crawled(json!([
        file("1", "b.zip", "h.test", 80), file("2", "a.zip", "h.test", 95),
        { "id": "3", "tag": "button", "text": "Get it", "score": 40, "category": "candidate" },
        { "id": "4", "tag": "a", "text": "Impressum", "target_url": "https://site.test/i", "is_chrome": true },
    ]));
    let tree = build_tree(&facts);
    assert_eq!(lines(&tree, &View::default()), ["A page", "  Detected downloads", "    b.zip", "    a.zip", "  Possible buttons", "  Other links"]);
    let mut best = vec![];
    walk(&tree, &mut |n, _| best.extend(n.best.then(|| n.label.clone())));
    assert_eq!(best, ["a.zip"]);
    assert_eq!(tree[0].meta, "9 links");
}

#[test]
fn archive_parts_sit_in_one_folder_per_mirror() {
    let part = |id: &str, host: &str, n: u32| json!({
        "id": id, "tag": "a", "target_url": format!("https://{host}/g.part{n}.rar"), "host": host, "mirror_host": host, "score": if host == "two.test" { 90 } else { 80 },
        "file_kind": "archives", "filename_hint": format!("g.part{n}.rar"), "is_multipart": true, "package_name": "Game",
        "multipart_part": n, "is_best": host == "two.test",
    });
    let tree = build_tree(&crawled(json!([part("1", "one.test", 2), part("2", "one.test", 1), part("3", "two.test", 1), part("4", "two.test", 2)])));
    assert_eq!(lines(&tree, &View::default())[2..], ["    Game", "      two.test", "        g.part1.rar", "        g.part2.rar", "      one.test"]);
}

#[test]
fn names_from_the_host_appear_under_the_link() {
    let mut facts = crawled(json!([{ "id": "1", "tag": "a", "text": "Mirror 1", "target_url": "https://h.test/d/1", "host": "h.test", "score": 80, "category": "high_utility" }]));
    assert!(build_tree(&facts)[0].children[0].children[0].children.is_empty());
    let details = json!({ "name": "Real.zip", "size": 1234, "files": 1, "kind": "archives" });
    facts.details.insert("https://h.test/d/1".into(), serde_json::from_value(details).unwrap());
    let tree = build_tree(&facts);
    let named = &tree[0].children[0].children[0].children[0];
    assert_eq!((named.label.as_str(), named.size, named.is_downloadable()), ("Real.zip", Some(1234), true));
}

#[test]
fn a_followed_page_hangs_under_its_link() {
    let mut facts = crawled(json!([{ "id": "1", "tag": "a", "text": "Go on", "target_url": "https://h.test/next", "score": 80, "category": "high_utility" }]));
    facts.crawls.push(Crawl { id: "x2".into(), url: "https://h.test/next".into(), parent: Some("m:x1:1".into()), loading: true, ..Default::default() });
    assert_eq!(lines(&build_tree(&facts), &View::default())[2..], ["    Go on", "      h.test"]);
}

#[test]
fn filters_sorting_and_grouping_reshape_the_list() {
    let mut other = file("2", "a.mkv", "b.test", 80);
    other["file_kind"] = json!("video");
    let tree = build_tree(&crawled(json!([file("1", "b.zip", "a.test", 90), other])));
    let with = |change: &dyn Fn(&mut View)| {
        let mut view = View::default();
        change(&mut view);
        lines(&tree, &view)
    };
    assert_eq!(with(&|v| v.kind = "video".into()), ["A page", "  Detected downloads", "    a.mkv"]);
    assert_eq!(with(&|v| v.hosts = vec!["a.test".into()]), ["A page", "  Detected downloads", "    b.zip"]);
    assert_eq!(with(&|v| v.sort = Some((SortKey::Name, true)))[2..], ["    a.mkv", "    b.zip"]);
    assert_eq!(with(&|v| v.query = "zip".into()), ["A page", "  Detected downloads", "    b.zip"]);
    assert_eq!(with(&|v| v.group_by = GroupBy::Kind), ["Archives", "  b.zip", "Video", "  a.mkv"]);
    assert_eq!(with(&|v| v.group_by = GroupBy::Host), ["a.test", "  b.zip", "b.test", "  a.mkv"]);
    assert!(with(&|v| v.size = SizeBucket::Large).is_empty(), "a file without a known size is in no size group");
    let counts = facet_counts(&tree, &View::default());
    assert_eq!((counts.files, counts.kinds["video"], counts.hosts["a.test"]), (2, 1, 1));
}

#[test]
fn ticking_a_page_ticks_its_files_and_back() {
    let tree = build_tree(&crawled(json!([file("1", "a.zip", "h.test", 90), file("2", "b.zip", "h.test", 90)])));
    let view = View::default();
    let shown = apply(&tree, &view, &Probe::default());
    let set = |ids: &[String]| ids.iter().cloned().collect::<HashSet<_>>();
    let mut ids = vec![];
    set_checked(&mut ids, &tree, true, &shown);
    assert_eq!(covered(&tree, &set(&ids), &shown, true).len(), 2);
    assert_eq!(summarize(&tree[0], &set(&ids), &shown).check, Check::On);
    let first = tree[0].children[0].children[0].clone();
    set_checked(&mut ids, &[first], false, &shown);
    assert_eq!(summarize(&tree[0], &set(&ids), &shown).check, Check::Mixed);
    set_checked(&mut ids, &tree, false, &shown);
    assert!(ids.is_empty());
}

#[test]
fn removing_a_page_hides_it_but_not_later_links() {
    let mut facts = Facts { entries: records(&json!([{ "id": "1", "url": "https://h.test/a.zip", "source": "clipboard" }])), ..Default::default() };
    let gone: HashSet<String> = cleared_ids(&build_tree(&facts)).into_iter().collect();
    assert!(without_cleared(build_tree(&facts), &gone).is_empty());
    facts.entries.extend(records(&json!([{ "id": "2", "url": "https://h.test/b.zip", "source": "clipboard" }])));
    let left = without_cleared(build_tree(&facts), &gone);
    assert_eq!(lines(&left, &View::default()), ["From clipboard", "  b.zip"]);
}

#[test]
fn captures_merge_repeats_and_fold_noise_away() {
    let c = |id: &str, url: &str, confidence: f64, noise: &str| json!({ "candidate_id": id, "url": url, "confidence": confidence, "noise": noise });
    let batch = |id: &str, list: Value| json!({ "batch_id": id, "page_url": "https://p.test/x", "state": "pending", "candidates": list, "created_at": 1.0 });
    let batches = json!([
        batch("b1", json!([c("1", "https://h.test/a.mp4", 0.5, ""), c("2", "https://ads.test/x", 0.9, "ad")])),
        batch("b2", json!([c("3", "https://h.test/a.mp4", 0.9, "")])),
    ]);
    let tree = build_tree(&Facts { batches: records(&batches), ..Default::default() });
    assert_eq!(lines(&tree, &View::default()), ["p.test", "  a.mp4", "  Other requests"]);
    assert_eq!(tree[0].meta, "1 file · 1 other from your browser");
    assert_eq!(tree[0].children[0].score, Some(90));
}

#[test]
fn five_thousand_results_are_listed_quickly() {
    let many: Vec<Value> = (0..5000).map(|i| file(&i.to_string(), &format!("file-{i}.zip"), "h.test", 80)).collect();
    let facts = crawled(json!(many));
    let started = std::time::Instant::now();
    let tree = build_tree(&facts);
    let view = View { query: "zip".into(), ..Default::default() };
    assert_eq!(apply(&tree, &view, &Probe::default()).rows(&tree).len(), 5002);
    assert!(started.elapsed().as_millis() < 1500, "took {:?}", started.elapsed());
}
