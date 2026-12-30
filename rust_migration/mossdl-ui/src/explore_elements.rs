//! One link or button of an explored page as a row, with what following it found.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

use crate::explore_node::*;
use crate::i18n::{fill, in_sentence, t};

/// Everything the engine told Explore. The tree is derived from it.
#[derive(Default)]
pub struct Facts {
    pub crawls: Vec<Crawl>,
    pub followed: HashMap<String, Arc<Followed>>,
    pub follow_errors: HashMap<String, String>,
    /// Rows with a follow request running.
    pub following: HashSet<String>,
    /// What the engine is doing, by row or crawl id.
    pub progress: HashMap<String, String>,
    /// Rows checked and found to lead nowhere, with the reason.
    pub ended: HashMap<String, String>,
    pub details: BTreeMap<String, Details>,
    pub batches: Vec<Batch>,
    pub entries: Vec<Entry>,
}

/// Ends the id of the file shown under a link once a plugin named it.
pub const NAMED_FILE: &str = "/file";

fn or<'a>(first: &'a str, second: &'a str) -> &'a str {
    if first.is_empty() { second } else { first }
}

/// The engine's score once the host confirmed a file named after this page.
pub fn confirmed_score(el: &Element, crawl: &Crawl, facts: &Facts) -> Option<f64> {
    facts.details.get(&el.target_url)?.scores.get(crawl.page_url()).copied()
}

fn gate_text(gate_type: &str) -> &'static str {
    match gate_type {
        "login_gate" => t("errors.failure.login.title"),
        "captcha_gate" => "CAPTCHA",
        "verification_gate" => t("native.gateBrowserCheck"),
        "monetized_ad_gate" => t("native.gateAd"),
        "countdown_gate" => t("native.gateCountdown"),
        _ => t("native.gateStep"),
    }
}

/// A gate is a fact about the way to the file, so it is a tag and never changes the chance.
fn rated_tag(el: &Element, pick: Option<&Pick>) -> Option<(Tone, String)> {
    el.chance?;
    if let Some(gate) = pick.and_then(|p| p.gates.iter().find(|g| g.page_url == el.found_on)) {
        return Some((Tone::Warn, gate_text(&gate.gate_type).into()));
    }
    el.supported_site.then(|| (Tone::Info, t("native.supportedSite").into()))
}

pub fn element_node(el: &Arc<Element>, crawl: &Crawl, facts: &Facts) -> Node {
    let id = format!("m:{}:{}", crawl.id, el.id);
    let origin = Origin::Matrix { element: el.clone(), crawl: crawl.id.clone() };
    let result = facts.followed.get(&id);
    let url = or(result.map_or("", |r| &r.final_url), or(&el.source_url, &el.target_url)).to_string();
    let is_link = el.tag == "a" && is_http(&el.target_url);
    let row = if is_link { NodeType::Link } else { NodeType::Button };
    let direct = result.is_some_and(|r| !r.direct_url.is_empty());
    // A mirror behind the page's own address goes to the host the page names for it.
    let via_page = !el.mirrors.is_empty() && el.mirror_host.contains('.') && !direct && site_of(&url) == site_of(crawl.page_url());
    let own_host = host_of(&url);
    let host = if via_page { el.mirror_host.clone() } else { or(&own_host, &el.host).to_string() };
    let score = el.chance.map(|c| c * 100.0).or(confirmed_score(el, crawl, facts)).unwrap_or(el.score);
    let text_or_url = |url: &str| if el.text.is_empty() { short_url(url) } else { el.text.clone() };
    let base = |row: NodeType, label: String| Node {
        url: url.clone(),
        host: host.clone(),
        score: Some(score.round() as i64),
        size_text: el.size_hint.clone(),
        chance: el.chance,
        reasons: el.chance_reasons.clone(),
        ..Node::new(id.clone(), row, label, origin.clone())
    };
    let busy = facts.following.contains(&id).then(|| facts.progress.get(&id).cloned().unwrap_or_else(|| t("native.following").into()));
    let pick = crawl.page.as_ref().and_then(|p| p.pick.as_ref());

    if let Some(result) = result {
        let shown = Node { sub: short_url(&el.target_url), busy, ..base(row, text_or_url(&el.target_url)) };
        if !result.parts.is_empty() {
            return with_parts(Node { url: el.target_url.clone(), host: el.host.clone(), ..shown }, el, &crawl.id, &result.parts);
        }
        return with_steps(shown, el, result, facts);
    }

    let heading = el.section_heading.trim();
    let with_heading = |label: &str, sub: String| match () {
        _ if heading.is_empty() || label.to_lowercase().contains(&heading.to_lowercase()) => sub,
        _ if sub.is_empty() => heading.to_string(),
        _ => format!("{heading} · {sub}"),
    };
    let post = el.method == "POST";
    let nameable = !post && el.media_options.is_null() && el.item_id.is_empty() && !el.is_multipart;
    if let Some(details) = facts.details.get(&el.target_url).filter(|_| nameable) {
        let label = text_or_url(&url);
        let sub = with_heading(&label, short_url(&url));
        if details.dead {
            let status = details.status.map(|s| s.to_string());
            let reason = if details.error.is_empty() { fill("native.fileNotFound", &[("status", status.as_deref().unwrap_or("404"))]) } else { details.error.clone() };
            let tag = status.map_or_else(|| t("native.deadLink").into(), |s| format!("{} ({s})", t("native.dead")));
            return Node { sub, low: true, stuck: true, terminal_reason: Some(reason), tag: Some((Tone::Danger, tag)), ..base(NodeType::Link, label) };
        }
        let several = details.files > 1;
        let file = Node {
            id: format!("{id}{NAMED_FILE}"),
            url: el.target_url.clone(),
            size: details.size,
            size_text: if details.size.is_none() { el.size_hint.clone() } else { String::new() },
            kind: if several { "other".into() } else { display_kind(or(&details.kind, &el.file_kind)) },
            ext: if several { String::new() } else { extension_of(&details.name) },
            sub: if several { plural(details.files as usize, "file") } else { String::new() },
            ..base(NodeType::File, details.name.clone())
        };
        return Node { sub, children: vec![Arc::new(file)], open_by_default: true, busy, tag: rated_tag(el, pick), ..base(NodeType::Link, label) };
    }

    let kind = display_kind(&el.file_kind);
    if !post && kind != "other" && is_http(&url) {
        let leaf = leaf_name(&url);
        let name = or(&el.filename_hint, &leaf);
        let label = if name.is_empty() { text_or_url(&url) } else { name.to_string() };
        return Node {
            sub: with_heading(&label, String::new()),
            kind,
            ext: extension_of(&label),
            busy,
            link_text: name.is_empty() && el.media_options.is_null() && el.item_id.is_empty(),
            tag: rated_tag(el, pick),
            ..base(NodeType::File, label)
        };
    }

    let ended = facts.ended.get(&id);
    let followable = ended.is_none() && el.followable.unwrap_or(true);
    let label = match (row, el.text.is_empty()) {
        (NodeType::Button, true) => format!("“{}”", t("shellExt.addUrlDownload")),
        (NodeType::Button, false) => format!("“{}”", el.text),
        _ => text_or_url(&url),
    };
    let sub = match row {
        NodeType::Button if post => format!("{} · {}", el.tag, t("native.formPost")),
        NodeType::Button => el.tag.clone(),
        _ if !el.mirrors.is_empty() && !el.is_multipart => format!("{} · {}", short_url(&url), plural(el.mirrors.len(), "mirror")),
        _ => short_url(&url),
    };
    let failed = facts.follow_errors.contains_key(&id);
    let tag = match () {
        _ if ended.is_some() => Some((Tone::Muted, t("native.tagFinal").into())),
        _ if failed => Some((Tone::Danger, t("native.tagFailed").into())),
        _ if el.is_shortlink => Some((Tone::Info, in_sentence(t("native.shortlink")))),
        _ => None,
    };
    let no_more = || el.unfollowable_reason.clone().unwrap_or_else(|| t("native.noLinksToFollow").into());
    Node {
        sub: with_heading(&label, sub),
        followable,
        terminal_reason: ended.cloned().or_else(|| (!followable).then(no_more)),
        stuck: ended.is_some() || failed,
        busy,
        tag,
        ..base(row, label)
    }
}

/// A followed row with the steps it took and where it ended.
fn with_steps(row: Node, el: &Arc<Element>, result: &Followed, facts: &Facts) -> Node {
    let target = or(&result.direct_url, &result.final_url).to_string();
    let last = result.hops.last();
    let last_is_target = last.is_some_and(|h| !h.captcha_encountered && h.error.is_empty() && !target.is_empty() && h.output_url == target);
    let shown = &result.hops[..result.hops.len() - usize::from(last_is_target)];
    let mut children: Vec<Arc<Node>> = shown
        .iter()
        .enumerate()
        .map(|(i, hop)| {
            let tag = match () {
                _ if hop.captcha_encountered => Some((Tone::Warn, in_sentence(t("routesExt.colCaptcha")))),
                _ if !hop.error.is_empty() => Some((Tone::Danger, hop.error.clone())),
                _ => None,
            };
            let step = Node::new(format!("{}/hop:{i}", row.id), NodeType::Step, short_url(or(&hop.output_url, &hop.input_url)), Origin::None);
            Arc::new(Node { url: hop.output_url.clone(), host: host_of(&hop.output_url), sub: hop.strategy.replace('_', " "), tag, ..step })
        })
        .collect();
    let stopped = !result.error.is_empty() && result.direct_url.is_empty();
    let leaf = leaf_name(&result.direct_url);
    let name = match () {
        _ if stopped || result.captcha => "",
        _ if !result.filename.is_empty() => &result.filename,
        _ if result.direct_url.is_empty() => "",
        _ => or(&leaf, t("shellExt.addUrlDownload")),
    };
    let final_id = format!("{}/final", row.id);
    let ended = facts.ended.get(&final_id).cloned();
    let found = !name.is_empty();
    children.push(Arc::new(Node {
        id: final_id,
        kind_of_row: if found { NodeType::File } else { NodeType::Link },
        label: if found { name.to_string() } else { short_url(&result.final_url) },
        url: target,
        sub: last.filter(|_| last_is_target).map(|h| h.strategy.replace('_', " ")).unwrap_or_default(),
        kind: if found { display_kind(&el.file_kind) } else { String::new() },
        ext: extension_of(name),
        followable: !found && ended.is_none() && is_http(&result.final_url),
        link_text: found && result.filename.is_empty() && leaf.is_empty(),
        stuck: ended.is_some(),
        tag: ended.is_some().then(|| (Tone::Muted, t("native.tagFinal").into())),
        terminal_reason: ended,
        busy: None,
        ..row.clone()
    }));
    let tag = match () {
        _ if result.captcha => (Tone::Warn, t("native.captchaInBrowser").into()),
        _ if stopped => (Tone::Danger, result.error.clone()),
        _ => (Tone::Ok, plural(result.hops.len(), "step")),
    };
    Node { children, stuck: result.captcha || stopped, tag: Some(tag), ..row }
}

/// Several links behind one button are the parts of one file only when the engine says so.
pub fn is_package(parts: &[Arc<Element>]) -> bool {
    parts.len() > 1 && parts.iter().all(|p| p.is_multipart)
}

/// Rows for the links found behind a button. They keep its page, for the referrer and passwords.
pub fn part_rows(button: &str, found_on: &str, crawl: &str, parts: &[Arc<Element>], score: Option<i64>) -> Vec<Arc<Node>> {
    let row = |(i, part): (usize, &Arc<Element>)| {
        let named = !part.filename_hint.is_empty();
        let label = if named { part.filename_hint.clone() } else { short_url(&part.target_url) };
        let element = Arc::new(Element { found_on: found_on.into(), ..(**part).clone() });
        let kind = if named { NodeType::File } else { NodeType::Link };
        Arc::new(Node {
            url: part.target_url.clone(),
            host: part.host.clone(),
            score,
            size_text: part.size_hint.clone(),
            kind: if named { display_kind(&part.file_kind) } else { String::new() },
            ext: extension_of(&part.filename_hint),
            followable: !named,
            ..Node::new(format!("{button}/part:{}", i + 1), kind, label, Origin::Matrix { element, crawl: crawl.into() })
        })
    };
    parts.iter().enumerate().map(row).collect()
}

fn with_parts(button: Node, el: &Element, crawl: &str, parts: &[Arc<Element>]) -> Node {
    let rows = part_rows(&button.id, &el.found_on, crawl, parts, button.score);
    let package = is_package(parts);
    let count = if package { plural(rows.len(), "part") } else { fill("native.separateLinks", &[("count", &rows.len().to_string())]) };
    let children = if package {
        let name = or(&parts[0].package_name, &rows[0].label).to_string();
        vec![Arc::new(Node {
            sub: count.clone(),
            host: rows[0].host.clone(),
            kind: "archives".into(),
            score: button.score,
            open_by_default: true,
            children: rows,
            ..Node::new(format!("{}/parts", button.id), NodeType::Folder, name, Origin::None)
        })]
    } else {
        rows
    };
    Node { children, busy: None, open_by_default: true, tag: Some((Tone::Ok, count)), ..button }
}
