//! Ways on for a download its host stopped: the same file elsewhere, or the page behind the link.
//! The engine decides what to offer (`engine/other_hosts.py`).

use gpui_kit::*;
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::{json, Value};

use crate::i18n::fill;
use crate::shell_view::MossdlAppView;
use crate::task_status::waits_for_user;

fn is_web(url: &str) -> bool {
    url.starts_with("http://") || url.starts_with("https://")
}

/// Best first; empty while the app itself works on the check.
fn offered(item: &DownloadItem, task: &Value) -> Vec<String> {
    if !waits_for_user(item, task) && item.state != "failed" {
        return Vec::new();
    }
    task["user_challenge"]["other_hosts"].as_array().into_iter().flatten().filter_map(Value::as_str).map(String::from).collect()
}

/// The web page a link turned out to be, when Explore can find what is on it.
pub(crate) fn explorable_page(item: &DownloadItem, task: &Value) -> Option<String> {
    let challenge = &task["user_challenge"];
    // A captcha stop keeps what the host said about the page under `params`.
    let shown = if challenge["params"]["can_show_page"] == true { &challenge["params"] } else { challenge };
    let url = shown["url"].as_str().filter(|url| is_web(url))?;
    (shown["can_show_page"] == true && waits_for_user(item, task)).then(|| url.to_string())
}

fn host_of(item: &DownloadItem) -> Option<String> {
    let url = url::Url::parse(&item.url).ok()?;
    Some(url.host_str()?.trim_start_matches("www.").to_string())
}

/// A stopped download with this one's name and exact size from another host, and that host. The engine
/// checks again before it joins them.
pub(crate) fn same_file_elsewhere<'a>(item: &DownloadItem, all: &'a [DownloadItem], task: impl Fn(&str) -> &'a Value) -> Option<(&'a str, String)> {
    let whole = |id: &str| task(id)["selected_item_ids"].as_array().is_none_or(Vec::is_empty);
    let here = host_of(item)?;
    if item.normalized_status() == "completed" || item.size == 0 || !whole(&item.id) {
        return None;
    }
    all.iter().find_map(|other| {
        let there = host_of(other).filter(|there| *there != here)?;
        let same = other.id != item.id
            && matches!(other.normalized_status(), "paused" | "needs_user" | "failed")
            && other.size == item.size
            && other.name.to_lowercase() == item.name.to_lowercase()
            && whole(&other.id);
        same.then_some((other.id.as_str(), there))
    })
}

impl MossdlAppView {
    /// Hosts that every stopped download among these can use.
    pub(crate) fn shared_hosts(&self, items: &[&DownloadItem]) -> Vec<String> {
        let mut lists = items.iter().map(|d| offered(d, self.raw_task(&d.id))).filter(|hosts| !hosts.is_empty());
        let mut shared = lists.next().unwrap_or_default();
        for hosts in lists {
            shared.retain(|host| hosts.contains(host));
        }
        shared
    }

    /// Continues the stopped downloads among these from the host at this place of the menu.
    pub(crate) fn use_host(&mut self, items: &[DownloadItem], at: usize, cx: &mut Context<Self>) {
        let Some(host) = self.shared_hosts(&items.iter().collect::<Vec<_>>()).into_iter().nth(at) else {
            // The engine took the offer back while the menu was open.
            return cx.notify();
        };
        let ids: Vec<String> = items.iter().filter(|d| offered(d, self.raw_task(&d.id)).contains(&host)).map(|d| d.id.clone()).collect();
        let to = host.clone();
        self.work(
            cx,
            move |engine| {
                let refused: Vec<String> = ids.iter().filter_map(|id| engine.request("switch_task_host", json!({ "id": id, "host": to })).err()).collect();
                if refused.is_empty() { Ok(()) } else { Err(refused.join("; ")) }
            },
            move |this, answer, cx| {
                if let Err(error) = answer {
                    this.push_toast(format!("{} {error}", fill("shellExt.useHostFailed", &[("host", &host)])));
                }
                this.refresh(cx);
            },
        );
    }

    pub(crate) fn use_as_other_host(&mut self, item: &DownloadItem, cx: &mut Context<Self>) {
        let twin = same_file_elsewhere(item, &self.model.downloads, |id| self.raw_task(id)).map(|(id, _)| id.to_string());
        if let Some(into) = twin {
            self.command("use_as_other_host", json!({ "id": item.id, "into": into }), "", cx);
        }
    }
}
