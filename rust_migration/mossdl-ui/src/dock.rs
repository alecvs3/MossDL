//! The bar at the bottom of every page: one running download, its progress and its controls.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::DownloadItem;

use crate::dock_list::{number, Chevron, BAR, EDGE, TITLE};
use crate::downloads_view::provider_label;
use crate::i18n::t;
use crate::icons::ic;
use crate::motion::count;
use crate::shell_view::MossdlAppView;
use crate::task_status::{badge, is_solving};
use crate::test_hook::ObserveExt as _;
use crate::theme::{format_eta, format_speed, UiPalette};
use crate::widgets::{host_chip, progress_track, round_button, Reachable as _};

fn is_working(item: &DownloadItem) -> bool {
    !matches!(item.normalized_status(), "paused" | "queued")
}

impl MossdlAppView {
    /// What runs, waits or is paused, as in the current app.
    fn dock_items(&self) -> Vec<&DownloadItem> {
        self.model
            .downloads
            .iter()
            .filter(|d| match d.normalized_status() {
                "downloading" | "resolving" | "preflight" | "verifying" | "postprocessing" | "paused" | "queued" => true,
                _ => is_solving(d, self.raw_task(&d.id)),
            })
            .collect()
    }

    pub(crate) fn render_dock(&self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let items = self.dock_items();
        let shown = items.iter().find(|d| Some(&d.id) == self.dock_choice.as_ref())
            .or(items.iter().rfind(|d| is_working(d)))
            .or(items.last())
            .copied();
        let bar = div()
            .id("status-bar")
            .observe()
            .debug_selector(|| "status-bar".into())
            .flex_none()
            .w_full()
            .h(rems(BAR))
            .px(rems(EDGE))
            .bg(p.bg_toolbar)
            .border_t_1()
            .border_color(p.border)
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.625))
            .text_size(rems(0.69))
            .text_color(p.fg_subtle);
        let Some(item) = shown else {
            return bar.child(t("native.idle"));
        };

        let several = items.len() > 1;
        let paused = item.normalized_status() == "paused";
        let color = if paused { p.warning } else { p.fg_accent };
        let mut title = div()
            .id("dock-title")
            .observe()
            .role(Role::Button)
            .reachable(p)
            .aria_label(item.name.clone())
            .debug_selector(|| "dock-title".into())
            .relative()
            .w(rems(TITLE))
            .min_w_0()
            .px(rems(0.4))
            .py(rems(0.2))
            .rounded(px(7.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.5))
            .child(host_chip(&item.url, p))
            .child(
                div()
                    .min_w_0()
                    .child(
                        div()
                            .truncate()
                            .text_ellipsis_middle()
                            .text_size(rems(0.72))
                            .line_height(rems(0.9))
                            .font_weight(FontWeight::SEMIBOLD)
                            .text_color(p.ink(90))
                            .child(item.name.clone()),
                    )
                    .child(div().truncate().text_size(rems(0.625)).line_height(rems(0.78)).text_color(p.ink(45)).child(provider_label(item.provider.as_deref()))),
            );
        if several {
            title = title
                .hover(move |s| s.bg(p.surface(6.0)))
                .on_click(cx.listener(|this, _, _, cx| {
                    cx.stop_propagation();
                    this.dock_open = !this.dock_open;
                    cx.notify();
                }))
                .child(div().flex_1())
                .child(Chevron { open: self.dock_open, ink: p.ink(45) });
            if self.dock_open {
                title = title.child(self.render_dock_list(&items, &item.id, p, cx));
            }
        }

        let id = item.id.clone();
        let details = item.id.clone();
        // Nothing arrives while a link is looked up or a captcha solved, so the bar says what happens instead.
        let doing = (!paused && item.normalized_status() != "downloading").then(|| {
            let task = self.raw_task(&item.id);
            let badge = badge(item, task, p);
            let solver = task["stage_detail"]["solver_engine"].as_str().filter(|_| is_solving(item, task));
            let text = solver.map_or_else(|| badge.label.clone(), |solver| format!("{} ({solver})", badge.label));
            div().id("dock-doing").observe().debug_selector(|| "dock-doing".into()).role(Role::Status).aria_label(text.clone()).flex_none().text_size(rems(0.64)).text_color(badge.tint).child(text)
        });
        let numbers = doing.is_none().then(|| {
            let speed = if paused { t("downloads.status.paused").into() } else { format_speed(item.speed_bps) };
            [number(color).child(speed), number(p.ink(45)).child(format_eta(item.size, item.completed_bytes, item.speed_bps))]
        });
        let whole = item.id.clone();
        bar.on_click(cx.listener(move |this, _, window, cx| this.open_dock_details(&whole, window, cx)))
            .child(title)
            .child(progress_track(&format!("dock-{}", item.id), item.progress(), 3.0, color, p))
            .child(count(format!("dock-percent-{}", item.id), item.percent() as u64, number(p.ink(50)), |percent| format!("{percent}%")))
            .children(doing)
            .children(numbers.into_iter().flatten())
            .child(if paused {
                round_button("dock-resume", t("downloads.actions.resume"), ic::PLAY_ALL, p.success, p).on_click(self.dock_action("resume", &id, cx))
            } else {
                round_button("dock-pause", t("downloads.actions.pause"), ic::PAUSE_ALL, p.warning, p).on_click(self.dock_action("pause", &id, cx))
            })
            .child(round_button("dock-stop", t("shellExt.toolbarStop"), ic::STOP_ALL, p.danger, p).on_click(self.dock_action("stop", &id, cx)))
            .child(round_button("dock-details", t("downloads.actions.details"), ic::DOTS, p.fg_accent, p).on_click(cx.listener(
                move |this, _, window, cx| {
                    cx.stop_propagation();
                    this.open_dock_details(&details, window, cx);
                },
            )))
    }

    fn open_dock_details(&mut self, id: &str, window: &mut Window, cx: &mut Context<Self>) {
        self.dispatch_with_window(UiAction::Navigate("downloads".into()), Some(window), cx);
        self.model.selection.focused_id = Some(id.into());
        self.model.details_sheet_id = Some(id.into());
        cx.notify();
    }

    fn dock_action(
        &self,
        action: &'static str,
        id: &str,
        cx: &Context<Self>,
    ) -> impl Fn(&ClickEvent, &mut Window, &mut App) + use<> {
        let id = id.to_string();
        let view = cx.entity();
        move |_, _, cx| {
            cx.stop_propagation();
            view.update(cx, |this, cx| {
                this.dock_choice = Some(id.clone());
                this.run_transfer_command(action, std::slice::from_ref(&id), cx);
                cx.notify();
            })
        }
    }
}
