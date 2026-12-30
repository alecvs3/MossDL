//! The filter lists under the ad-blocking switches.

use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::settings_controls::frame;
use crate::shell_view::MossdlAppView;
use crate::theme::{format_bytes, UiPalette};
use crate::widgets::{button, ButtonKind};

/// "3 lists · 4.1 MB compiled · updated 2 days ago", from the engine's answer.
fn summary(state: &Value, now: f64) -> String {
    if state["builtin_only"] == true {
        return t("settingsExt.adblockBuiltinOnly").into();
    }
    let lists = state["lists"].as_array().map_or(&[][..], Vec::as_slice);
    let bytes: u64 = lists.iter().filter_map(|l| l["bytes"].as_u64()).sum();
    let newest = lists.iter().filter_map(|l| l["updated_at"].as_f64()).fold(0.0, f64::max);
    let age = match ((now - newest) / 86400.0).floor() as i64 {
        _ if newest == 0.0 => t("settingsExt.adblockAgeNever").to_string(),
        days if days <= 0 => t("settingsExt.adblockAgeToday").to_string(),
        1 => t("settingsExt.adblockAgeYesterday").to_string(),
        days => fill("settingsExt.adblockAgeDays", &[("days", &days.to_string())]),
    };
    let compiled = state["cache_bytes"].as_u64().unwrap_or_default();
    fill("settingsExt.adblockListsSummary", &[("listSize", &format_bytes(bytes)), ("cacheSize", &format_bytes(compiled)), ("age", &age)])
}

impl MossdlAppView {
    pub(crate) fn filter_lists(&self, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let state = self.settings_answer("adblock_status");
        let about = match state {
            Some(state) => summary(state, crate::activity_view::now()),
            None => self.settings_error("adblock_status").map_or_else(|| t("common.checking").into(), |e| fill("routesExt.couldNotCheck", &[("error", &e.to_string())])),
        };
        let busy = self.settings_answer("adblock_update").is_some();
        let full = self.setting_on("network", "adblockFullLists");
        let enabled = full && !busy;
        let label = if busy { t("settingsExt.updating") } else { t("settingsExt.updateNow") };
        div().child(frame(ix, t("settingsExt.adblockLocalLists"), about, p).child(
            button("adblock-update", label, None, ButtonKind::Secondary, enabled, p).on_click(cx.listener(move |this, _, _, cx| {
                if enabled {
                    this.update_filter_lists(cx);
                }
            })),
        ))
    }

    fn update_filter_lists(&mut self, cx: &mut Context<Self>) {
        // Present while the update runs.
        self.settings_ui.answers.insert("adblock_update", Value::Null);
        self.call("adblock_update", json!({}), cx, |this, answer, cx| {
            this.settings_ui.answers.remove("adblock_update");
            match answer {
                Ok(results) if results["updating"] == true => this.push_toast(t("native.updateRunning")),
                Ok(results) => {
                    let failed: Vec<&str> =
                        results.as_object().into_iter().flatten().filter(|(_, r)| r["ok"] != true).map(|(name, _)| name.as_str()).collect();
                    match failed.is_empty() {
                        true => this.push_toast(t("settingsExt.adblockUpdated")),
                        false => this.push_toast(fill("settingsExt.adblockUpdatePartialFail", &[("lists", &failed.join(", "))])),
                    }
                }
                Err(error) => this.push_toast(fill("settingsExt.adblockUpdateFailed", &[("error", &error.to_string())])),
            }
            this.settings_ask("adblock_status", json!({}), cx);
        });
        cx.notify();
    }
}

#[cfg(test)]
mod tests {
    use super::summary;
    use serde_json::json;

    #[test]
    fn says_how_old_the_lists_are() {
        let state = json!({ "lists": [{ "bytes": 2048, "updated_at": 100.0 }], "builtin_only": false, "cache_bytes": 1024 });
        assert_eq!(summary(&state, 100.0 + 3.0 * 86400.0), "2 KB lists · 1 KB compiled · updated 3 days ago");
        assert_eq!(summary(&json!({ "builtin_only": true }), 0.0), "Built-in ad domains only");
    }
}
