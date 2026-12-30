//! Saving WireGuard .conf files as locations.

use std::path::PathBuf;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::fill;
use crate::routes_data::{location_from_file, slug};
use crate::shell_view::MossdlAppView;

impl MossdlAppView {
    /// Save each .conf as a location of `provider`, then check the new ones.
    pub(crate) fn import_conf_files(&mut self, provider: String, paths: Vec<PathBuf>, cx: &mut Context<Self>) {
        if paths.is_empty() {
            return;
        }
        let read = move || {
            let read_one = |path: PathBuf| match std::fs::read_to_string(&path) {
                Ok(text) => Ok((location_from_file(&path), text)),
                Err(error) => Err(fill("native.confReadFailed", &[("path", &path.display().to_string()), ("error", &error.to_string())])),
            };
            paths.into_iter().map(read_one).collect::<Result<Vec<_>, _>>()
        };
        self.import_confs(provider, read, cx);
    }

    /// `read` gives location names and .conf texts, off the UI thread.
    pub(crate) fn import_confs(
        &mut self,
        provider: String,
        read: impl FnOnce() -> Result<Vec<(String, String)>, String> + Send + 'static,
        cx: &mut Context<Self>,
    ) {
        if let Some(form) = self.setup_form(&provider) {
            form.busy = true;
            form.verdict = None;
        }
        let owner = provider.clone();
        self.work(
            cx,
            move |engine| {
                let mut saved = Vec::new();
                for (location, conf) in read()? {
                    let id = format!("wg-{owner}-{}", slug(&location, "location"));
                    engine.request("route_save_wireguard", json!({ "id": id, "conf_text": conf, "region": location }))?;
                    saved.push((id, location));
                }
                Ok((saved, engine.request("routes_list", json!({}))?))
            },
            move |this, answer, cx| match answer {
                Ok((saved, list)) => {
                    let ids = saved.iter().map(|(id, _)| id.clone()).collect();
                    this.push_toast(match saved.as_slice() {
                        [(_, location)] => fill("routesExt.importedLocation", &[("location", location)]),
                        many => fill("native.importedCount", &[("count", &many.len().to_string())]),
                    });
                    this.routes_added(list, ids, cx);
                }
                Err(error) => {
                    if let Some(form) = this.setup_form(&provider) {
                        form.busy = false;
                        form.verdict = Some((false, error));
                    } else {
                        this.push_toast(error);
                    }
                    // Files before the failing one are already saved.
                    this.refresh(cx);
                }
            },
        );
    }

    /// Show new routes at once, leave the setup page and check them.
    pub(crate) fn routes_added(&mut self, list: Value, ids: Vec<String>, cx: &mut Context<Self>) {
        if list.is_array() {
            self.live.sections.insert("routes".into(), list);
        }
        self.routes_ui.setup = None;
        self.routes_ui.guide = false;
        self.check_routes(ids, cx);
        self.refresh(cx);
    }
}
