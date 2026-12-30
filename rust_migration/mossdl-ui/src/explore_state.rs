//! What the Explore page remembers, and the list worked out from it. The list is worked out again
//! only after something changed, never for each frame.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use gpui_kit::component::VirtualListScrollHandle;
use gpui_kit::*;
use mossdl_ui_model::selection::SelectionMachine;
use serde_json::Value;

use crate::explore_checks::*;
use crate::explore_elements::Facts;
use crate::explore_filter::{facet_counts, keep_live_facets, without_cleared, Counts, View};
use crate::explore_inputs::Inputs;
use crate::explore_menu::OpenMenu;
use crate::explore_node::*;
use crate::explore_rows::*;
use crate::explore_search::Probe;
use crate::explore_sources::build_tree;
use crate::shell_view::MossdlAppView;

/// How long a row that just arrived is marked "New".
const NEW_FOR_MS: f64 = 10_000.0;

pub fn now_ms() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64() * 1000.0)
}

#[derive(Clone)]
pub enum Retry {
    Crawl(String),
    Follow { node: Arc<Node>, open_page: bool, no_adblock: bool },
}

/// The notice above the list: a blocked page, or what the last step ended with.
#[derive(Clone, Default)]
pub struct Banner {
    pub text: String,
    pub warn: bool,
    /// The site's own page, where the user can get past the block.
    pub url: String,
    pub gate: String,
    pub retry: Option<Retry>,
}

/// Rows the user took off the list. The engine forgets them when the offer to undo ends.
pub struct Undo {
    pub text: String,
    pub hidden: HashSet<String>,
    pub dropped: Vec<Arc<Node>>,
    /// Filters that were cleared together with the rows.
    pub filters: Option<View>,
    pub until: f64,
}

/// What a link check said.
#[derive(Clone, Debug, Default)]
pub struct Checked {
    pub alive: bool,
    pub trap: bool,
    pub size: Option<u64>,
    pub latency_ms: u64,
}

#[derive(Clone, Default)]
pub struct Install {
    pub running: bool,
    pub percent: u64,
    pub message: String,
    pub error: String,
}

#[derive(Clone, Default)]
pub struct Auth {
    pub username: String,
    pub password: String,
    pub cookies: String,
    pub save: bool,
}

impl Auth {
    pub fn is_set(&self) -> bool {
        !self.username.trim().is_empty() || !self.password.is_empty() || !self.cookies.trim().is_empty()
    }

    pub fn payload(&self) -> Option<Value> {
        (self.is_set() || self.save).then(|| {
            serde_json::json!({ "username": self.username, "password": self.password, "cookies": self.cookies,
                "save_for_domain": self.save, "use_saved": true })
        })
    }
}

pub struct RowInfo {
    pub summary: Summary,
    /// The row's own button has something to download.
    pub downloads: bool,
    pub queued: bool,
    pub fresh: bool,
}

/// The list as shown, and the figures around it.
#[derive(Default)]
pub struct Listing {
    pub tree: Vec<Arc<Node>>,
    pub counts: Counts,
    pub rows: Rc<Vec<Row>>,
    pub info: Vec<RowInfo>,
    /// What the selection covers: files first, then links to follow.
    pub files: Vec<Arc<Node>>,
    pub links: Vec<Arc<Node>>,
    pub found: Option<(usize, usize)>,
    pub missed: Option<Arc<Node>>,
    pub sites: usize,
    pub fresh: usize,
    pub queued: HashSet<String>,
}

impl Listing {
    pub fn chosen(&self) -> Vec<Arc<Node>> {
        self.files.iter().chain(&self.links).cloned().collect()
    }

    pub fn position(&self, id: &str) -> Option<usize> {
        self.rows.iter().position(|r| r.node.id == id)
    }
}

pub struct ExploreUi {
    /// The language the tree was built in.
    built_in: &'static str,
    pub facts: Facts,
    pub view: View,
    pub selection: SelectionMachine,
    pub listing: Listing,
    pub full_tree: Vec<Arc<Node>>,
    pub stale_tree: bool,
    pub stale_rows: bool,
    pub inputs: Option<Inputs>,
    pub scroll: VirtualListScrollHandle,
    pub use_browser: bool,
    pub auth: Auth,
    pub auth_open: bool,
    pub filters_closed: bool,
    pub closed_sections: HashSet<&'static str>,
    pub group_menu: bool,
    pub menu: Option<OpenMenu>,
    pub banner: Option<Banner>,
    pub verify_open: bool,
    pub(crate) page_window: Option<crate::page_window::PageWindow>,
    pub(crate) stream: Option<crate::explore_stream::StreamUi>,
    pub undo: Option<Undo>,
    pub recent: Vec<String>,
    pub checked: HashMap<String, Checked>,
    pub checking: bool,
    pub refusing: HashMap<String, String>,
    pub(crate) refusing_asked: (String, f64),
    pub install: Install,
    pub solver_ready: Option<bool>,
    /// Requests the engine is working on: request id to the row or look-up it is for.
    pub pending: HashMap<String, String>,
    pub(crate) naming_until: f64,
    pub(crate) named: HashSet<String>,
    pub(crate) last_event: i64,
    pub(crate) polling: bool,
    pub(crate) turn: u64,
    pub(crate) last_crawl: u64,
    pub(crate) typed: (String, f64),
    pub(crate) tasks_key: u64,
    /// The link grabber section the list was made from.
    pub(crate) entries_seen: Value,
    pub(crate) syncing: bool,
    /// Height of each row of the list, in the window's own pixels.
    pub(crate) row_heights: Rc<Vec<Size<Pixels>>>,
    /// Where the list is kept for the next start; None keeps nothing.
    pub data_dir: Option<std::path::PathBuf>,
    seen: Option<HashMap<String, f64>>,
    fresh: HashMap<String, f64>,
    loaded_samples: bool,
}

impl Default for ExploreUi {
    fn default() -> Self {
        Self {
            facts: Facts::default(), view: View::default(), selection: SelectionMachine::default(), listing: Listing::default(),
            built_in: "", full_tree: vec![], stale_tree: true, stale_rows: true, inputs: None, scroll: VirtualListScrollHandle::new(),
            use_browser: false, auth: Auth::default(), auth_open: false, filters_closed: false, closed_sections: HashSet::new(),
            group_menu: false, menu: None, banner: None, verify_open: false, page_window: None, stream: None, undo: None, recent: vec![], checked: HashMap::new(),
            checking: false, refusing: HashMap::new(), refusing_asked: Default::default(), install: Install::default(),
            solver_ready: None, pending: HashMap::new(), naming_until: 0.0, named: HashSet::new(), last_event: 0, polling: false,
            turn: 0, last_crawl: 0, typed: Default::default(), tasks_key: 0, entries_seen: Value::Null, syncing: false, row_heights: Default::default(), data_dir: None, seen: None, fresh: HashMap::new(), loaded_samples: false,
        }
    }
}

impl ExploreUi {
    pub fn selected(&self) -> HashSet<String> {
        self.selection.selected_ids.iter().cloned().collect()
    }

    pub fn tree_changed(&mut self) {
        self.stale_tree = true;
    }

    pub fn rows_changed(&mut self) {
        self.stale_rows = true;
    }

    /// Runs `ask` with the list as filtered now.
    pub fn with_shown<T>(&self, ask: impl FnOnce(&Shown, &[Arc<Node>]) -> T) -> T {
        let probe = self.probe(self.selected());
        ask(&apply(&self.listing.tree, &self.view, &probe), &self.listing.tree)
    }

    fn probe(&self, selected: HashSet<String>) -> Probe {
        Probe { queued: self.listing.queued.clone(), selected, fresh: self.fresh.keys().cloned().collect(), now_ms: now_ms() }
    }

    pub fn set_checked(&mut self, nodes: &[Arc<Node>], on: bool) {
        let mut ids = std::mem::take(&mut self.selection.selected_ids);
        let probe = self.probe(ids.iter().cloned().collect());
        set_checked(&mut ids, nodes, on, &apply(&self.listing.tree, &self.view, &probe));
        self.selection.selected_ids = ids;
        self.rows_changed();
    }

    pub fn focus_row(&mut self, id: &str) {
        self.selection.focused_id = Some(id.to_string());
        self.selection.anchor_id = Some(id.to_string());
    }

    /// Rows from the anchor to `id`, in the order shown.
    pub fn span_to(&self, id: &str) -> Vec<Arc<Node>> {
        let anchor = self.selection.anchor_id.as_deref().unwrap_or(id);
        let order: Vec<String> = self.listing.rows.iter().map(|r| r.node.id.clone()).collect();
        let ids: HashSet<String> = SelectionMachine::select_range(&order, anchor, id).into_iter().collect();
        self.listing.rows.iter().filter(|r| ids.contains(&r.node.id)).map(|r| r.node.clone()).collect()
    }

    pub fn is_open(&self, n: &Node) -> bool {
        self.listing.rows.iter().find(|r| r.node.id == n.id).is_some_and(|r| r.open)
    }

    pub fn set_open(&mut self, nodes: &[Arc<Node>], open: bool) {
        let keys: Vec<String> = self.with_shown(|shown, _| nodes.iter().map(|n| shown.open_key(n)).collect());
        self.view.open.extend(keys.into_iter().map(|key| (key, open)));
        self.rows_changed();
    }

    pub fn set_all_open(&mut self, n: &Arc<Node>, open: bool) {
        let mut below = Vec::new();
        walk(std::slice::from_ref(n), &mut |x, _| below.extend((!x.children.is_empty()).then(|| x.clone())));
        self.set_open(&below, open);
    }

    /// What the box in the column titles ticks: while filtering, the files that were found.
    pub fn header_targets(&self) -> Vec<Arc<Node>> {
        let rows = |fits: fn(&Node) -> bool| self.listing.rows.iter().map(|r| &r.node).filter(|n| fits(n)).cloned().collect::<Vec<_>>();
        if !self.view.filtering() {
            return rows(|_| true);
        }
        let files = rows(Node::is_downloadable);
        if files.is_empty() { rows(Node::is_follow_target) } else { files }
    }

    pub fn clear_selection(&mut self) {
        self.selection.selected_ids.clear();
        self.rows_changed();
    }

    /// Rows that arrived while the page was in use. Only the top of a new branch is marked.
    fn mark_fresh(&mut self) {
        let now = now_ms();
        let first = self.seen.is_none();
        let seen = self.seen.get_or_insert_default();
        let fresh = &mut self.fresh;
        walk(&self.listing.tree, &mut |n, parent| {
            if seen.contains_key(&n.id) {
                return;
            }
            let parent_at = parent.and_then(|p| seen.get(&p.id)).copied().unwrap_or(0.0);
            seen.insert(n.id.clone(), if first { 0.0 } else { now });
            if !first && now - parent_at >= NEW_FOR_MS {
                fresh.insert(n.id.clone(), now);
            }
        });
    }

    /// Ends "New" marks that are old enough. Returns whether any ended.
    pub fn fade_fresh(&mut self) -> bool {
        let before = self.fresh.len();
        let now = now_ms();
        self.fresh.retain(|_, at| now - *at < NEW_FOR_MS);
        before != self.fresh.len()
    }

    fn rebuild(&mut self, tasks: &HashMap<String, Value>) {
        // The tree holds words, so another language builds it again.
        if std::mem::replace(&mut self.built_in, crate::i18n::current()) != crate::i18n::current() {
            self.stale_tree = true;
        }
        if std::mem::take(&mut self.stale_tree) {
            self.full_tree = build_tree(&self.facts);
            self.stale_rows = true;
        }
        if !std::mem::take(&mut self.stale_rows) {
            return;
        }
        self.listing.tree = without_cleared(self.full_tree.clone(), &self.view.removed);
        self.mark_fresh();
        let counts = facet_counts(&self.listing.tree, &self.view);
        keep_live_facets(&mut self.view, &counts);
        let queued = queued_rows(&self.listing.tree, &self.facts.batches, tasks);
        self.listing.queued = queued.clone();
        let selected = self.selected();
        let probe = self.probe(selected.clone());
        let tree = std::mem::take(&mut self.listing.tree);
        let shown = apply(&tree, &self.view, &probe);
        let rows = shown.rows(&tree);
        let info = rows.iter().map(|row| {
            let n = &row.node;
            let downloads = match n.kind_of_row {
                NodeType::Folder => !shown.files_under(n).is_empty() || !shown.links_under(n).is_empty(),
                NodeType::Site | NodeType::Source => !shown.best_under(n).is_empty(),
                _ => n.is_downloadable(),
            };
            RowInfo { summary: summarize(n, &selected, &shown), downloads, queued: queued.contains(&n.id), fresh: self.fresh.contains_key(&n.id) }
        }).collect();
        let sites: HashSet<String> = tree.iter().map(|n| if n.url.is_empty() { n.id.clone() } else { site_of(&n.url) }).collect();
        let mut fresh = 0;
        walk(&tree, &mut |n, _| fresh += usize::from(self.fresh.contains_key(&n.id)));
        self.listing = Listing {
            counts, info, rows: Rc::new(rows), sites: sites.len(), fresh, queued,
            files: covered(&tree, &selected, &shown, true),
            links: covered(&tree, &selected, &shown, false),
            found: (!self.view.query.trim().is_empty()).then(|| shown.counts(&tree)),
            missed: shown.hidden_best(&tree),
            tree,
        };
    }
}

/// "In Downloads" is the engine's task list, not a flag kept here.
fn queued_rows(tree: &[Arc<Node>], batches: &[Batch], tasks: &HashMap<String, Value>) -> HashSet<String> {
    let mut by_url: HashMap<&str, Vec<&Value>> = HashMap::new();
    for task in tasks.values() {
        by_url.entry(task["source_url"].as_str().unwrap_or("")).or_default().push(task);
    }
    let imported: HashSet<&str> = batches.iter().filter(|b| b.state == "imported").map(|b| b.batch_id.as_str()).collect();
    let mut queued = HashSet::new();
    walk(tree, &mut |n, _| {
        let item = n.element().map_or("", |e| &e.item_id);
        let holds = |task: &&Value| {
            let chosen = task["selected_item_ids"].as_array().filter(|ids| !ids.is_empty() && !item.is_empty());
            chosen.is_none_or(|ids| ids.iter().any(|id| id == item))
        };
        let captured = matches!(&n.origin, Origin::Capture { batch, .. } if imported.contains(batch.as_str()));
        if n.is_downloadable() && (captured || by_url.get(n.url.as_str()).is_some_and(|tasks| tasks.iter().any(|t| holds(t)))) {
            queued.insert(n.id.clone());
        }
    });
    queued
}

impl MossdlAppView {
    /// Brings the list up to date before it is drawn.
    pub(crate) fn explore_update(&mut self) {
        self.take_engine_state();
        if !self.live.connected() && !std::mem::replace(&mut self.explore_ui.loaded_samples, true) {
            self.load_explore_samples();
        }
        self.explore_ui.rebuild(&self.live.tasks);
    }

    /// `--demo` only: a look-up in the engine's own shape.
    fn load_explore_samples(&mut self) {
        let sample = self.live.section("explore");
        if let Ok(page) = serde::Deserialize::deserialize(&sample["page"]) {
            let page: Page = page;
            self.explore_ui.facts.crawls = vec![Crawl { id: "x1".into(), url: page.url.clone(), page: Some(Arc::new(page)), started_at: now_ms(), ..Default::default() }];
        }
        self.explore_ui.facts.entries = records(&sample["linkgrabber"]);
        self.explore_ui.tree_changed();
    }
}
