//! Which rows are ticked, and what a selection covers. Pure functions only.

use std::collections::HashSet;
use std::sync::Arc;

use crate::explore_elements::NAMED_FILE;
use crate::explore_node::*;
use crate::explore_rows::{Row, Shown};

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum Check {
    On,
    #[default]
    Off,
    Mixed,
}

/// A link ticked before its file was named keeps that file ticked.
fn link_of(id: &str) -> &str {
    id.strip_suffix(NAMED_FILE).unwrap_or(id)
}

fn is_selected(n: &Node, selected: &HashSet<String>) -> bool {
    selected.contains(&n.id) || selected.contains(link_of(&n.id))
}

/// What a row shows about everything under it.
#[derive(Clone, Debug, Default)]
pub struct Summary {
    pub check: Check,
    pub files: usize,
    pub size: u64,
    pub best: i64,
}

pub fn summarize(n: &Arc<Node>, selected: &HashSet<String>, shown: &Shown) -> Summary {
    let of = |ticked: usize, all: usize| match ticked {
        0 => Check::Off,
        t if t == all => Check::On,
        _ => Check::Mixed,
    };
    if n.children.is_empty() {
        let check = if is_selected(n, selected) { Check::On } else { Check::Off };
        let file = n.is_downloadable();
        return Summary { check, files: usize::from(file), size: n.size.unwrap_or(0), best: n.score() };
    }
    let files = shown.files_under(n);
    let check = if files.is_empty() {
        let links = shown.links_under(n);
        if links.is_empty() {
            if selected.contains(&n.id) { Check::On } else { Check::Off }
        } else {
            of(links.iter().filter(|l| selected.contains(&l.id)).count(), links.len())
        }
    } else {
        of(files.iter().filter(|f| is_selected(f, selected)).count(), files.len())
    };
    Summary {
        check,
        files: files.len(),
        size: files.iter().filter_map(|f| f.size).sum(),
        best: files.iter().map(|f| f.score()).max().unwrap_or(0),
    }
}

/// Ticking a row ticks everything shown beneath it; unticking clears it all.
pub fn set_checked(selected: &mut Vec<String>, nodes: &[Arc<Node>], on: bool, shown: &Shown) {
    let mut have: HashSet<String> = selected.iter().cloned().collect();
    for n in nodes {
        if on {
            let own = [n.id.clone()];
            let below = shown.files_under(n).into_iter().chain(shown.links_under(n)).map(|x| x.id.clone());
            for id in own.into_iter().chain(below) {
                if have.insert(id.clone()) {
                    selected.push(id);
                }
            }
        } else {
            walk(std::slice::from_ref(n), &mut |x, _| {
                have.remove(&x.id);
                have.remove(link_of(&x.id));
            });
        }
    }
    selected.retain(|id| have.contains(id));
}

/// Files the selection covers, or links to follow, each once.
pub fn covered(tree: &[Arc<Node>], selected: &HashSet<String>, shown: &Shown, files: bool) -> Vec<Arc<Node>> {
    if selected.is_empty() {
        return vec![];
    }
    let mut seen = HashSet::new();
    let all = tree.iter().flat_map(|root| if files { shown.files_under(root) } else { shown.links_under(root) });
    all.filter(|n| if files { is_selected(n, selected) } else { selected.contains(&n.id) }).filter(|n| seen.insert(n.id.clone())).collect()
}

/// Topmost selected rows, so Delete removes a page and not only what is in it.
pub fn remove_targets(rows: &[Row], selected: &HashSet<String>) -> Vec<Arc<Node>> {
    let mut inside: HashSet<&str> = HashSet::new();
    let mut out = Vec::new();
    for row in rows {
        let below = row.parent.as_deref().is_some_and(|p| inside.contains(p));
        if below || selected.contains(&row.node.id) {
            inside.insert(&row.node.id);
            if !below {
                out.push(row.node.clone());
            }
        }
    }
    out
}
