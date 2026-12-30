//! An explored page as a row: its links sorted into groups, archives and mirrors into folders.
//! Same rules as `crawlChildren` in src/figma/pages/explore/exploreModel.ts.

use crate::i18n::{fill, t};
use std::cmp::Reverse;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, LazyLock};

use regex::Regex;

use crate::explore_elements::*;
use crate::explore_groups::*;
use crate::explore_node::*;

/// Words that mark site navigation rather than content.
static NAV_TEXT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)^(home|about|contact|login|log in|register|sign ?(in|up)|search|category|categories|tag|tags|faq|dmca|privacy|terms|vip|discord|next|prev(ious)?|page \d+|\d+|more|read more)$").unwrap()
});
static NAV_PATH: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)/(category|tag|author|page|search|feed|wp-|tdb_)").unwrap());
static OPTIONAL: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?:^|[._\s-])(?:fg-selective|fg-optional|selective-|optional-|voiceover|\w+-vo\.bin)").unwrap());

/// From this score a page's best row gets the star.
const PROMISING: i64 = 65;
const RECOMMEND: i64 = 70;

fn is_post_link(el: &Element, site: &str) -> bool {
    let text = el.text.trim();
    let path = url::Url::parse(&el.target_url).map(|u| u.path().to_string()).unwrap_or_default();
    el.tag == "a" && site_of(&el.target_url) == site && text.chars().count() >= 8 && !NAV_TEXT.is_match(text) && path.len() > 1 && !NAV_PATH.is_match(&path)
}

fn is_optional(el: &Element) -> bool {
    matches!(el.payload_role.as_str(), "selective_language" | "optional_bonus" | "update_patch")
        || OPTIONAL.is_match(&format!("{} {} {}", el.package_name, el.filename_hint, el.text).to_lowercase())
}

struct Group {
    key: &'static str,
    label: &'static str,
    items: Vec<Row>,
    open: bool,
    hot: bool,
    low: bool,
}

fn group(key: &'static str, label: &'static str, items: Vec<Row>, open: bool) -> Group {
    Group { key, label, items, open, hot: false, low: !open }
}

pub fn crawl_children(crawl: &Crawl, facts: &Facts) -> Vec<Row> {
    let Some(page) = &crawl.page else { return vec![] };
    let site = site_of(&crawl.url);
    let (mut detected, mut optional, mut buttons, mut posts, mut other, mut rated, mut offered) =
        (vec![], vec![], vec![], Vec::<Row>::new(), vec![], vec![], vec![]);
    let mut packages: Vec<Package> = Vec::new();
    let mut package_at: HashMap<String, usize> = HashMap::new();
    let mut post_at: HashMap<String, usize> = HashMap::new();
    let mut collections: Vec<Row> = Vec::new();
    let to_press: HashSet<&String> = page.pick.iter().flat_map(|p| &p.buttons).collect();

    for el in &page.elements {
        let mut n = element_node(el, crawl, facts);
        if to_press.contains(&el.id) {
            offered.push(Arc::new(n));
            continue;
        }
        if el.chance.is_some() {
            rated.push(Arc::new(n)); // already in order: the engine put the likeliest file first
            continue;
        }
        let dead = n.low && matches!(n.tag, Some((Tone::Danger, _)));
        n.best = el.is_best && !dead;
        let extra = is_optional(el);
        if !el.group_path.is_empty() {
            add_to_collection(&mut collections, &crawl.id, &el.group_path, "", Arc::new(n));
            continue;
        }
        if el.is_multipart && !(el.package_name.is_empty() && el.multipart_base.is_empty()) {
            let label = if el.package_name.is_empty() { &el.multipart_base } else { &el.package_name };
            let key = if el.logical_group_id.is_empty() { label } else { &el.logical_group_id };
            let at = *package_at.entry(key.clone()).or_insert_with(|| {
                packages.push(Package { key: key.clone(), label: label.clone(), kind: display_kind(&el.file_kind), optional: extra, mirrors: vec![] });
                packages.len() - 1
            });
            packages[at].add(Arc::new(n), el, extra);
            continue;
        }
        let is_file = n.is(NodeType::File) || n.children.iter().any(|c| c.id.ends_with(NAMED_FILE));
        let rated_high = confirmed_score(el, crawl, facts).is_some() || el.category == "high_utility" || (is_file && el.category != "secondary" && el.score >= 60.0);
        if !dead && !el.is_chrome && rated_high {
            if extra { &mut optional } else { &mut detected }.push(Arc::new(n));
        } else if !el.is_chrome && ((n.is(NodeType::Button) && el.score > 0.0) || el.is_shortlink || el.category == "candidate") {
            buttons.push(Arc::new(n));
        } else if !el.is_chrome && is_post_link(el, &site) {
            match post_at.get(&n.url) {
                Some(&at) if n.label.len() > posts[at].label.len() => posts[at] = Arc::new(n),
                Some(_) => {}
                None => {
                    post_at.insert(n.url.clone(), posts.len());
                    posts.push(Arc::new(n));
                }
            }
        } else {
            n.low = true;
            other.push(Arc::new(n));
        }
    }

    let (extras, core): (Vec<_>, Vec<_>) = packages.into_iter().partition(|p| p.optional);
    let nodes = |list: Vec<Package>| list.into_iter().map(|p| Arc::new(p.into_node(&crawl.id))).collect::<Vec<Row>>();
    let (mut core, mut extras) = (nodes(core), nodes(extras));
    core.sort_by_key(|n| Reverse((n.best || n.children.iter().any(|c| c.best), n.score())));
    extras.sort_by_key(|n| Reverse(n.score()));
    for folder in &mut collections {
        finish_collection(Arc::make_mut(folder));
    }
    let mut detected = [collections, core, detected].concat();
    let optional = [extras, by_mirror_host(&crawl.id, optional)].concat();
    let build = |groups: Vec<Group>| groups.into_iter().filter(|g| !g.items.is_empty()).map(|g| {
        let row = Node::new(format!("{}/g:{}", crawl.id, g.key), NodeType::Group, g.label, Origin::None);
        Arc::new(Node { children: g.items, open_by_default: g.open, hot: g.hot, low: g.low, ..row })
    }).collect();
    let try_these = Group { hot: true, ..group("offered", t("native.tryButtons"), offered, true) };

    if !rated.is_empty() {
        // Once files were rated against a request, a star means "the one you asked for".
        walk_mut(&mut detected, &mut |n| n.best = false);
        let (label, shown, rest) = rated_groups(rated_packages(&crawl.id, rated));
        return build(vec![
            Group { hot: true, ..group("rated", label, shown, true) },
            try_these,
            group("rated-rest", t("native.otherFiles"), rest, false),
            group("detected", t("native.everythingElse"), [detected, optional, buttons, posts, other].concat(), false),
        ]);
    }

    if !detected.iter().any(|n| n.best || n.children.iter().any(|c| c.best)) {
        // On a tie the first one wins, as the engine ordered them.
        let top = detected.iter_mut().chain(buttons.iter_mut()).rev().max_by_key(|n| n.score());
        if let Some(top) = top.filter(|n| n.score() >= PROMISING) {
            Arc::make_mut(top).best = true;
        }
    }
    let found = !detected.is_empty();
    let any_button = !buttons.is_empty();
    let more_buttons = if found { buttons.clone() } else { buttons.split_off(buttons.len().min(5)) };
    let primary = if found { detected } else { buttons };
    let top = primary.iter().map(|n| n.score()).max().unwrap_or(0);
    let promising = found || top >= PROMISING;
    let confident = !try_these.items.is_empty() || found || top >= RECOMMEND;
    let heading = match () {
        _ if found => t("native.detectedDownloads"),
        _ if top >= RECOMMEND => t("native.mostPromising"),
        _ => t("native.noConfidentSteps"),
    };
    let surfaced = if confident || !posts.is_empty() { vec![] } else { surface(&other, primary.is_empty(), &site) };
    let taken: HashSet<String> = surfaced.iter().map(|n| n.id.clone()).collect();
    other.retain(|n| !taken.contains(&n.id));
    let mut surfaced = surfaced;
    surfaced.iter_mut().for_each(|n| Arc::make_mut(n).low = false);
    let post_heading = if found || any_button { t("native.pagesOnSite") } else { t("native.pagesOnSiteOpen") };
    build(vec![
        try_these,
        Group { hot: promising, low: false, ..group("detected", heading, primary, promising || !confident) },
        group("fallback", t("native.noConfidentLinks"), surfaced, true),
        group("optional", t("native.optionalPacks"), optional, false),
        group("buttons", t("native.possibleButtons"), more_buttons, false),
        Group { low: promising, ..group("posts", post_heading, posts, !promising) },
        group("other", t("native.otherLinks"), other, false),
    ])
}

pub fn crawl_node(crawl: &Crawl, facts: &Facts) -> Node {
    let host = host_of(&crawl.url);
    let page = crawl.page.as_deref();
    let meta = page.map(|p| {
        let mut facts = vec![plural(p.total_elements, "link")];
        if p.ads_stripped > 0 {
            facts.push(fill("native.adsRemoved", &[("count", &p.ads_stripped.to_string())]));
        }
        if p.used_headless {
            facts.push(t("native.openedInBrowser").into());
        }
        if p.has_countdown_timer {
            facts.push(t("native.hasCountdown").into());
        }
        facts.join(" · ")
    });
    let working = t(if crawl.headless { "native.openingInBrowser" } else { "native.exploring" });
    let label = page.map(|p| p.title.clone()).filter(|t| !t.is_empty()).unwrap_or_else(|| if host.is_empty() { crawl.url.clone() } else { host.clone() });
    let empty = page.is_some_and(|p| p.gated || p.elements.is_empty());
    Node {
        sub: short_url(&crawl.url),
        url: crawl.url.clone(),
        host,
        via: "Explored",
        meta: meta.unwrap_or_default(),
        busy: crawl.loading.then(|| facts.progress.get(&crawl.id).cloned().unwrap_or_else(|| working.into())),
        tag: crawl.error.clone().map(|e| (Tone::Danger, e)),
        stuck: !crawl.loading && page.is_none_or(|p| p.gate_type != "login_gate") && (crawl.error.is_some() || empty),
        children: crawl_children(crawl, facts),
        ..Node::new(format!("crawl:{}", crawl.id), NodeType::Source, label, Origin::Crawl(crawl.id.clone()))
    }
}
