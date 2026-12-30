//! A site's page shown inside MossDL, so the user can press its download button themselves. The
//! engine runs the page, blocks adverts and sends pictures of it; clicks and scrolling go back.
//! Nothing can be typed, so no password passes through here. Same rules as PageWindowDialog.tsx.

use std::cell::Cell;
use std::rc::Rc;
use std::sync::Arc;
use std::time::Duration;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::captchas_data::decode_picture;
use crate::explore_node::*;
use crate::explore_requests::{add_params, new_id, ArchiveSettings, Reached};
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;

const LOOK_EVERY: Duration = Duration::from_millis(350);
/// Turns of the wheel are sent together.
const SCROLL_EVERY: Duration = Duration::from_millis(150);

#[derive(Clone, Debug, Default, PartialEq)]
pub struct PageToShow {
    pub url: String,
    pub source_url: Option<String>,
    /// The row it stands for, which then shows where the page led.
    pub row: Option<String>,
}

#[derive(Default)]
pub struct PageWindow {
    pub page: PageToShow,
    session: Option<String>,
    /// What the engine last said about the page, without its picture.
    pub view: Value,
    pub picture: Option<Arc<RenderImage>>,
    /// The version of the picture on screen: a click is meant for what the user saw.
    shown: u64,
    pub error: Option<String>,
    pub bounds: Rc<Cell<Bounds<Pixels>>>,
    wheel: Option<(f32, f32, f32)>,
}

impl PageWindow {
    fn state(&self) -> &str {
        self.view["state"].as_str().unwrap_or_default()
    }

    pub fn is_open(&self) -> bool {
        self.error.is_none() && self.state() == "open"
    }

    /// Why there is nothing more to press.
    pub fn ended(&self) -> Option<String> {
        self.error.clone().or_else(|| match self.state() {
            "failed" if self.view["reason"] == "own_browser_only" => Some(t("exploreExt.pageOwnBrowser").into()),
            "failed" => Some(t("exploreExt.pageNotLoaded").into()),
            "closed" => Some(t("exploreExt.pageClosed").into()),
            _ => None,
        })
    }

    pub fn title(&self) -> String {
        let host = || url::Url::parse(&self.page.url).ok().and_then(|url| url.host_str().map(str::to_string));
        self.view["host"].as_str().filter(|host| !host.is_empty()).map(str::to_string).or_else(host).unwrap_or_default()
    }
}

/// Which page to show for a row. A button without an address of its own is on the page it was found on.
pub fn page_to_show(n: &Node, crawls: &[Crawl]) -> Option<PageToShow> {
    let some = |text: &str| Some(text.to_string()).filter(|text| !text.is_empty());
    let web = |page: PageToShow| is_http(&page.url).then_some(page);
    if matches!(n.kind_of_row, NodeType::File | NodeType::Group | NodeType::Site) {
        return None;
    }
    match &n.origin {
        Origin::Crawl(id) => {
            let crawl = crawls.iter().find(|c| c.id == *id)?;
            web(PageToShow { url: crawl.url.clone(), source_url: crawl.source_url.clone(), row: None })
        }
        Origin::Matrix { element, crawl } => {
            let crawl = crawls.iter().find(|c| c.id == *crawl);
            let page = some(&element.found_on).or_else(|| crawl.map(|c| c.page_url().to_string()));
            let followed = n.children.iter().any(|c| c.id.ends_with("/final"));
            let row = Some(n.id.strip_suffix("/final").unwrap_or(&n.id).to_string());
            web(if n.is(NodeType::Button) && !followed {
                PageToShow { url: page?, source_url: crawl.and_then(|c| c.source_url.clone()), row }
            } else {
                PageToShow { url: n.url.clone(), source_url: page, row }
            })
        }
        _ => web(PageToShow { url: n.url.clone(), ..Default::default() }),
    }
}

/// `add_task` for the file the page led to; the row knows more about it than the page does.
fn found_params(url: &str, page: &str, row: Option<(&Node, &[Crawl])>, folder: &str, archive: ArchiveSettings) -> Value {
    if let Some((n, crawls)) = row {
        let crawl = match &n.origin {
            Origin::Matrix { crawl, .. } => crawls.iter().find(|c| c.id == *crawl),
            _ => None,
        };
        let reached = Reached { url: url.into(), filename: String::new(), referrer: page.into() };
        let mut params = add_params(n, crawl, Some(&reached), folder, archive, false);
        params["browser_context"] = json!({ "page_url": page });
        return params;
    }
    json!({
        "url": url, "destination": folder, "referrer": page, "browser_context": { "page_url": page }, "idempotency_key": new_id(),
        "auto_extract": archive.extract, "package_subfolder": archive.subfolder, "delete_archives_after_extract": archive.delete_after,
    })
}

impl MossdlAppView {
    pub(crate) fn show_page(&mut self, page: PageToShow, cx: &mut Context<Self>) {
        self.close_page_window(cx);
        let params = json!({ "url": page.url, "source_url": page.source_url });
        let window = PageWindow { page, ..Default::default() };
        let mark = window.bounds.clone();
        self.explore_ui.page_window = Some(window);
        self.call("page_window_open", params, cx, move |this, answer, cx| {
            let session = answer.and_then(|a| a["session"].as_str().map(str::to_string).ok_or_else(|| t("exploreExt.pageNotLoaded").to_string()));
            // The user may have closed the window, or opened another page, before the browser was ready.
            let Some(ui) = this.page_window_of(&mark) else {
                if let Ok(session) = session {
                    this.end_page(session, cx);
                }
                return;
            };
            match session {
                Ok(session) => {
                    ui.session = Some(session);
                    this.look_at_page(mark, cx);
                }
                Err(error) => ui.error = Some(error),
            }
        });
        cx.notify();
    }

    /// The window an answer was asked for, unless it is gone.
    fn page_window_of(&mut self, mark: &Rc<Cell<Bounds<Pixels>>>) -> Option<&mut PageWindow> {
        self.explore_ui.page_window.as_mut().filter(|ui| Rc::ptr_eq(&ui.bounds, mark))
    }

    fn look_at_page(&mut self, mark: Rc<Cell<Bounds<Pixels>>>, cx: &mut Context<Self>) {
        if self.model.active_page != "explore" && self.page_window_of(&mark).is_some() {
            return self.close_page_window(cx); // Nobody sees it any more.
        }
        let Some((session, known)) = self.page_window_of(&mark).and_then(|ui| Some((ui.session.clone()?, ui.view["version"].as_u64().unwrap_or(0)))) else { return };
        let drawing = cx.svg_renderer();
        let job = move |engine: &dyn crate::live::EngineApi| {
            let mut view = engine.request("page_window_look", json!({ "session": session, "known": known }))?;
            let picture = match view["image"].take() {
                Value::String(data) => {
                    let picture = decode_picture(&data).ok_or_else(|| t("exploreExt.pageNotLoaded").to_string())?;
                    Some(picture.to_image_data(drawing).map_err(|error| error.to_string())?)
                }
                _ => None,
            };
            Ok((view, picture))
        };
        self.work(cx, job, move |this, answer, cx| {
            let Some(ui) = this.page_window_of(&mark) else { return };
            let (view, picture) = match answer {
                Ok(answer) => answer,
                Err(error) => return ui.error = Some(error),
            };
            if let Some(picture) = picture {
                ui.shown = view["version"].as_u64().unwrap_or(0);
                if let Some(old) = ui.picture.replace(picture) {
                    cx.drop_image(old, None);
                }
            }
            ui.view = view;
            match ui.state() {
                "found" => this.accept_page(cx),
                "closed" | "failed" => {}
                _ => cx.spawn(async move |this, cx| {
                    cx.background_executor().timer(LOOK_EVERY).await;
                    // The app can close in the meantime.
                    let _ = this.update(cx, |this, cx| this.look_at_page(mark, cx));
                })
                .detach(),
            }
        });
    }

    /// `press`, `scroll` or `back`, at a share of the picture.
    pub(crate) fn act_on_page(&mut self, action: &'static str, x: f32, y: f32, by: f32, cx: &mut Context<Self>) {
        let Some(ui) = self.explore_ui.page_window.as_ref().filter(|ui| ui.is_open()) else { return };
        let mark = ui.bounds.clone();
        let params = json!({ "session": ui.session, "action": action, "version": ui.shown, "x": x, "y": y, "by": by });
        self.call("page_window_do", params, cx, move |this, answer, _| {
            if let (Err(error), Some(ui)) = (answer, this.page_window_of(&mark)) {
                ui.error = Some(error);
            }
        });
    }

    pub(crate) fn scroll_page(&mut self, x: f32, y: f32, by: f32, cx: &mut Context<Self>) {
        let Some(ui) = self.explore_ui.page_window.as_mut().filter(|ui| ui.is_open()) else { return };
        let waiting = ui.wheel.is_some();
        ui.wheel = Some((x, y, by + ui.wheel.map_or(0.0, |(_, _, before)| before)));
        if waiting {
            return;
        }
        let mark = ui.bounds.clone();
        cx.spawn(async move |this, cx| {
            cx.background_executor().timer(SCROLL_EVERY).await;
            // The app can close in the meantime.
            let _ = this.update(cx, |this, cx| {
                if let Some((x, y, by)) = this.page_window_of(&mark).and_then(|ui| ui.wheel.take()) {
                    this.act_on_page("scroll", x, y, by, cx);
                }
            });
        })
        .detach();
    }

    pub(crate) fn close_page_window(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = self.explore_ui.page_window.take() else { return };
        if let Some(picture) = ui.picture {
            cx.drop_image(picture, None);
        }
        if let Some(session) = ui.session {
            self.end_page(session, cx);
        }
        cx.notify();
    }

    fn end_page(&mut self, session: String, cx: &mut Context<Self>) {
        self.call("page_window_do", json!({ "session": session, "action": "close" }), cx, |_, answer, _| {
            if let Err(error) = answer {
                eprintln!("[mossdl-ui] [PAGE_WINDOW_LEFT] the engine closes it by itself later: {error}");
            }
        });
    }

    /// The user pressed the site's own button, so what it led to goes straight to Downloads.
    fn accept_page(&mut self, cx: &mut Context<Self>) {
        let Some(ui) = &self.explore_ui.page_window else { return };
        let (row, view) = (ui.page.row.clone(), ui.view.clone());
        self.close_page_window(cx);
        let Some(url) = view["found"]["url"].as_str().map(str::to_string) else { return };
        let page = view["found"]["page"].as_str().unwrap_or_default().to_string();
        let mut node = None;
        if let Some(id) = &row {
            walk(&self.explore_ui.full_tree, &mut |n, _| if n.id == *id { node = Some(n.clone()) });
            let hop = Hop { input_url: page.clone(), output_url: url.clone(), strategy: "pressed_on_the_page".into(), ..Default::default() };
            let result = Followed { final_url: url.clone(), direct_url: url.clone(), hops: vec![hop], ..Default::default() };
            self.explore_ui.facts.follow_errors.remove(id);
            self.explore_ui.facts.ended.remove(id);
            self.explore_ui.facts.followed.insert(id.clone(), Arc::new(result));
            self.explore_ui.tree_changed();
            self.save_explore(cx);
        }
        self.explore_ui.banner = None;
        let (archive, crawls) = (self.archive_settings(), self.explore_ui.facts.crawls.clone());
        self.work(
            cx,
            move |engine| {
                let answer = engine.request("get_download_directory", json!({}))?;
                let folder = answer["path"].as_str().ok_or_else(|| t("native.noDownloadFolder"))?;
                let task = engine.request("add_task", found_params(&url, &page, node.as_deref().map(|n| (n, &crawls[..])), folder, archive))?;
                if task["duplicate"].as_bool() == Some(true) || task["duplicate"].is_object() {
                    return Ok(Some(url));
                }
                engine.request("download_task", json!({ "id": task["id"] }))?;
                Ok(None)
            },
            |this, answer, cx| {
                this.push_toast(match answer {
                    Ok(None) => t("exploreExt.pageAdded").to_string(),
                    Ok(Some(again)) => fill("shellExt.dupAlready", &[("name", &short_url(&again))]),
                    Err(error) => error,
                });
                this.refresh(cx);
            },
        );
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use crate::explore_node::Element;

    use super::{found_params, page_to_show, ArchiveSettings, Crawl, Node, NodeType, Origin};

    fn row(kind: NodeType, url: &str, found_on: &str) -> Node {
        let element = Arc::new(Element { found_on: found_on.into(), ..Default::default() });
        Node { url: url.into(), ..Node::new("m:c:1", kind, "Get it", Origin::Matrix { element, crawl: "c".into() }) }
    }

    #[test]
    fn a_button_is_pressed_on_its_own_page() {
        let crawls = [Crawl { id: "c".into(), url: "https://a.test/".into(), source_url: Some("https://from.test/".into()), ..Default::default() }];
        let page = page_to_show(&row(NodeType::Button, "", "https://a.test/2"), &crawls).unwrap();
        assert_eq!((page.url.as_str(), page.source_url.as_deref(), page.row.as_deref()), ("https://a.test/2", Some("https://from.test/"), Some("m:c:1")));
        let page = page_to_show(&row(NodeType::Link, "https://b.test/x", ""), &crawls).unwrap();
        assert_eq!((page.url.as_str(), page.source_url.as_deref()), ("https://b.test/x", Some("https://a.test/")));
        assert_eq!(page_to_show(&row(NodeType::File, "https://b.test/x.zip", ""), &crawls), None);
        assert_eq!(page_to_show(&row(NodeType::Link, "magnet:?xt=1", ""), &crawls), None);
    }

    #[test]
    fn the_download_keeps_the_page_it_was_pressed_on() {
        let n = row(NodeType::Button, "", "https://a.test/2");
        for row in [None, Some((&n, &[][..]))] {
            let params = found_params("https://cdn.test/x.zip", "https://a.test/3", row, "D:/x", ArchiveSettings { extract: true, subfolder: true, delete_after: false });
            assert_eq!(params["url"], "https://cdn.test/x.zip");
            assert_eq!(params["referrer"], "https://a.test/3");
            assert_eq!(params["browser_context"]["page_url"], "https://a.test/3");
            assert!(params["display_name"].is_null(), "a button's text is no file name");
        }
    }
}
