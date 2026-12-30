//! What the Add window knows: the engine's answer for each link and what would be added. No drawing.

use std::collections::HashSet;

use gpui_kit::component::input::{InputState, TextareaState};
use gpui_kit::{Entity, Subscription};
use serde_json::{json, Map, Value};

use mossdl_ui_model::packages::archive_part;

use crate::add_links::destination;
use crate::add_tree::Tree;
use crate::captures::Captured;
use crate::explore_requests::ArchiveSettings;
use crate::explore_url::{host_of, leaf_name};
use crate::i18n::{fill, t};
use crate::media_state::MediaUi;

/// The engine's answer to `intake_analyze`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Found {
    pub url: String,
    /// "hoster", "folder", "file", "page", "shortlink", "unsupported" or "unknown".
    pub kind: String,
    pub provider: String,
    pub provider_name: String,
    pub audio: bool,
    pub message: String,
    pub redirected_from: String,
    /// The short link this came from, and how many steps it took.
    pub unwrapped: Option<(String, u64)>,
    pub name: String,
    pub size: Option<u64>,
    pub mime: String,
    /// For a web page: address, title and the file name it would be saved as.
    pub page: Option<(String, String, String)>,
}

impl Found {
    pub fn read(asked: &str, answer: &Value) -> Self {
        let text = |v: &Value| v.as_str().unwrap_or_default().to_string();
        let url = text(&answer["url"]);
        let page = &answer["page"];
        let short = &answer["via_shortlink"];
        Self {
            url: if url.is_empty() { asked.to_string() } else { url },
            kind: text(&answer["kind"]),
            provider: text(&answer["provider_id"]),
            provider_name: text(&answer["provider_name"]),
            audio: answer["media_kind"] == "audio",
            message: text(&answer["message"]),
            redirected_from: text(&answer["redirected_from"]),
            unwrapped: short.is_object().then(|| (text(&short["url"]), short["hops"].as_u64().unwrap_or(1))),
            name: text(&answer["file"]["name"]),
            size: answer["file"]["size"].as_u64().filter(|n| *n > 0),
            mime: text(&answer["file"]["mime"]),
            page: page.is_object().then(|| (text(&page["url"]), text(&page["title"]), text(&page["save_as"]))),
        }
    }

    pub fn is_media(&self) -> bool {
        self.provider == "media"
    }

    pub fn file_name(&self) -> String {
        if self.name.is_empty() { leaf_name(&self.url) } else { self.name.clone() }
    }

    /// Where Explore would look: the page, or a site that did not answer the check.
    pub fn explore_target(&self) -> Option<&str> {
        match (&self.page, self.kind.as_str()) {
            (Some((url, ..)), _) => Some(url),
            (None, "shortlink" | "unknown") => Some(&self.url),
            _ => None,
        }
    }

    /// A page to look at rather than a file, so Explore is the main button.
    pub fn is_page(&self) -> bool {
        self.explore_target().is_some() && (self.kind == "page" || (self.kind == "unknown" && leaf_name(&self.url).is_empty()))
    }

    pub fn kind_label(&self) -> String {
        match self.kind.as_str() {
            "hoster" if !self.provider_name.is_empty() => fill("shellExt.addUrlHosterLink", &[("provider", &self.provider_name)]),
            "hoster" => fill("shellExt.addUrlHosterLink", &[("provider", &host_of(&self.url))]),
            "folder" => t("shellExt.toolbarFolder").into(),
            "file" => t("native.directFile").into(),
            "page" => t("native.webPage").into(),
            "shortlink" => t("native.shortlink").into(),
            "unsupported" => t("errors.failure.unsupported.title").into(),
            _ => t("native.uncheckedLink").into(),
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Answer {
    Waiting,
    Found(Box<Found>),
    Failed(String),
}

#[derive(Clone, Debug)]
pub struct Entry {
    pub url: String,
    pub answer: Answer,
}

impl Entry {
    pub fn found(&self) -> Option<&Found> {
        match &self.answer {
            Answer::Found(found) => Some(found),
            _ => None,
        }
    }

    /// Part of a list of links that can be downloaded as it is.
    pub fn addable(&self) -> bool {
        self.found().is_some_and(|f| !matches!(f.kind.as_str(), "unsupported" | "page"))
    }

    pub fn name(&self) -> String {
        let name = self.found().map_or_else(|| leaf_name(&self.url), Found::file_name);
        if name.is_empty() { self.url.clone() } else { name }
    }
}

/// The album or playlist a file belongs to.
#[derive(Clone, Debug, PartialEq)]
pub struct Package {
    pub name: String,
    pub number: u64,
    pub count: u64,
    pub subtype: &'static str,
}

/// One `add_task`.
#[derive(Clone, Debug, PartialEq)]
pub struct Planned {
    /// The pasted link, to put it back in the box when it could not be added.
    pub pasted: String,
    pub url: String,
    pub name: Option<String>,
    pub items: Option<Vec<String>>,
    pub extract: bool,
    pub page: Option<String>,
    pub media: Option<Value>,
    pub package: Option<Package>,
    /// Set when the browser extension sent the link.
    pub captured: Option<Captured>,
}

impl Planned {
    pub fn plain(url: &str, archive: ArchiveSettings) -> Self {
        Self { pasted: url.into(), url: url.into(), name: None, items: None, extract: archive.extract, page: None, media: None, package: None, captured: None }
    }

    pub fn params(&self, folder: &str, archive: ArchiveSettings, again: bool) -> Value {
        let mut map = Map::new();
        let mut put = |key: &str, value: Value| map.insert(key.into(), value);
        put("url", json!(self.url));
        put("destination", json!(destination(folder, self.name.as_deref().unwrap_or(&self.url), archive.subfolder)));
        put("auto_extract", json!(self.extract));
        put("package_subfolder", json!(archive.subfolder));
        put("delete_archives_after_extract", json!(archive.delete_after));
        // Anything below wakes Python, so a plain file does not send it.
        if let Some(name) = &self.name {
            put("display_name", json!(name));
        }
        if let Some(items) = &self.items {
            put("selected_item_ids", json!(items));
        }
        if let Some(page) = &self.page {
            put("browser_context", json!({ "page_url": page }));
        }
        if let Some(media) = &self.media {
            put("media_options", media.clone());
        }
        if let Some(package) = &self.package {
            put("package_name", json!(package.name));
            put("package_kind", json!("collection"));
            put("package_part_number", json!(package.number));
            put("package_part_count", json!(package.count));
            put("collection_subtype", json!(package.subtype));
        }
        if again {
            put("add_anyway", json!(true));
        }
        if let Some(captured) = &self.captured {
            captured.put_into(&mut map);
        }
        Value::Object(map)
    }
}

pub struct Inputs {
    pub links: Entity<TextareaState>,
    pub name: Entity<InputState>,
    pub folder: Entity<InputState>,
    pub _events: Vec<Subscription>,
}

#[derive(Default)]
pub struct AddUi {
    pub inputs: Option<Inputs>,
    pub entries: Vec<Entry>,
    /// Links taken out of a list.
    pub skipped: HashSet<String>,
    pub from_clipboard: bool,
    /// Changes with the links, so late answers for earlier ones are dropped.
    pub run: u64,
    /// The next entry to check, and whether the checks have begun.
    pub next: usize,
    pub started: bool,
    /// Enter was pressed before the checks were done.
    pub add_when_checked: bool,
    pub adding: bool,
    /// Links in the box that came from the browser extension.
    pub captured: Vec<Captured>,
    pub archive: Option<ArchiveSettings>,
    pub media: MediaUi,
    /// The files of a folder or playlist link; `None` until the engine has listed them.
    pub tree: Option<Result<Tree, String>>,
    /// The name MossDL put in the box; anything else was typed.
    pub offered_name: String,
}

impl AddUi {
    pub fn checking(&self) -> bool {
        self.entries.iter().any(|e| e.answer == Answer::Waiting) || (self.is_folder() && self.tree.is_none())
    }

    pub fn single(&self) -> Option<&Entry> {
        (self.entries.len() == 1).then(|| &self.entries[0])
    }

    pub fn found(&self) -> Option<&Found> {
        self.single().and_then(Entry::found)
    }

    pub fn is_folder(&self) -> bool {
        self.found().is_some_and(|f| f.kind == "folder")
    }

    /// The site has nothing but audio, so there is no video to choose.
    pub fn only_audio(&self) -> bool {
        let looked = self.media.looked.as_ref().and_then(|looked| looked.inspection.as_ref());
        looked.is_some_and(|i| i.audio) || self.found().is_some_and(|f| f.audio)
    }

    pub fn has_parts(&self) -> bool {
        self.entries.iter().any(|e| archive_part(&e.name()).is_some())
    }

    /// Nothing about the links needs a look, so an early Enter may add them.
    pub fn nothing_to_decide(&self) -> bool {
        self.entries.iter().all(|e| e.addable() && e.found().is_some_and(|f| !f.is_page() && (f.message.is_empty() || f.kind != "unknown")))
            && !matches!(self.tree, Some(Err(_)))
    }

    fn captured_as(&self, url: &str) -> Option<Captured> {
        self.captured.iter().find(|c| c.url == url).cloned()
    }

    /// What Download adds. `typed` is the name in the box, `media` the video choices.
    pub fn plan(&self, typed: &str, archive: ArchiveSettings, media: &Value) -> Vec<Planned> {
        let base = |entry: &Entry, found: &Found| Planned {
            pasted: entry.url.clone(),
            url: found.url.clone(),
            media: found.is_media().then(|| media.clone()),
            extract: archive.extract && !found.is_media(),
            captured: self.captured_as(&entry.url),
            ..Planned::plain(&found.url, archive)
        };
        let Some(entry) = self.single() else {
            let wanted = self.entries.iter().filter(|e| e.addable() && !self.skipped.contains(&e.url));
            return wanted.filter_map(|e| Some(base(e, e.found()?))).collect();
        };
        let found = match &entry.answer {
            Answer::Waiting => return Vec::new(),
            // A link that could not be checked can still be handed to the engine.
            Answer::Failed(_) => return vec![Planned { captured: self.captured_as(&entry.url), ..Planned::plain(&entry.url, archive) }],
            Answer::Found(found) => found,
        };
        let page = Some(found.url.clone()).filter(|_| found.kind != "file");
        match (found.kind.as_str(), &found.page) {
            ("unsupported", _) => Vec::new(),
            // The page itself, as HTML. Its links are Explore's job.
            ("page", Some((url, _, save_as))) => {
                let name = Some(save_as.clone()).filter(|n| !n.is_empty());
                vec![Planned { url: url.clone(), name, extract: false, page, ..base(entry, found) }]
            }
            ("page", None) => Vec::new(),
            ("folder", _) => {
                let items = self.tree.as_ref().and_then(|t| t.as_ref().ok()).filter(|t| !t.items.is_empty()).map(Tree::ticked_ids);
                if items.as_ref().is_some_and(Vec::is_empty) {
                    return Vec::new();
                }
                vec![Planned { items, page, ..base(entry, found) }]
            }
            _ => {
                let looked = self.media.looked.as_ref().and_then(|looked| looked.inspection.as_ref()).filter(|_| found.is_media());
                if let (Some(inspection), Some(Ok(tree))) = (looked, &self.tree) {
                    return inspection.plan(tree, typed, self.only_audio(), &Planned { page, ..base(entry, found) }, media);
                }
                // Only a typed name replaces the one the engine finds.
                let name = Some(typed.trim().to_string()).filter(|n| !n.is_empty() && *n != self.offered_name);
                vec![Planned { name, page, ..base(entry, found) }]
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{AddUi, Answer, Entry, Found};
    use crate::add_tree::Tree;
    use crate::explore_requests::ArchiveSettings;
    use serde_json::{json, Value};

    const ARCHIVE: ArchiveSettings = ArchiveSettings { extract: true, subfolder: true, delete_after: false };

    fn with(answers: &[(&str, Value)]) -> AddUi {
        let entries = answers.iter().map(|(url, answer)| Entry {
            url: url.to_string(),
            answer: match answer {
                Value::String(error) => Answer::Failed(error.clone()),
                answer => Answer::Found(Box::new(Found::read(url, answer))),
            },
        });
        AddUi { entries: entries.collect(), ..AddUi::default() }
    }

    #[test]
    fn a_plain_file_stays_with_the_native_engine() {
        let mut ui = with(&[("https://h.test/a.part1.rar", json!({ "kind": "file", "file": { "name": "a.part1.rar", "size": 5 } }))]);
        ui.offered_name = "a.part1.rar".into();
        let plan = ui.plan("a.part1.rar", ARCHIVE, &Value::Null);
        assert_eq!(plan[0].params("D:\\Files", ARCHIVE, false), json!({
            "url": "https://h.test/a.part1.rar", "destination": "D:\\Files\\a", "auto_extract": true,
            "package_subfolder": true, "delete_archives_after_extract": false }));
        assert_eq!(ui.plan("b.rar", ARCHIVE, &Value::Null)[0].name.as_deref(), Some("b.rar"));
    }

    #[test]
    fn a_page_is_saved_as_html_and_offered_to_explore() {
        let page = json!({ "url": "https://h.test/", "title": "Home", "save_as": "Home.html" });
        let ui = with(&[("https://h.test", json!({ "url": "https://h.test/", "kind": "page", "page": page }))]);
        let plan = ui.plan("", ARCHIVE, &Value::Null);
        assert_eq!((plan[0].name.as_deref(), plan[0].extract), (Some("Home.html"), false));
        assert!(ui.found().unwrap().is_page() && !ui.nothing_to_decide());
    }

    #[test]
    fn a_folder_sends_only_ticked_files() {
        let mut ui = with(&[("https://h.test/f", json!({ "kind": "folder", "provider_name": "Mega" }))]);
        assert!(ui.checking(), "the files are still being listed");
        let mut tree = Tree::from_items(&[json!({ "item_id": "a", "display_name": "a" }), json!({ "item_id": "b", "display_name": "b" })]);
        tree.toggle(&[0]);
        ui.tree = Some(Ok(tree.clone()));
        assert_eq!(ui.plan("", ARCHIVE, &Value::Null)[0].items, Some(vec!["b".to_string()]));
        tree.toggle(&[1]);
        ui.tree = Some(Ok(tree));
        assert!(ui.plan("", ARCHIVE, &Value::Null).is_empty());
        ui.tree = Some(Err("busy".into()));
        assert_eq!(ui.plan("", ARCHIVE, &Value::Null)[0].items, None, "without a list the engine takes everything");
    }

    #[test]
    fn a_list_leaves_out_pages_failures_and_unticked_links() {
        let mut ui = with(&[
            ("https://h.test/1.zip", json!({ "kind": "file" })),
            ("https://h.test/2.zip", json!({ "kind": "file" })),
            ("https://v.test/3", json!({ "kind": "hoster", "provider_id": "media" })),
            ("https://h.test/page", json!({ "kind": "page", "page": { "url": "https://h.test/page" } })),
            ("https://bad.test", json!({ "kind": "unsupported", "message": "No" })),
            ("https://down.test/x", json!("timed out")),
        ]);
        ui.skipped.insert("https://h.test/2.zip".into());
        let media = json!({ "mediaMode": "audio_only" });
        let plan = ui.plan("", ARCHIVE, &media);
        assert_eq!(plan.iter().map(|p| p.url.as_str()).collect::<Vec<_>>(), ["https://h.test/1.zip", "https://v.test/3"]);
        assert_eq!((&plan[0].media, &plan[1].media), (&None, &Some(media)));
    }

    #[test]
    fn an_unchecked_link_can_still_be_added() {
        let ui = with(&[("https://down.test/x", json!("timed out"))]);
        assert_eq!(ui.plan("", ARCHIVE, &Value::Null)[0].url, "https://down.test/x");
        assert!(!ui.nothing_to_decide());
    }
}
