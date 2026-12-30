//! Explore's list, file names and recent addresses, kept for the next start.

use std::path::{Path, PathBuf};

use gpui_kit::*;
use serde::{Deserialize, Serialize};

use crate::explore_node::*;
use crate::i18n::t;
use crate::shell_view::MossdlAppView;

const FILE: &str = "explore-session.json";
const MAX_CRAWLS: usize = 20;
const MAX_ELEMENTS: usize = 500;
const MAX_DETAILS: usize = 500;

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
struct Session {
    crawls: Vec<Crawl>,
    followed: Vec<(String, std::sync::Arc<Followed>)>,
    ended: Vec<(String, String)>,
    details: Vec<(String, Details)>,
    recent: Vec<String>,
}

fn write(path: &Path, session: &Session) -> Result<(), String> {
    let text = serde_json::to_string(session).map_err(|e| e.to_string())?;
    let draft = path.with_extension("json.tmp");
    std::fs::write(&draft, text).and_then(|()| std::fs::rename(&draft, path)).map_err(|e| e.to_string())
}

fn read(path: &Path) -> Result<Session, String> {
    match std::fs::read_to_string(path) {
        Ok(text) => serde_json::from_str(&text).map_err(|e| e.to_string()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Session::default()),
        Err(e) => Err(e.to_string()),
    }
}

fn kept(crawl: &Crawl) -> Crawl {
    let mut crawl = Crawl { loading: false, turn: 0, ..crawl.clone() };
    match &crawl.page {
        Some(page) if page.elements.len() > MAX_ELEMENTS => {
            let mut page = (**page).clone();
            page.elements.truncate(MAX_ELEMENTS);
            crawl.page = Some(page.into());
        }
        None if crawl.error.is_none() => crawl.error = Some(t("native.closedUnfinished").into()),
        _ => {}
    }
    crawl
}

impl MossdlAppView {
    fn explore_file(&self) -> Option<PathBuf> {
        self.explore_ui.data_dir.as_ref().map(|dir| dir.join(FILE))
    }

    pub(crate) fn save_explore(&mut self, cx: &mut Context<Self>) {
        let Some(path) = self.explore_file() else { return };
        let facts = &self.explore_ui.facts;
        let mut crawls: Vec<Crawl> = facts.crawls.iter().map(kept).collect();
        crawls.sort_by(|a, b| b.started_at.total_cmp(&a.started_at));
        crawls.truncate(MAX_CRAWLS);
        let session = Session {
            crawls,
            followed: facts.followed.iter().map(|(k, v)| (k.clone(), v.clone())).collect(),
            ended: facts.ended.iter().map(|(k, v)| (k.clone(), v.clone())).collect(),
            details: facts.details.iter().take(MAX_DETAILS).map(|(k, v)| (k.clone(), v.clone())).collect(),
            recent: self.explore_ui.recent.clone(),
        };
        self.work(cx, move |_| write(&path, &session), |_, answer, _| {
            if let Err(error) = answer {
                eprintln!("[mossdl-ui] explore: list not kept: {error}");
            }
        });
    }

    /// Reads the last list and keeps the next one in the same folder.
    pub fn keep_explore_in(&mut self, dir: PathBuf) {
        self.explore_ui.data_dir = Some(dir);
        let Some(path) = self.explore_file() else { return };
        let session = read(&path).unwrap_or_else(|error| {
            eprintln!("[mossdl-ui] explore: last list not readable: {error}");
            Session::default()
        });
        let facts = &mut self.explore_ui.facts;
        facts.crawls = session.crawls;
        facts.followed = session.followed.into_iter().collect();
        facts.ended = session.ended.into_iter().collect();
        facts.details = session.details.into_iter().collect();
        self.explore_ui.recent = session.recent;
        self.explore_ui.tree_changed();
    }
}

#[cfg(test)]
mod tests {
    use super::{kept, read, write, Session, FILE};
    use crate::explore_node::{Crawl, Page};

    #[test]
    fn a_session_comes_back_as_it_was() {
        let dir = std::env::temp_dir().join(format!("mossdl-explore-{}", crate::explore_requests::new_id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(FILE);
        assert!(read(&path).unwrap().crawls.is_empty());
        let page: Page = serde_json::from_value(serde_json::json!({ "url": "https://a.test/p", "elements": [{ "id": "1", "text": "x", "chance": 0.5 }] })).unwrap();
        let running = Crawl { id: "x1".into(), url: "https://a.test/p".into(), page: Some(page.into()), loading: true, turn: 4, ..Default::default() };
        let session = Session { crawls: vec![kept(&running)], recent: vec!["https://a.test/p".into()], ..Default::default() };
        write(&path, &session).unwrap();
        let back = read(&path).unwrap();
        assert_eq!((back.crawls[0].loading, back.crawls[0].turn), (false, 0));
        assert_eq!(back.crawls[0].page.as_ref().unwrap().elements[0].chance, Some(0.5));
        assert_eq!(back.recent, session.recent);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
