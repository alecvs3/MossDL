//! The right-click and "More actions" menus of the Connections page.

use gpui_kit::*;

use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::routes_actions::RouteCommand;
use crate::routes_data::{count_text, Entry, Route};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row, menu_separator};

pub struct RouteMenu {
    pub at: Point<Pixels>,
    pub items: Vec<MenuItem>,
}

pub struct MenuItem {
    /// `None` draws a line.
    pub command: Option<RouteCommand>,
    pub id: String,
    pub label: String,
    pub glyph: Option<&'static str>,
    pub checked: bool,
    pub keys: &'static str,
}

impl MenuItem {
    pub fn new(id: impl Into<String>, label: impl Into<String>, glyph: Option<&'static str>, command: RouteCommand) -> Self {
        Self { command: Some(command), id: id.into(), label: label.into(), glyph, checked: false, keys: "" }
    }

    pub fn line() -> Self {
        Self { command: None, id: String::new(), label: String::new(), glyph: None, checked: false, keys: "" }
    }

    pub fn checked(self, checked: bool) -> Self {
        Self { checked, ..self }
    }

    pub fn keys(self, keys: &'static str) -> Self {
        Self { keys, ..self }
    }
}

pub fn ids_of(routes: &[Route]) -> Vec<String> {
    routes.iter().map(|r| r.id.clone()).collect()
}

pub fn addresses(routes: &[Route]) -> String {
    routes.iter().map(Route::address).collect::<Vec<_>>().join("\n")
}

/// "1.2.3.4:80" for one, "3 proxies" for more.
pub fn group_name(routes: &[Route]) -> String {
    match routes {
        [one] => one.address(),
        many => count_text(many.len(), "routesExt.proxyCountOne", "routesExt.proxyCountOther"),
    }
}

impl MossdlAppView {
    pub(crate) fn open_route_menu(&mut self, at: Point<Pixels>, items: Vec<MenuItem>, cx: &mut Context<Self>) {
        self.routes_ui.menu = Some(RouteMenu { at, items });
        cx.notify();
    }

    pub(crate) fn render_route_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let menu = self.routes_ui.menu.as_ref()?;
        let mut panel = menu_panel(p)
            .id("route-menu")
            .observe()
            .debug_selector(|| "route-menu".into())
            .role(Role::Menu)
            .min_w(rems(13.0))
            .max_h(rems(26.0))
            .overflow_y_scroll()
            .occlude()
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.routes_ui.menu = None;
                cx.notify();
            }));
        for item in &menu.items {
            let Some(command) = item.command.clone() else {
                panel = panel.child(menu_separator(p));
                continue;
            };
            let glyph = if item.checked { Some(ic::CHECK) } else { item.glyph };
            let keys = Some(item.keys.to_string()).filter(|keys| !keys.is_empty());
            panel = panel.child(
                menu_row(&item.id, glyph, item.checked, item.label.clone(), keys, true, p)
                    .flex_none()
                    .on_click(cx.listener(move |this, _, _, cx| this.run_route_command(command.clone(), cx))),
            );
        }
        Some(deferred(anchored().position(menu.at).snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(3))
    }

    /// Builds the menu when it is opened.
    pub(crate) fn provider_menu(&self, entry: &Entry) -> impl Fn() -> Vec<MenuItem> + 'static {
        let (id, name, provider) = (entry.id, entry.name, entry.provider);
        let ids: Vec<String> = entry.routes.iter().map(|r| r.id.clone()).collect();
        let direct_in_use = self.active_route_id() == "direct";
        move || {
            let setup = RouteCommand::ShowSetup(id.into());
            if id == "direct" {
                return vec![
                    MenuItem::new("rm-use", t("routesExt.useForDownloads"), None, RouteCommand::Disconnect).checked(direct_in_use),
                    MenuItem::new("rm-check", t("routesExt.checkConnection"), Some(ic::REFRESH_CW), RouteCommand::Check(ids.clone())),
                ];
            }
            if ids.is_empty() {
                let mut items = vec![MenuItem::new("rm-setup", fill("routesExt.setUpProvider", &[("name", name)]), Some(ic::PLUS), setup)];
                for (at, (p, (label, url))) in provider.iter().flat_map(|p| p.links.iter().map(move |link| (p, link))).enumerate() {
                    let open = RouteCommand::OpenUrl(url.to_string());
                    items.push(MenuItem::new(format!("rm-link-{at}"), p.link_label(label), Some(ic::EXTERNAL_LINK), open));
                }
                return items;
            }
            let remove = RouteCommand::Remove(ids.clone(), name.into());
            vec![
                MenuItem::new("rm-check-all", t("routesExt.checkEveryLocation"), Some(ic::REFRESH_CW), RouteCommand::Check(ids.clone())),
                MenuItem::new("rm-next", t("routesExt.useNextHealthyConnection"), Some(ic::SWAP), RouteCommand::NextBest),
                MenuItem::line(),
                MenuItem::new("rm-import", t("routesExt.importMoreLocations"), Some(ic::UPLOAD), setup),
                MenuItem::line(),
                MenuItem::new("rm-remove-all", fill("routesExt.removeAllLocations", &[("count", &ids.len().to_string())]), Some(ic::TRASH), remove),
            ]
        }
    }

    pub(crate) fn location_menu(&self, route: &Route) -> Vec<MenuItem> {
        let id = route.id.clone();
        let ids = vec![id.clone()];
        let is_default = self.routes_ui.default_vpn == id;
        let connect = MenuItem::new("rm-connect", t("routesExt.connect"), Some(ic::POWER), RouteCommand::Use(id.clone()));
        let mut items = vec![connect.checked(id == self.active_route_id()).keys(t("exploreExt.exploreKeyEnter"))];
        if !route.is_direct() {
            let label = if is_default { t("routesExt.defaultVpnClear") } else { t("routesExt.setAsDefaultVpn") };
            let command = RouteCommand::SetDefault((!is_default).then(|| id.clone()));
            items.push(MenuItem::new("rm-default", label, Some(ic::SHIELD), command).checked(is_default));
        }
        items.push(MenuItem::new("rm-check", t("routesExt.checkNow"), Some(ic::REFRESH_CW), RouteCommand::Check(ids.clone())));
        if id.starts_with("tor-") {
            items.push(MenuItem::new("rm-tor", t("routesExt.newTorCircuit"), Some(ic::SWAP), RouteCommand::NewTorCircuit(id.clone())));
        }
        items.push(MenuItem::line());
        let skip = if route.enabled { t("routesExt.skipWhenSwitching") } else { t("routesExt.includeInSwitching") };
        items.push(MenuItem::new("rm-skip", skip, None, RouteCommand::SetEnabled(ids.clone(), !route.enabled)));
        if let Some(endpoint) = route.endpoint.clone() {
            let copy = RouteCommand::Copy(endpoint, "native.copiedServerAddress");
            items.push(MenuItem::new("rm-copy", t("routesExt.copyServerAddress"), Some(ic::COPY), copy));
        }
        if let Some(ip) = self.routes_ui.health.get(&id).and_then(|h| h.ip.clone()) {
            items.push(MenuItem::new("rm-copy-ip", t("routesExt.copyExitIp"), Some(ic::COPY), RouteCommand::Copy(ip, "native.copiedExitIp")));
        }
        if !route.is_direct() {
            let remove = RouteCommand::Remove(ids, route.name());
            items.push(MenuItem::line());
            items.push(MenuItem::new("rm-remove", t("routesExt.removeLocation"), Some(ic::TRASH), remove).keys("Del"));
        }
        items
    }

    pub(crate) fn proxy_menu(&self, list: &[Route]) -> Vec<MenuItem> {
        let ids = ids_of(list);
        let many = list.len() > 1;
        let count = list.len();
        let check = if many { fill("routesExt.checkManyNow", &[("count", &count.to_string())]) } else { t("routesExt.checkNow").into() };
        let mut items = vec![MenuItem::new("rm-check", check, Some(ic::REFRESH_CW), RouteCommand::Check(ids.clone())).keys(t("exploreExt.exploreKeyEnter"))];
        if let [one] = list {
            let use_it = RouteCommand::Use(one.id.clone());
            let in_use = one.id == self.active_route_id();
            items.push(MenuItem::new("rm-use", t("routesExt.useForDownloads"), Some(ic::POWER), use_it).checked(in_use));
            let flip = RouteCommand::SetEnabled(ids.clone(), !one.enabled);
            items.push(MenuItem::new("rm-enabled", t("routesExt.enabled"), None, flip).checked(one.enabled));
        } else {
            items.push(MenuItem::new("rm-enable", t("routesExt.enableAll"), None, RouteCommand::SetEnabled(ids.clone(), true)));
            items.push(MenuItem::new("rm-disable", t("routesExt.disableAll"), None, RouteCommand::SetEnabled(ids.clone(), false)));
        }
        let what = if many { "native.copiedAddresses" } else { "native.copiedAddress" };
        let copy = if many { fill("routesExt.copyManyAddresses", &[("count", &count.to_string())]) } else { t("routesExt.copyAddress").into() };
        let urls: Vec<&str> = list.iter().filter_map(|r| r.endpoint.as_deref()).collect();
        let remove = if many { fill("routesExt.removeManyProxies", &[("count", &count.to_string())]) } else { t("routesExt.remove").into() };
        items.extend([
            MenuItem::line(),
            MenuItem::new("rm-copy", copy, Some(ic::COPY), RouteCommand::Copy(addresses(list), what)).keys("Ctrl+C"),
            MenuItem::new("rm-copy-url", t("routesExt.copyAsUrl"), None, RouteCommand::Copy(urls.join("\n"), "native.copiedUrl")),
            MenuItem::line(),
            MenuItem::new("rm-remove", remove, Some(ic::TRASH), RouteCommand::Remove(ids, group_name(list))).keys("Del"),
        ]);
        items
    }
}
