//! What an archive holds, before or after it is downloaded. Only runs when the person asks.
//! Follows `engine/archive_preview.py`: small pieces, on the route a download would use, and nothing is kept.

use super::ask::{self, Refused};
use super::contents::{self, entries_of, report, trouble, Source, Trouble};
use super::ranges::{Budget, Remote, Way, Web};
use crate::wave1::url_cleanup::strip_tracking_params;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::Duration;
use url::Url;

const MAX_REQUESTS: usize = 80;
const TIME: Duration = Duration::from_secs(50);
const PER_REQUEST: Duration = Duration::from_secs(20);
const MAX_PARTS: usize = 200;
/// These hosts encrypt every byte of the file themselves.
const SCRAMBLED: &[&str] = &["mega", "transfer.it"];

pub(crate) struct Link {
    pub url: String,
    pub referrer: String,
}

/// The file behind a page.
pub(crate) struct Behind {
    pub url: String,
    pub headers: BTreeMap<String, String>,
}

pub(crate) enum NoFile {
    Engine(String),
    Failed(String),
}

/// What only the app around this knows.
pub(crate) trait Finder {
    /// The plugin a page belongs to.
    fn plugin(&self, url: &str) -> Option<String>;
    fn find(&self, url: &str, limit: Duration) -> Result<Behind, NoFile>;
    /// The person signed in on this site, and only the engine can send that sign-in.
    fn signed_in(&self, url: &str) -> Result<bool, String>;
}

enum Stop {
    Trouble(Trouble),
    Engine(String),
}

impl From<Trouble> for Stop {
    fn from(trouble: Trouble) -> Self {
        Self::Trouble(trouble)
    }
}

/// What a browser sends by default when a link on `page` opens `target`.
fn referer(page: &str, target: &Url) -> Option<String> {
    let page = Url::parse(page).ok().filter(|p| matches!(p.scheme(), "http" | "https") && p.has_host())?;
    if page.scheme() == "https" && target.scheme() == "http" {
        return None;
    }
    if page.origin() != target.origin() {
        return Some(format!("{}/", page.origin().ascii_serialization()));
    }
    let mut page = page;
    page.set_fragment(None);
    // Signing in through the address is refused for both.
    page.set_username("").and_then(|()| page.set_password(None)).ok()?;
    Some(page.into())
}

fn open<'a>(link: &Link, finder: &dyn Finder, web: &'a Web, budget: &'a Budget) -> Result<Remote<'a>, Stop> {
    let mut url = strip_tracking_params(link.url.trim());
    let mut headers = BTreeMap::new();
    let parsed = Url::parse(&url).ok().filter(|u| matches!(u.scheme(), "http" | "https"))
        .ok_or_else(|| trouble("unreachable", "only http and https links can be previewed"))?;
    let plugin = finder.plugin(&url);
    if plugin.as_deref().is_some_and(|name| SCRAMBLED.contains(&name)) {
        return Err(trouble("host_scrambles", "").into());
    }
    if finder.signed_in(&url).map_err(Stop::Engine)? {
        return Err(Stop::Engine("the person is signed in on this site".into()));
    }
    if plugin.is_some() {
        let behind = finder.find(&url, budget.left()).map_err(|e| match e {
            NoFile::Engine(why) => Stop::Engine(why),
            NoFile::Failed(why) => trouble("unreachable", why).into(),
        })?;
        (url, headers) = (behind.url, behind.headers);
    }
    let target = Url::parse(&url).unwrap_or(parsed);
    if let Some(sent) = referer(&link.referrer, &target).filter(|_| !headers.keys().any(|k| k.eq_ignore_ascii_case("referer"))) {
        headers.insert("Referer".into(), sent);
    }
    Ok(Remote::open(web, budget, url, headers, PER_REQUEST)?)
}

fn read(links: &[Link], finder: &dyn Finder, web: &Web, budget: &Budget, worker: &Path) -> Result<Value, Stop> {
    let first = open(&links[0], finder, web, budget)?;
    let magic = first.read_at(0, 32)?;
    if magic.starts_with(contents::RAR4) || magic.starts_with(contents::RAR5) {
        // Asking a file host for every part would use up its waits and limits, so only the first is read there.
        let direct = links.iter().all(|link| finder.plugin(&link.url).is_none());
        let rest = if direct { &links[1..] } else { &[] };
        let rest = rest.iter().map(|link| open(link, finder, web, budget)).collect::<Result<Vec<_>, _>>()?;
        let volumes: Vec<&dyn Source> = std::iter::once(&first as &dyn Source).chain(rest.iter().map(|r| r as &dyn Source)).collect();
        let (entries, complete) = contents::list_rar(&volumes)?;
        return Ok(report("rar", &entries, complete && (direct || links.len() == 1)));
    }
    let seven = magic.starts_with(contents::SEVEN_ZIP);
    if !seven && !magic.starts_with(b"PK") {
        return Err(trouble("not_archive", "").into());
    }
    // A split ZIP or 7z needs only its first and last part.
    let closing = match links {
        [.., last] if links.len() > 1 => Some(open(last, finder, web, budget)?),
        _ => None,
    };
    let last = closing.as_ref().unwrap_or(&first);
    Ok(if seven {
        report("7z", &contents::list_7z(&first, last, closing.is_none(), worker)?, true)
    } else {
        report("zip", &contents::list_zip(last)?, true)
    })
}

/// `Err` says why the engine has to do it. `log` gets every failure, which the person only sees as a sentence.
pub(crate) fn links(links: &[Link], finder: &dyn Finder, way: Way, worker: &Path, log: &dyn Fn(&str, &str, Value)) -> Result<Value, String> {
    let (web, budget) = (Web::new(way)?, Budget::new(MAX_REQUESTS, TIME));
    let mut answer = match read(links, finder, &web, &budget, worker) {
        Ok(found) => found,
        Err(Stop::Engine(why)) => return Err(why),
        Err(Stop::Trouble(why)) => {
            let host = Url::parse(&links[0].url).ok().and_then(|u| u.host_str().map(String::from));
            log("WARN", &format!("[ARCHIVE_PREVIEW_FAILED] {}", why.code), json!({ "host": host, "detail": why.detail, "requests": budget.requests.get() }));
            json!({ "error": why.code })
        }
    };
    answer["read_bytes"] = json!(budget.bytes.get());
    answer["parts"] = json!(links.len());
    log("INFO", "[ARCHIVE_PREVIEW]", json!({ "format": answer["format"], "files": answer["files"], "read_bytes": budget.bytes.get(), "requests": budget.requests.get() }));
    Ok(answer)
}

pub(crate) fn count_is_fine(links: usize) -> Result<(), String> {
    if links == 0 || links > MAX_PARTS {
        return Err(format!("a preview takes 1 to {MAX_PARTS} links"));
    }
    Ok(())
}

/// A finished download, or the parts of one in order, from the disk. None when its file is not there.
pub(crate) fn finished(tasks: &[Value], worker: &Path, log: &dyn Fn(&str, &str, Value)) -> Option<Value> {
    if tasks.iter().any(|t| t["state"] != "completed") {
        return None;
    }
    let folder = PathBuf::from(tasks[0]["destination"].as_str()?);
    // Some downloads store the full file path here.
    let path = if folder.is_file() { folder } else { folder.join(tasks[0]["display_name"].as_str()?) };
    if !path.is_file() {
        return None;
    }
    let mut answer = match ask::list(worker, &path, None) {
        Ok(listed) => report(listed["format"].as_str().unwrap_or_default(), &entries_of(&listed), true),
        Err(why) => {
            log("WARN", "[ARCHIVE_PREVIEW_FAILED] on disk", json!({ "task_id": tasks[0]["id"], "detail": why.to_string() }));
            json!({ "error": if matches!(why, Refused::Password { .. }) { "names_locked" } else { "unreadable" } })
        }
    };
    answer["read_bytes"] = json!(0);
    answer["parts"] = json!(tasks.len());
    Some(answer)
}
