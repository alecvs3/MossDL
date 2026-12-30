//! A site's download limit is used up: go on from another address, or look at the connections.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::i18n::tr;
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

/// The engine's answer to `route_next_healthy`, in words.
fn outcome(answer: &Value) -> String {
    let route = &answer["route"];
    if !route.is_object() || (answer["ip_changed"] != true && !answer["retried_task_id"].is_string()) {
        return tr("notices.noOtherConnection").to_string();
    }
    let text = |value: &Value| value.as_str().unwrap_or_default().to_string();
    let name = [text(&route["region"]), text(&route["id"])].into_iter().find(|name| !name.is_empty()).unwrap_or_default();
    let address = text(&answer["new_ip"]);
    let place = if address.is_empty() { name } else { format!("{name} \u{b7} {address}") };
    tr("notices.switchedConnection").replace("{{connection}}", &place)
}

impl MossdlAppView {
    /// `by_address` is off when the limit belongs to the account, which another address does not change.
    pub(crate) fn render_quota_ways(&self, id: &str, by_address: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let busy = self.downloads_ui.switching.as_deref() == Some(id);
        let label = tr(if busy { "routesExt.connecting" } else { "notices.newAddressRetry" });
        let id = id.to_string();
        let switch = by_address.then(|| {
            button("sheet-new-ip", &label, None, ButtonKind::Secondary, !busy, p).on_click(cx.listener(move |this, _, _, cx| this.switch_and_retry(id.clone(), cx)))
        });
        let connections = button("sheet-connections", &tr("shellExt.switchRouteVpn"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| {
            this.model.details_sheet_id = None;
            this.dispatch_with_window(UiAction::Navigate("routes".into()), Some(window), cx);
        }));
        div().mt(rems(0.5)).flex().flex_wrap().gap(rems(0.5)).children(switch).child(connections)
    }

    fn switch_and_retry(&mut self, id: String, cx: &mut Context<Self>) {
        if self.downloads_ui.switching.is_some() {
            return;
        }
        self.downloads_ui.switching = Some(id.clone());
        self.call("route_next_healthy", json!({ "task_id": id }), cx, |this, answer, cx| {
            this.downloads_ui.switching = None;
            this.push_toast(answer.map_or_else(|error| error, |answer| outcome(&answer)));
            this.refresh(cx);
        });
        cx.notify();
    }
}
