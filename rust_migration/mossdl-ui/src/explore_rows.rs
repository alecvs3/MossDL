//! Turns the tree into the rows of the list: filters, sorting, grouping and what is open.
//! Pure functions only. Same rules as src/figma/pages/explore/exploreView.ts.

use std::cmp::Ordering;
use std::collections::HashSet;
use std::sync::Arc;

use crate::explore_filter::*;
use crate::explore_node::*;
use crate::explore_search::{Probe, Search};

/// A view with the rows its search and filters let through.
pub struct Shown<'a> {
    pub view: &'a View,
    pub filtering: bool,
    pub ids: Option<HashSet<String>>,
}

#[derive(Clone, Debug)]
pub struct Row {
    pub node: Arc<Node>,
    pub depth: usize,
    pub parent: Option<String>,
    pub flat: bool,
    pub open: bool,
}

struct Finder<'a> {
    search: Search,
    probe: &'a Probe,
    view: &'a View,
    facets: bool,
    ids: HashSet<String>,
}

impl Finder<'_> {
    /// Searching for a page or folder by name shows what is inside it. A look-up nested under a
    /// row is a page of its own, so its links must match themselves.
    fn visit(&mut self, n: &Node, inside_hit: bool, nested: bool, low_above: bool) -> bool {
        let low = low_above || n.low;
        let hit = !n.is(NodeType::Group) && self.search.matches(n, self.probe);
        let nested_page = nested && matches!(n.origin, Origin::Crawl(_));
        let inside = !nested_page && (inside_hit || (hit && self.search.text_only));
        let own = (hit || inside) && (!self.facets || facets_match(n, self.view, low));
        if own {
            self.ids.insert(n.id.clone());
        }
        let mut below = false;
        for child in &n.children {
            below |= self.visit(child, inside, true, low);
        }
        // The user followed a found row and nothing on the new page matches the words: show its
        // few likely links, so the page does not look empty.
        if nested_page && inside_hit && !own && !below && !self.facets {
            let mut likely = Vec::new();
            n.children.iter().for_each(|c| actionable(c, &mut likely));
            if (1..=10).contains(&likely.len()) {
                self.ids.insert(n.id.clone());
                self.ids.extend(likely);
                return true;
            }
        }
        own || below
    }
}

fn actionable(n: &Node, out: &mut Vec<String>) {
    if n.low {
        return;
    }
    if !matches!(n.kind_of_row, NodeType::Group | NodeType::Source) && (n.followable || n.is_downloadable()) {
        out.push(n.id.clone());
    }
    n.children.iter().for_each(|c| actionable(c, out));
}

/// Works out which rows the search and filters let through.
pub fn apply<'a>(tree: &[Arc<Node>], view: &'a View, probe: &Probe) -> Shown<'a> {
    if !view.filtering() {
        return Shown { view, filtering: false, ids: None };
    }
    let mut finder = Finder { search: Search::new(&view.query), probe, view, facets: view.faceted(), ids: HashSet::new() };
    for root in tree {
        finder.visit(root, false, false, false);
    }
    Shown { view, filtering: true, ids: Some(finder.ids) }
}

impl Shown<'_> {
    fn hidden(&self, n: &Node) -> bool {
        (n.low && !self.view.show_low) || self.view.removed.contains(&n.id)
    }

    fn passes(&self, n: &Node) -> bool {
        self.ids.as_ref().is_none_or(|ids| ids.contains(&n.id))
    }

    fn visible(&self, n: &Node) -> bool {
        !self.hidden(n) && (self.passes(n) || n.children.iter().any(|c| self.visible(c)))
    }

    /// Closing search results is remembered apart from the tree's own state.
    pub fn open_key(&self, n: &Node) -> String {
        if self.filtering { format!("search:{}", n.id) } else { n.id.clone() }
    }

    /// Pages the user asked for, running work and good downloads start open; the rest starts closed.
    pub fn is_open(&self, n: &Node) -> bool {
        if let Some(open) = self.view.open.get(&self.open_key(n)) {
            return *open;
        }
        let is_crawl = |n: &Node| matches!(n.origin, Origin::Crawl(_));
        match () {
            _ if self.filtering || n.busy.is_some() || n.children.iter().any(|c| c.busy.is_some()) => true,
            _ if n.low => false,
            _ if n.open_by_default || n.hot => true,
            _ => n.is_header() && (is_crawl(n) || n.via == "Pasted" || n.children.iter().any(|c| is_crawl(c))),
        }
    }

    pub fn walk<'n>(&self, nodes: &'n [Arc<Node>], low_above: bool, visit: &mut dyn FnMut(&'n Arc<Node>, bool)) {
        for n in nodes.iter().filter(|n| !self.hidden(n)) {
            let low = low_above || n.low;
            visit(n, low);
            self.walk(&n.children, low, visit);
        }
    }

    fn under(&self, n: &Arc<Node>, fits: impl Fn(&Node) -> bool) -> Vec<Arc<Node>> {
        let mut out = Vec::new();
        self.walk(std::slice::from_ref(n), false, &mut |x, _| {
            if fits(x) && self.passes(x) {
                out.push(x.clone());
            }
        });
        out
    }

    /// Files at or under a row, leaving out what is hidden or filtered away.
    pub fn files_under(&self, n: &Arc<Node>) -> Vec<Arc<Node>> {
        self.under(n, Node::is_downloadable)
    }

    pub fn links_under(&self, n: &Arc<Node>) -> Vec<Arc<Node>> {
        self.under(n, Node::is_follow_target)
    }

    /// The starred files of a page, else its files, else the starred links. Links nobody starred
    /// are left out: on an ad page they are adverts.
    pub fn best_under(&self, n: &Arc<Node>) -> Vec<Arc<Node>> {
        let mut best = None;
        walk(&n.children, &mut |c, _| {
            if best.is_none() && c.best {
                best = Some(c.clone());
            }
        });
        let starred = best.as_ref().map(|b| self.files_under(b)).unwrap_or_default();
        if !starred.is_empty() {
            return starred;
        }
        let files = self.files_under(n);
        if !files.is_empty() { files } else { best.map(|b| self.links_under(&b)).unwrap_or_default() }
    }

    /// How many rows were found out of how many looked at, closed rows included.
    pub fn counts(&self, tree: &[Arc<Node>]) -> (usize, usize) {
        let (mut found, mut total) = (0, 0);
        self.walk(tree, false, &mut |n, low| {
            let counted = !n.is(NodeType::Group) && (!self.view.files_only() || n.is_downloadable());
            if counted && (!self.view.faceted() || facets_match(n, self.view, low)) {
                total += 1;
                found += usize::from(self.passes(n));
            }
        });
        (found, total)
    }

    /// A page's starred result that the search or filters leave out of the list.
    pub fn hidden_best(&self, tree: &[Arc<Node>]) -> Option<Arc<Node>> {
        self.ids.as_ref()?;
        fn starred(shown: &Shown, n: &Arc<Node>) -> Option<Arc<Node>> {
            match () {
                _ if shown.hidden(n) => None,
                _ if n.best => Some(n.clone()),
                _ => n.children.iter().find_map(|c| starred(shown, c)),
            }
        }
        fn listed(shown: &Shown, n: &Node) -> bool {
            shown.passes(n) || n.children.iter().any(|c| listed(shown, c))
        }
        tree.iter().filter_map(|n| starred(self, n)).find(|n| !listed(self, n))
    }

    fn sort(&self, list: &mut [Arc<Node>]) {
        let Some((key, ascending)) = self.view.sort else { return };
        let compare = |a: &Node, b: &Node| -> Ordering {
            match key {
                SortKey::Name => a.label.to_lowercase().cmp(&b.label.to_lowercase()),
                SortKey::Kind => a.ext.cmp(&b.ext),
                SortKey::Size => a.size.cmp(&b.size),
                SortKey::Host => a.host.cmp(&b.host),
                SortKey::Match => a.score.cmp(&b.score),
            }
        };
        list.sort_by(|a, b| if ascending { compare(a, b) } else { compare(b, a) });
    }

    pub fn rows(&self, tree: &[Arc<Node>]) -> Vec<Row> {
        let mut rows = Vec::new();
        for root in regroup(tree, self.view) {
            self.push_rows(&root, 0, None, false, &mut rows);
        }
        rows
    }

    fn push_rows(&self, n: &Arc<Node>, depth: usize, parent: Option<&str>, flat: bool, rows: &mut Vec<Row>) {
        if !self.visible(n) {
            return;
        }
        let open = !flat && !n.children.is_empty() && self.is_open(n);
        rows.push(Row { node: n.clone(), depth, parent: parent.map(str::to_string), flat, open });
        if !open {
            return;
        }
        let mut children = n.children.clone();
        self.sort(&mut children);
        for child in &children {
            self.push_rows(child, depth + 1, Some(&n.id), self.view.files_only(), rows);
        }
    }
}
