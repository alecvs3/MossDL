//! Which connection new downloads use. Locations and proxies live on the Connections page.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::i18n::t;
use crate::settings_controls::frame;
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

impl MossdlAppView {
    pub(crate) fn current_connection(&self, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let active = self.active_route_id();
        let name = self.routes().iter().find(|r| r.id == active).map_or_else(
            || if active == "direct" { t("routesExt.direct").into() } else { active.clone() },
            |route| route.label(),
        );
        frame(ix, t("routesExt.connectionForNewDownloads"), name, p)
            .child(button("open-connections", t("native.openConnections"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| {
                this.dispatch_with_window(UiAction::Navigate("routes".into()), Some(window), cx);
            })))
            .into_any_element()
    }
}
