//! Right-click menus of the Explore list. Same entries as exploreMenus.ts.

use std::sync::Arc;

use gpui_kit::*;

use crate::archive_look::node_archive;
use crate::explore_checks::{summarize, Check};
use crate::explore_data::{Ask, Then};
use crate::explore_download::How;
use crate::explore_node::*;
use crate::explore_search::SEARCH_HELP;
use crate::explore_stream::is_stream;
use crate::file_kind::kind_named;
use crate::i18n::{fill, in_sentence, t, tn};
use crate::icons::ic;
use crate::page_window::{page_to_show, PageToShow};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{menu_panel, menu_row, menu_separator};

type Nodes = Vec<Arc<Node>>;

#[derive(Clone)]
pub enum Act {
    Download(Nodes, How),
    Follow(Arc<Node>, bool),
    FollowAll(Nodes, bool),
    Again(String, bool),
    /// The texts, and the key of what to say afterwards.
    Copy(Vec<String>, &'static str),
    Open(String),
    Tick(Nodes, bool),
    TickKind(String),
    TickHost(String),
    OnlyKind(String),
    ShowHost(String),
    Fold(Arc<Node>, bool),
    FoldAll(Arc<Node>, bool),
    Remove(Nodes),
    Search(&'static str),
    Explore(String),
    Preview(Nodes),
    ShowPage(PageToShow),
    Stream(Arc<Node>),
}

pub enum Item {
    Heading(String),
    Line,
    Entry { label: String, glyph: Option<&'static str>, keys: &'static str, act: Option<Act> },
}

fn entry(label: impl Into<String>, glyph: Option<&'static str>, keys: &'static str, act: Act) -> Item {
    Item::Entry { label: label.into(), glyph, keys, act: Some(act) }
}

impl Item {
    fn only_if(self, enabled: bool) -> Self {
        match self {
            Item::Entry { label, glyph, keys, act } => Item::Entry { label, glyph, keys, act: act.filter(|_| enabled) },
            other => other,
        }
    }
}

pub struct OpenMenu {
    pub at: Point<Pixels>,
    pub items: Vec<Item>,
    /// The entry the arrow keys are on.
    pub current: Option<usize>,
}

/// What a menu needs to know about its row and the selection.
pub struct About {
    pub open: bool,
    pub check: Check,
    pub queued: bool,
    pub files: Nodes,
    pub links: Nodes,
    pub best: Nodes,
    pub chosen: Nodes,
    pub chosen_links: Nodes,
    pub page: Option<PageToShow>,
}

const LINKS: How = How { pick_folder: false, links_too: true };
const TO_FOLDER: How = How { pick_folder: true, links_too: true };

fn urls(nodes: &[Arc<Node>]) -> Vec<String> {
    nodes.iter().map(|n| n.url.clone()).collect()
}

/// "Preview contents…", when the rows are the parts of one archive.
fn preview(nodes: &[Arc<Node>]) -> Option<Item> {
    node_archive(nodes).map(|parts| entry(format!("{}…", t("native.previewContents")), Some(ic::LAYERS), "", Act::Preview(parts)))
}

fn selection_menu(chosen: Nodes, links: Nodes) -> Vec<Item> {
    let add = if chosen.len() > links.len() { "exploreExt.exploreAddFilesToDownloads" } else { "exploreExt.exploreAddPartsToDownloads" };
    let mut items = vec![
        Item::Heading(fill("common.selectedCount", &[("count", &chosen.len().to_string())])),
        entry(tn(add, chosen.len()), Some(ic::DOWNLOAD), "Enter", Act::Download(chosen.clone(), LINKS)),
        entry(t("native.downloadToFolder"), Some(ic::FOLDER), "", Act::Download(chosen.clone(), TO_FOLDER)),
    ];
    items.extend(preview(&chosen));
    if !links.is_empty() {
        let follow = tn("exploreExt.exploreFollowLinks", links.len());
        items.push(entry(follow.clone(), Some(ic::PLAY), "", Act::FollowAll(links.clone(), false)));
        items.push(entry(format!("{follow} · {}", t("native.followInBrowser")), Some(ic::GLOBE), "", Act::FollowAll(links, true)));
    }
    items.extend([
        Item::Line,
        entry(fill("routesExt.copyManyAddresses", &[("count", &chosen.len().to_string())]), Some(ic::COPY), "Ctrl+C", Act::Copy(urls(&chosen), "native.copiedAddresses")),
        entry(t("native.copyFileNames"), None, "", Act::Copy(chosen.iter().map(|c| c.label.clone()).collect(), "native.copiedFileNames")),
        Item::Line,
        entry(t("exploreExt.historyClearSelectionAria"), None, "Esc", Act::Tick(chosen.clone(), false)),
        entry(format!("{} ({})", t("native.removeFromExplore"), plural(chosen.len(), "row")), Some(ic::TRASH), "Del", Act::Remove(chosen)),
    ]);
    items
}

pub fn row_menu(n: &Arc<Node>, about: About) -> Vec<Item> {
    let one = || vec![n.clone()];
    let About { open, check, queued, files, links, best, chosen, chosen_links, page } = about;
    if chosen.len() > 1 && chosen.iter().any(|c| c.id == n.id) {
        return selection_menu(chosen, chosen_links);
    }
    let select = || entry(if check == Check::On { t("exploreExt.rowUnselect") } else { t("exploreExt.rowSelect") }, None, "Space", Act::Tick(one(), check != Check::On));
    let remove = || entry(t("native.removeFromExplore"), Some(ic::TRASH), "Del", Act::Remove(one()));
    let page = page.map(|page| entry(t("exploreExt.pageShow"), Some(ic::EYE), "", Act::ShowPage(page)));
    let expand = || match n.children.is_empty() {
        true => vec![],
        false => vec![
            entry(if open { t("exploreExt.rowCollapse") } else { t("exploreExt.rowExpand") }, Some(if open { ic::COLLAPSE } else { ic::EXPAND }), if open { "Left" } else { "Right" }, Act::Fold(n.clone(), !open)),
            entry(t("native.expandBelow"), None, "*", Act::FoldAll(n.clone(), true)),
        ],
    };
    if n.is_downloadable() {
        let mut items = vec![
            entry(if queued { t("shellExt.dupDownloadAgain") } else { t("exploreExt.rowAddToDownloads") }, Some(ic::DOWNLOAD), "Enter", Act::Download(one(), How::default())),
            entry(t("native.downloadToFolder"), Some(ic::FOLDER), "", Act::Download(one(), TO_FOLDER)),
        ];
        items.extend(preview(&one()));
        if is_stream(n) {
            items.push(entry(format!("{}…", t("exploreExt.mediaChooseVariant")), Some(ic::LAYERS), "", Act::Stream(n.clone())));
        }
        items.extend([Item::Line, select()]);
        if !n.kind.is_empty() {
            let kind = in_sentence(kind_named(&n.kind).name());
            items.push(entry(fill("native.menuSelectKind", &[("kind", &kind)]), None, "", Act::TickKind(n.kind.clone())));
            items.push(entry(fill("native.menuShowKind", &[("kind", &kind)]), Some(ic::SLIDERS), "", Act::OnlyKind(n.kind.clone())));
        }
        if !n.host.is_empty() {
            items.push(entry(fill("native.menuSelectHost", &[("host", &n.host)]), None, "", Act::TickHost(n.host.clone())));
            items.push(entry(fill("native.menuShowHost", &[("host", &n.host)]), Some(ic::SLIDERS), "", Act::ShowHost(n.host.clone())));
        }
        items.extend([
            Item::Line,
            entry(t("routesExt.copyAddress"), Some(ic::COPY), "Ctrl+C", Act::Copy(urls(&one()), "native.copiedAddress")),
            entry(t("native.menuCopyName"), None, "", Act::Copy(vec![n.label.clone()], "native.copiedFileName")),
            entry(t("routesExt.openInBrowser"), Some(ic::EXTERNAL_LINK), "", Act::Open(n.url.clone())),
            Item::Line,
            remove(),
        ]);
        return items;
    }
    let noun = if files.is_empty() { "part" } else { "file" };
    let counted = |what: &str, count: usize, noun: &str| format!("{what} ({})", plural(count, noun));
    let all = if files.is_empty() { links.clone() } else { files.clone() };
    let download_all = || entry(counted(t("explore.downloadAll"), all.len(), noun), Some(ic::DOWNLOAD), "", Act::Download(all.clone(), LINKS));
    if n.is_header() {
        let has_best = !best.is_empty();
        let mut items = vec![
            entry(t("exploreExt.rowDownloadBestMatch"), Some(ic::DOWNLOAD), "", Act::Download(best, LINKS)).only_if(has_best),
            download_all().only_if(!all.is_empty()),
        ];
        if files.is_empty() && !links.is_empty() {
            items.push(entry(counted(t("native.menuFollowAll"), links.len(), "link"), Some(ic::PLAY), "", Act::FollowAll(links, false)));
        }
        items.push(Item::Line);
        items.extend(expand());
        items.push(entry(t("native.collapseBelow"), None, "", Act::FoldAll(n.clone(), false)));
        items.extend([select(), Item::Line]);
        if let Origin::Crawl(id) = &n.origin {
            items.push(entry(t("native.exploreAgain"), Some(ic::REFRESH_CW), "", Act::Again(id.clone(), false)));
            items.push(entry(format!("{} · {}", t("native.exploreAgain"), t("exploreExt.exploreUseBrowser")), Some(ic::GLOBE), "", Act::Again(id.clone(), true)));
        }
        items.extend(page);
        if !n.url.is_empty() {
            items.push(entry(t("native.menuOpenPage"), Some(ic::EXTERNAL_LINK), "", Act::Open(n.url.clone())));
            items.push(entry(t("native.menuCopyPage"), Some(ic::COPY), "", Act::Copy(vec![n.url.clone()], "native.copiedPageAddress")));
        }
        items.extend([Item::Line, remove()]);
        return items;
    }
    if n.is(NodeType::Group) {
        let mut items = expand();
        items.extend([
            Item::Line,
            entry(fill("native.menuSelectGroup", &[("name", &n.label)]), None, "Space", Act::Tick(one(), true)),
            download_all().only_if(!all.is_empty()),
            entry(t("exploreExt.exploreCopyAddresses"), Some(ic::COPY), "", Act::Copy(urls(&all), "native.copiedAddresses")).only_if(!all.is_empty()),
        ]);
        return items;
    }
    // Buttons, steps, mirrors and folders.
    let mut items = Vec::new();
    if n.followable {
        items.push(entry(t("exploreExt.rowFollow"), Some(ic::PLAY), "Enter", Act::Follow(n.clone(), false)));
        items.push(entry(t("native.followInBrowser"), Some(ic::GLOBE), "", Act::Follow(n.clone(), true)));
        if n.is_follow_target() {
            items.push(entry(t("exploreExt.rowAddToDownloads"), Some(ic::DOWNLOAD), "", Act::Download(one(), LINKS)));
            items.extend(preview(&one()));
        }
    }
    if !all.is_empty() && !n.children.is_empty() {
        items.push(download_all());
        items.extend(preview(&all).filter(|_| !n.followable));
        items.push(entry(t("native.downloadToFolder"), Some(ic::FOLDER), "", Act::Download(all, TO_FOLDER)));
        if files.is_empty() {
            items.push(entry(counted(t("native.menuFollowAll"), links.len(), "part"), Some(ic::PLAY), "", Act::FollowAll(links.clone(), false)));
            items.push(entry(t("native.menuFollowAllBrowser"), Some(ic::GLOBE), "", Act::FollowAll(links, true)));
        }
    }
    items.extend(expand());
    items.extend([select(), Item::Line]);
    items.extend(page);
    if !n.url.is_empty() {
        items.push(entry(t("routesExt.copyAddress"), Some(ic::COPY), "Ctrl+C", Act::Copy(urls(&one()), "native.copiedAddress")));
        items.push(entry(t("routesExt.openInBrowser"), Some(ic::EXTERNAL_LINK), "", Act::Open(n.url.clone())));
    }
    items.push(remove());
    items
}

impl MossdlAppView {
    pub(crate) fn open_explore_menu(&mut self, n: &Arc<Node>, at: Point<Pixels>) {
        self.explore_ui.selection.focused_id = Some(n.id.clone());
        self.explore_update();
        let ui = &self.explore_ui;
        let selected = ui.selected();
        let about = ui.with_shown(|shown, _| About {
            open: ui.is_open(n),
            check: summarize(n, &selected, shown).check,
            queued: ui.listing.queued.contains(&n.id),
            files: shown.files_under(n),
            links: shown.links_under(n),
            best: if n.is_header() { shown.best_under(n) } else { vec![] },
            chosen: ui.listing.chosen(),
            chosen_links: ui.listing.links.clone(),
            page: page_to_show(n, &ui.facts.crawls),
        });
        self.show_explore_menu(at, row_menu(n, about));
    }

    fn show_explore_menu(&mut self, at: Point<Pixels>, items: Vec<Item>) {
        self.explore_ui.menu = Some(OpenMenu { at, items, current: None });
    }

    pub(crate) fn open_search_help(&mut self, at: Point<Pixels>) {
        let mut items = vec![Item::Heading(t("exploreExt.searchBarNarrowHeading").into())];
        items.extend(SEARCH_HELP.iter().map(|(insert, what)| entry(if what.starts_with("native.") { t(what) } else { what }, None, "", Act::Search(insert))));
        self.show_explore_menu(at, items);
    }

    pub(crate) fn open_recent(&mut self, at: Point<Pixels>) {
        let mut items = vec![Item::Heading(t("exploreExt.exploreRecentlyExplored").into())];
        items.extend(self.explore_ui.recent.iter().map(|url| entry(short_url(url), Some(ic::HISTORY), "", Act::Explore(url.clone()))));
        self.show_explore_menu(at, items);
    }

    pub(crate) fn run_explore_act(&mut self, act: Act, window: &mut Window, cx: &mut Context<Self>) {
        self.explore_ui.menu = None;
        let auth = self.explore_ui.auth.payload();
        match act {
            Act::Download(nodes, how) => self.explore_download(nodes, how, cx),
            Act::Follow(n, headless) => self.explore_follow(n, headless, auth, true, false, cx),
            Act::FollowAll(nodes, headless) => self.explore_follow_all(nodes, headless, cx),
            Act::Again(id, headless) => {
                if let Some(c) = self.explore_ui.facts.crawls.iter().find(|c| c.id == id).cloned() {
                    let ask = Ask { url: c.url, parent: c.parent, source_url: c.source_url, headless, auth, request: c.request };
                    self.explore_page(ask, Then::Nothing, cx);
                }
            }
            Act::Copy(texts, what) => self.explore_copy(texts, what, cx),
            Act::Open(url) => self.explore_open_external(url, cx),
            Act::Tick(nodes, on) => self.explore_ui.set_checked(&nodes, on),
            Act::TickKind(kind) => self.tick_where(|n| n.kind == kind),
            Act::TickHost(host) => self.tick_where(|n| n.host == host),
            Act::OnlyKind(kind) => self.explore_ui.view.kind = kind,
            Act::ShowHost(host) => {
                let hosts = &mut self.explore_ui.view.hosts;
                if !hosts.contains(&host) {
                    hosts.push(host);
                }
            }
            Act::Fold(n, open) => self.explore_ui.set_open(&[n], open),
            Act::FoldAll(n, open) => self.explore_ui.set_all_open(&n, open),
            Act::Remove(nodes) => self.explore_remove(nodes, cx),
            Act::Search(insert) => self.add_to_search(insert, window, cx),
            Act::Stream(n) => self.choose_stream(&n, cx),
            Act::ShowPage(page) => self.show_page(page, cx),
            Act::Preview(parts) => self.preview_nodes(parts, cx),
            Act::Explore(url) => self.explore_address(&url, cx),
        }
        self.explore_ui.rows_changed();
        cx.notify();
    }

    fn tick_where(&mut self, fits: impl Fn(&Node) -> bool) {
        let mut hits = Vec::new();
        walk(&self.explore_ui.listing.tree, &mut |n, _| hits.extend((n.is_downloadable() && fits(n)).then(|| n.clone())));
        self.explore_ui.set_checked(&hits, true);
    }

    fn add_to_search(&mut self, insert: &str, window: &mut Window, cx: &mut Context<Self>) {
        let query = self.explore_ui.view.query.trim_end().to_string();
        let next = if query.is_empty() { insert.to_string() } else { format!("{query} {insert}") };
        self.explore_ui.set_query(next);
        self.explore_ui.sync_query();
        if let Some(input) = self.explore_ui.inputs.as_ref().map(|i| i.query.clone()) {
            input.update(cx, |state, cx| state.focus(window, cx));
        }
    }

    pub(crate) fn render_explore_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let menu = self.explore_ui.menu.as_ref()?;
        let mut panel = menu_panel(p)
            .id("explore-menu")
            .observe()
            .debug_selector(|| "explore-menu".into())
            .role(Role::Menu)
            .min_w(rems(14.0))
            .max_w(rems(30.0))
            .occlude()
            .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.explore_ui.menu = None;
                cx.notify();
            }));
        for (i, item) in menu.items.iter().enumerate() {
            panel = match item {
                Item::Line => panel.child(menu_separator(p)),
                Item::Heading(text) => panel.child(
                    div().px(rems(0.5)).py(rems(0.25)).text_size(css(10.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_subtle).truncate().child(text.clone()),
                ),
                Item::Entry { label, glyph, keys, act } => {
                    let keys = (!keys.is_empty()).then(|| keys.to_string());
                    let mut row = menu_row(&format!("explore-menu-{i}"), *glyph, false, label.clone(), keys, act.is_some(), p).overflow_hidden();
                    if menu.current == Some(i) {
                        row = row.bg(p.bg_menu_hover);
                    }
                    panel.child(match act.clone() {
                        Some(act) => row.on_click(cx.listener(move |this, _, window, cx| this.run_explore_act(act.clone(), window, cx))),
                        None => row,
                    })
                }
            };
        }
        Some(deferred(anchored().position(menu.at).snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(4))
    }
}
