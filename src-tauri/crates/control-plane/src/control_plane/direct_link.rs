//! Downloads whose address a plugin has to find first.
//!
//! The list keeps the page's address. The file's own address, its cookies and browser name stay in memory: they
//! are secrets, and they expire. They are found again when the site refuses them. Whatever cannot be done here
//! goes to the Python engine, which can also show a CAPTCHA to the user or wait out a site's limit.
use super::{direct_names as names, intake::browser_hooks, observe, vpn_watch::{ended, Stop}, ResolvedRoute};
use crate::control_plane::{dev_log::DevLogSink, direct_url::DirectProbeMeta, plugin_intake, store::RustTaskStore};
use mossdl_plugins::BrowserHooks;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::sync::{mpsc, Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

/// File servers' links often end after minutes; an older one is not worth a try.
const FRESH: Duration = Duration::from_secs(600);
/// A countdown of two minutes and a check, with room to spare.
pub(crate) const FIND_LIMIT: Duration = Duration::from_secs(240);
/// New addresses for one start of a download. Only one that brought data earns another.
pub(crate) const MOST_FINDS: usize = 4;

#[derive(Clone, Default)]
pub(in crate::control_plane) struct FoundLink {
    pub provider: String,
    pub url: String,
    pub filename: String,
    pub size: Option<u64>,
    pub accept_ranges: bool,
    pub headers: BTreeMap<String, String>,
}

pub(in crate::control_plane) enum NoLink {
    /// Python may still manage.
    Engine(String),
    /// It would not help either: the file is gone, or its server refuses it.
    Failed(String),
    /// The user paused or cancelled.
    Stopped(String),
}

pub(in crate::control_plane) struct FindRequest {
    pub url: String,
    pub task_id: Option<String>,
    pub proxy: Option<String>,
    pub route_key: String,
    pub hooks: BrowserHooks,
}

pub(in crate::control_plane) type Finder = Arc<dyn Fn(FindRequest) -> Result<FoundLink, NoLink> + Send + Sync>;

/// Addresses found and not refused yet, by page and route: an address works only from where it was asked for.
#[derive(Default)]
pub(in crate::control_plane) struct Links(Mutex<HashMap<(String, String), (Instant, FoundLink)>>);

impl Links {
    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<(String, String), (Instant, FoundLink)>> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn put(&self, page: &str, route: &str, link: FoundLink) {
        let mut links = self.lock();
        links.retain(|_, (at, _)| at.elapsed() < FRESH);
        links.insert((page.to_owned(), route.to_owned()), (Instant::now(), link));
    }

    pub fn get(&self, page: &str, route: &str) -> Option<FoundLink> {
        self.lock().get(&(page.to_owned(), route.to_owned())).filter(|(at, _)| at.elapsed() < FRESH).map(|(_, link)| link.clone())
    }

    fn drop_link(&self, page: &str, route: &str) {
        self.lock().remove(&(page.to_owned(), route.to_owned()));
    }
}

/// Whether the transfer can fetch this as it is, under this name.
pub(in crate::control_plane) fn usable(link: &FoundLink) -> Result<(), String> {
    let web = url::Url::parse(&link.url).is_ok_and(|u| matches!(u.scheme(), "http" | "https") && u.username().is_empty());
    if !web {
        return Err("the link is no web address".into());
    }
    if names::is_playlist(&link.filename) || names::is_playlist(link.url.split(['?', '#']).next().unwrap_or_default()) {
        return Err("the link is a list of media pieces".into());
    }
    if names::is_volume(&link.filename) {
        return Err("the file is one part of a set".into());
    }
    if !names::safe(&link.filename) {
        return Err(format!("the name cannot be used: {:?}", link.filename));
    }
    Ok(())
}

/// The address no longer works, as opposed to a network or disk fault. transfer-core writes "HTTP:404:0.000",
/// "THROTTLED:403:0.000" or "HTTP 410", and names HTML when a page came instead of the file.
pub(crate) fn refused(error: &str) -> bool {
    static REFUSED: OnceLock<Regex> = OnceLock::new();
    REFUSED.get_or_init(|| Regex::new(r"(?i)\b(?:http|status|throttled)\W{1,2}(?:401|403|404|410)\b|html").expect("refusal pattern")).is_match(error)
}

/// Shows in the list how far the browser got while it opens a download's page.
pub(crate) fn show_steps(store: &Arc<RustTaskStore>, id: &str, attempt: i64) -> Box<dyn Fn(&str, &Value) + Send + Sync> {
    let (store, id, engine) = (Arc::clone(store), id.to_owned(), Mutex::new(String::from("Clearcote")));
    Box::new(move |step, details| {
        let mut engine = engine.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(name) = details["engine"].as_str() {
            *engine = if name == "clearcote" { "Clearcote" } else { "Chrome" }.to_owned();
        }
        let (stage, detail) = match details["countdown_seconds"].as_u64() {
            Some(left) => ("hoster_wait_timer", json!({ "countdown_seconds": left })),
            None => ("captcha_solving", json!({ "solver_step": step, "solver_engine": *engine })),
        };
        if let Err(e) = store.link_stage(&id, attempt, stage, &detail) {
            eprintln!("[DIRECT_LINK_STAGE] task={id} {step}: {e}");
        }
    })
}

pub(super) struct LinkRun {
    pub task: Value,
    pub attempt: i64,
    pub route: ResolvedRoute,
    pub up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
    pub store: Arc<RustTaskStore>,
    pub log: Option<Arc<DevLogSink>>,
    pub links: Arc<Links>,
    pub finder: Finder,
    pub stop: Arc<Stop>,
}

/// The name the user asked for, when it has the ending the site gives the file; else the site's name.
pub(crate) fn wanted_name(asked: Option<&str>, site: &str) -> String {
    let ending = |name: &str| name.rsplit_once('.').map(|(_, end)| end.to_ascii_lowercase());
    asked.filter(|name| names::safe(name) && ending(name).is_some() && ending(name) == ending(site)).unwrap_or(site).to_owned()
}

impl LinkRun {
    fn page(&self) -> &str {
        self.task["source_url"].as_str().unwrap_or_default()
    }

    fn id(&self) -> &str {
        self.task["id"].as_str().unwrap_or_default()
    }

    pub fn record(&self, level: &str, message: &str, context: Value) {
        if let Some(sink) = &self.log {
            sink.record(level, "control_plane", "direct:link", message, None, Some(self.id().to_owned()), None, Some(context), None);
        }
    }

    fn asked(&self) -> Option<String> {
        self.stop.asked.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// The address to use, and whether it was found just now.
    pub fn link(&self) -> Result<(FoundLink, bool), NoLink> {
        match self.links.get(self.page(), &self.route.profile_id) {
            Some(link) => Ok((link, false)),
            None => self.find().map(|link| (link, true)),
        }
    }

    fn find(&self) -> Result<FoundLink, NoLink> {
        self.links.drop_link(self.page(), &self.route.profile_id);
        if let Some(why) = self.store.plugin_needs_engine(self.task["provider"].as_str().unwrap_or_default()).map_err(NoLink::Failed)? {
            return Err(NoLink::Engine(why.into()));
        }
        self.store.link_stage(self.id(), self.attempt, "resolving_metadata", &json!({})).map_err(NoLink::Failed)?;
        let show = show_steps(&self.store, self.id(), self.attempt);
        let mut hooks = browser_hooks(&self.route, &self.up, self.log.clone(), Some(show));
        hooks.limit = Some(FIND_LIMIT);
        hooks.cancel = self.stop.browser.clone();
        let request = FindRequest {
            url: self.page().to_owned(),
            task_id: Some(self.id().to_owned()),
            proxy: self.route.proxy_url.clone(),
            route_key: self.route.profile_id.clone(),
            hooks,
        };
        // A plugin in the middle of a web request cannot be interrupted, so a pause does not wait for it.
        let (tx, rx) = mpsc::channel();
        let finder = Arc::clone(&self.finder);
        std::thread::spawn(move || {
            let _ = tx.send(finder(request)); // Nobody listens any more after a pause.
        });
        let found = loop {
            if let Some(method) = self.asked() {
                return Err(NoLink::Stopped(method));
            }
            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(found) => break found,
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(mpsc::RecvTimeoutError::Disconnected) => break Err(NoLink::Engine("the plugin stopped unexpectedly".into())),
            }
        }?;
        usable(&found).map_err(NoLink::Engine)?;
        self.links.put(self.page(), &self.route.profile_id, found.clone());
        Ok(found)
    }

    /// What the file is called here: as it was the first time, as the user asked, or as the site says.
    pub fn file_name(&self, link: &FoundLink) -> String {
        if let Some(known) = self.task["resolved"][0]["relative_path"].as_str().filter(|name| !name.is_empty()) {
            return known.to_owned();
        }
        wanted_name(self.task["display_name"].as_str(), &link.filename)
    }

    /// Fix name and size in the list. A name that is taken goes to the engine, which knows the user's rule for that.
    pub fn settle(&self, link: &FoundLink) -> Result<(DirectProbeMeta, PathBuf), NoLink> {
        let dir = PathBuf::from(self.task["destination"].as_str().unwrap_or_default());
        let filename = self.file_name(link);
        let first = self.task["resolved"][0]["relative_path"].as_str().is_none_or(str::is_empty);
        let taken = |suffix: &str| dir.join(format!("{filename}{suffix}")).symlink_metadata().is_ok();
        if taken("") || (first && (taken(".part") || taken(".part.ranges.json"))) {
            return Err(NoLink::Engine("a file with this name exists".into()));
        }
        let meta = DirectProbeMeta {
            final_url: link.url.clone(),
            filename,
            size: link.size.or_else(|| self.task["size"].as_u64()),
            accept_ranges: link.accept_ranges,
            content_type: None,
        };
        match self.store.link_found(self.id(), self.attempt, &link.provider, &meta) {
            Ok(true) => Ok((meta, dir)),
            Ok(false) => Err(NoLink::Engine("another download has this name".into())),
            Err(e) => Err(NoLink::Failed(e)),
        }
    }

    /// Send the download unless a pause or cancel came first. Those hold the same lock, so none is missed.
    pub fn send(&self, params: &Value, request: &dyn Fn(Value) -> Result<mpsc::Receiver<Value>, String>) -> Result<mpsc::Receiver<Value>, NoLink> {
        let asked = self.stop.asked.lock().unwrap_or_else(|e| e.into_inner());
        match asked.as_deref() {
            Some(method) => Err(NoLink::Stopped(method.to_owned())),
            None => request(params.clone()).map_err(NoLink::Failed),
        }
    }

    /// Follow the transfer to its end, finding a new address when the site refuses the one it has.
    pub fn follow(
        &self, ctx: &observe::Observer<'_>, first: mpsc::Receiver<Value>, mut params: Value, mut just_found: bool,
        request: &dyn Fn(Value) -> Result<mpsc::Receiver<Value>, String>,
    ) -> Result<&'static str, NoLink> {
        let (mut finds, mut had, mut problem) = (0, self.task["completed_bytes"].as_u64().unwrap_or(0), None);
        let mut again = |error: &str, bytes: u64| {
            if !refused(error) {
                return None;
            }
            self.links.drop_link(self.page(), &self.route.profile_id);
            if finds >= MOST_FINDS || (just_found && bytes <= had) {
                self.record("WARN", "[DIRECT_LINK_REFUSED] The site refuses its own link", json!({ "error": error, "finds": finds }));
                problem = Some(NoLink::Engine(format!("the site refuses its own link: {error}")));
                return Some(ended("PAUSED"));
            }
            self.record("INFO", "[DIRECT_LINK_EXPIRED] Finding a new link", json!({ "error": error, "bytes": bytes }));
            (finds, had, just_found) = (finds + 1, bytes, true);
            let next = self.find().and_then(|link| {
                params["url"] = json!(link.url);
                params["headers"] = json!(link.headers);
                self.store.link_ready(self.id(), self.attempt).map_err(NoLink::Failed)?;
                self.send(&params, request)
            });
            Some(next.unwrap_or_else(|why| {
                let code = if matches!(&why, NoLink::Stopped(method) if method == "cancel") { "CANCELED" } else { "PAUSED" };
                problem = Some(why);
                ended(code)
            }))
        };
        let state = observe::observe(ctx, first, &mut again).map_err(NoLink::Failed)?;
        // While the engine takes over or the failure is written, the row already says "paused".
        match problem {
            Some(NoLink::Stopped(_)) | None => Ok(state),
            Some(why) => Err(why),
        }
    }
}

/// The finder the app uses.
pub(super) fn plugins() -> Finder {
    Arc::new(plugin_intake::find_link)
}
