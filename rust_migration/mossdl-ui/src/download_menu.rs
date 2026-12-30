//! What can be done with downloads: the right-click menu, row buttons, keys and renaming.

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::{can_perform_transfer_action, DownloadItem, TransferAction};
use serde_json::json;

use crate::archive_look::archives_inside;
use crate::downloads_view::Entry;
use crate::move_download::is_moving;
use crate::file_keys::{command_of, stem_length};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::other_hosts::{explorable_page, same_file_elsewhere};
use crate::shell_view::MossdlAppView;
use crate::task_status::{browser_page, file_path, unpacked_folder};
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row, menu_separator};

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum RowAction {
    Password,
    UnpackAgain,
    UnpackElsewhere,
    /// Which of the hosts offered, best first.
    UseHost(usize),
    Explore,
    BackupHost,
    /// Another archive that the unpacked one held.
    Inside,
    Preview,
    Browser,
    Open,
    OpenWith,
    Details,
    Copy,
    CopyPath,
    Folder,
    MoveTo,
    StopMoving,
    Rename,
    Top,
    Pause,
    Resume,
    Retry,
    Remove,
}

impl RowAction {
    /// The first part of the button's element id.
    pub(crate) fn id(self) -> String {
        format!("{self:?}").to_lowercase().replace(['(', ')'], "")
    }
}

/// The open right-click menu.
pub(crate) struct RowMenu {
    ids: Vec<String>,
    package: bool,
    position: Point<Pixels>,
}

/// A name being edited in its row.
pub(crate) struct Rename {
    pub id: String,
    pub input: Entity<InputState>,
    _events: Subscription,
}

type MenuLine = Option<(RowAction, String, &'static str, bool)>;

impl MossdlAppView {
    /// Open the menu for a row. On a ticked row it acts on everything ticked.
    pub(crate) fn open_row_menu(
        &mut self,
        ids: Vec<String>,
        package: bool,
        position: Point<Pixels>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let Some(first) = ids.first().cloned() else { return };
        let ticked = &self.model.selection.selected_ids;
        let whole_selection = !package && ticked.len() > 1 && ticked.contains(&first);
        let ids = if whole_selection { ticked.clone() } else { ids };
        if ids.len() == 1 {
            self.model.selection.focused_id = Some(first.clone());
        }
        self.downloads_ui.menu = Some(RowMenu { ids, package, position });
        self.dispatch_with_window(UiAction::RowRightClick(first), Some(window), cx);
    }

    fn menu_lines(&self, menu: &RowMenu) -> Vec<MenuLine> {
        let targets = self.downloads(&menu.ids);
        let count = targets.len();
        let many = count > 1;
        let label = |one: &str| if many { format!("{one} ({count})") } else { one.to_string() };
        let accepts = |action| targets.iter().any(|d| can_perform_transfer_action(d.normalized_status(), action));
        let unfinished = targets.iter().any(|d| d.normalized_status() != "completed");
        let failed = targets.iter().filter(|d| is_failed(d)).count();
        let single = targets.first().filter(|_| !many);
        let has_file = single.is_some_and(|d| file_path(d).is_some());
        let unpacked = targets.iter().any(|d| unpacked_folder(d, self.raw_task(&d.id)).is_some());

        let mut lines: Vec<MenuLine> = Vec::new();
        let mut add = |action, label: String, glyph, enabled| lines.push(Some((action, label, glyph, enabled)));
        if !self.locked_archives(&menu.ids).is_empty() {
            add(RowAction::Password, t("native.enterPassword").into(), ic::KEY, true);
        }
        for (at, host) in self.shared_hosts(&targets).iter().enumerate() {
            add(RowAction::UseHost(at), fill("shellExt.useHostInstead", &[("host", host)]), ic::DOWNLOAD, true);
        }
        if single.is_some_and(|d| explorable_page(d, self.raw_task(&d.id)).is_some()) {
            add(RowAction::Explore, t("shellExt.openInExplore").into(), ic::SEARCH, true);
        }
        if let Some((_, host)) = single.and_then(|d| same_file_elsewhere(d, &self.model.downloads, |id| self.raw_task(id))) {
            add(RowAction::BackupHost, fill("shellExt.dupUseAsBackupFor", &[("host", &host)]), ic::DEDUPE, true);
        }
        if let Some(count) = targets.iter().find_map(|d| archives_inside(d, self.raw_task(&d.id))) {
            let count = count.map_or_else(String::new, |count| format!(" ({count})"));
            add(RowAction::Inside, format!("{}{count}…", t("native.archivesInside")), ic::LAYERS, true);
        }
        if self.previewed(&targets).is_some() {
            add(RowAction::Preview, format!("{}…", t("native.previewContents")), ic::LAYERS, true);
        }
        if single.is_some_and(|d| browser_page(d, self.raw_task(&d.id)).is_some()) {
            add(RowAction::Browser, t("routesExt.openInBrowser").into(), ic::EXTERNAL_LINK, true);
        }
        if has_file {
            add(RowAction::Open, t("common.open").into(), ic::EXTERNAL_LINK, true);
            add(RowAction::OpenWith, t("shellExt.openWith").into(), ic::LAYERS, true);
        }
        if single.is_some() {
            add(RowAction::Details, t("downloads.actions.details").into(), ic::INFO, true);
        }
        add(RowAction::Copy, if many { fill("routesExt.copyManyAddresses", &[("count", &count.to_string())]) } else { t("routesExt.copyAddress").into() }, ic::CLIPBOARD_LIST, true);
        if targets.iter().any(|d| file_path(d).is_some()) {
            add(RowAction::CopyPath, t("native.copyFilePath").into(), ic::COPY, true);
        }
        let folder = if unpacked { t("shellExt.openPackageFolder") } else if has_file { t("downloads.actions.revealInFolder") } else { t("common.openFolder") };
        add(RowAction::Folder, folder.into(), ic::FOLDER, targets.iter().any(|d| !d.destination.is_empty()));
        if targets.iter().any(|d| is_moving(d)) {
            add(RowAction::StopMoving, t("native.cancelMove").into(), ic::CLOSE, true);
        }
        add(RowAction::MoveTo, label(t("native.moveTo")), ic::FOLDER, targets.iter().any(|d| !is_moving(d)));
        lines.push(None);
        let mut add = |action, label: String, glyph, enabled| lines.push(Some((action, label, glyph, enabled)));
        if single.is_some() {
            add(RowAction::Rename, t("native.rename").into(), ic::PENCIL, true);
        }
        add(RowAction::Top, label(t("native.moveTop")), ic::ZAP, unfinished);
        if accepts(TransferAction::Pause) {
            add(RowAction::Pause, label(t("downloads.actions.pause")), ic::PAUSE, true);
        } else {
            add(RowAction::Resume, label(t("downloads.actions.resume")), ic::PLAY, accepts(TransferAction::Resume));
        }
        let retry = match (many, menu.package) {
            (false, _) => t("common.retry").into(),
            (_, true) => fill("shellExt.retryFailedParts", &[("count", &failed.to_string())]),
            _ => fill("shellExt.retryFailedCount", &[("count", &failed.to_string())]),
        };
        add(RowAction::Retry, retry, ic::REFRESH_CW, !many || failed > 0);
        if !self.stopped_archives(&menu.ids).is_empty() {
            add(RowAction::UnpackAgain, t("native.retryExtraction").into(), ic::REFRESH_CW, true);
            add(RowAction::UnpackElsewhere, t("native.extractElsewhere").into(), ic::FOLDER, true);
        }
        lines.push(None);
        lines.push(Some((RowAction::Remove, format!("{}…", label(t("common.remove"))), ic::TRASH, true)));
        lines
    }

    pub(crate) fn render_context_menu_overlay(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<AnyElement> {
        let menu = self.downloads_ui.menu.as_ref().filter(|_| self.model.context_menu_open)?;
        let mut panel = menu_panel(p)
            .id("context-menu")
            .observe()
            .debug_selector(|| "context-menu".into())
            .role(Role::Menu)
            .min_w(rems(14.0))
            .occlude()
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.model.context_menu_open = false;
                cx.notify();
            }));
        for line in self.menu_lines(menu) {
            let Some((action, label, glyph, enabled)) = line else {
                panel = panel.child(menu_separator(p));
                continue;
            };
            let keys = command_of(action).and_then(|command| self.shortcut_label(command));
            let mut row = menu_row(&format!("ctx-{}", action.id()), Some(glyph), false, label, keys, enabled, p);
            if action == RowAction::Remove {
                row = row.text_color(p.danger);
            }
            if enabled {
                let ids = menu.ids.clone();
                row = row.on_click(cx.listener(move |this, _, window, cx| {
                    this.model.context_menu_open = false;
                    this.run_row_action(action, &ids, window, cx);
                }));
            }
            panel = panel.child(row);
        }
        let at = anchored().position(menu.position).snap_to_window_with_margin(px(8.0)).child(panel);
        Some(deferred(at).with_priority(4).into_any_element())
    }

    fn downloads(&self, ids: &[String]) -> Vec<&DownloadItem> {
        self.model.downloads.iter().filter(|d| ids.contains(&d.id)).collect()
    }

    pub(crate) fn run_row_action(&mut self, action: RowAction, ids: &[String], window: &mut Window, cx: &mut Context<Self>) {
        let targets: Vec<DownloadItem> = self.downloads(ids).into_iter().cloned().collect();
        // An empty list would mean "every download" to the transfer commands.
        let Some(first) = targets.first().cloned() else { return };
        self.refocus_root(window, cx);
        match action {
            RowAction::Password => self.ask_archive_password(ids, window, cx),
            RowAction::UnpackAgain => self.unpack_again(ids, None, window, cx),
            RowAction::UnpackElsewhere => self.unpack_elsewhere(ids, window, cx),
            RowAction::UseHost(at) => self.use_host(&targets, at, cx),
            RowAction::Explore => {
                if let Some(page) = explorable_page(&first, self.raw_task(&first.id)) {
                    self.model.details_sheet_id = None;
                    self.dispatch_with_window(UiAction::Navigate("explore".into()), Some(window), cx);
                    self.explore_address(&page, cx);
                }
            }
            RowAction::BackupHost => self.use_as_other_host(&first, cx),
            RowAction::Inside => {
                if let Some(item) = targets.iter().find(|d| archives_inside(d, self.raw_task(&d.id)).is_some()) {
                    self.look_inside(item, cx);
                }
            }
            RowAction::Preview => self.preview_downloads(&targets.iter().collect::<Vec<_>>(), cx),
            RowAction::Browser => {
                let page = browser_page(&first, self.raw_task(&first.id)).unwrap_or(first.url);
                crate::opener::browse(&page, cx);
            }
            RowAction::Open => self.open_file(file_path(&first), crate::opener::open, cx),
            RowAction::OpenWith => self.open_file(file_path(&first), crate::opener::open_with, cx),
            RowAction::Folder => {
                let unpacked = targets.iter().find_map(|d| unpacked_folder(d, self.raw_task(&d.id)));
                match (unpacked, file_path(&first).filter(|_| targets.len() == 1)) {
                    (Some(folder), _) => self.open_file(Some(folder), crate::opener::open, cx),
                    (_, Some(file)) => self.open_file(Some(file), crate::opener::reveal, cx),
                    _ => self.run_transfer_command("folder", ids, cx),
                }
            }
            RowAction::Details => {
                self.model.selection.focused_id = Some(first.id.clone());
                self.model.details_sheet_id = Some(first.id);
            }
            RowAction::MoveTo => self.move_downloads(&targets, cx),
            RowAction::StopMoving => self.stop_moving(&targets, cx),
            RowAction::Rename => self.start_rename(&first, window, cx),
            RowAction::Top => {
                for item in targets.iter().filter(|d| d.normalized_status() != "completed") {
                    let params = json!({ "id": item.id, "priority": 100 });
                    self.command("set_task_options", params, t("native.movedTop"), cx);
                }
            }
            RowAction::Copy => self.run_transfer_command("copy", ids, cx),
            RowAction::CopyPath => self.copy_paths(ids, cx),
            RowAction::Pause => self.run_transfer_command("pause", ids, cx),
            RowAction::Resume => self.run_transfer_command("resume", ids, cx),
            // One download is retried as asked; of several, only those that failed.
            RowAction::Retry if targets.len() == 1 => {
                self.command("retry_task", json!({ "id": first.id, "expected_revision": first.revision }), "", cx);
            }
            RowAction::Retry => self.run_transfer_command("retry", ids, cx),
            RowAction::Remove => {
                // Tick exactly what the dialog will remove, so the list shows it too.
                self.model.selection.selected_ids = targets.into_iter().map(|d| d.id).collect();
                self.dispatch_with_window(UiAction::ClickToolbar("delete".into()), Some(window), cx);
            }
        }
        cx.notify();
    }

    fn open_file(&mut self, path: Option<String>, open: fn(String) -> Result<(), String>, cx: &mut Context<Self>) {
        let Some(path) = path else {
            return self.push_toast(t("native.noFinishedFile"));
        };
        self.work(cx, move |_| open(path), |this, answer, _| {
            if let Err(error) = answer {
                this.push_toast(error);
            }
        });
    }

    /// Shows a finished file in its folder.
    pub(crate) fn reveal_file(&mut self, path: String, cx: &mut Context<Self>) {
        self.open_file(Some(path), crate::opener::reveal, cx);
    }

    pub(crate) fn scroll_to_download(&mut self, id: &str) {
        let downloads = &self.model.downloads;
        let at = self.download_entries().iter().position(|entry| matches!(entry, Entry::Task { item, .. } if downloads.get(*item).is_some_and(|d| d.id == id)));
        if let Some(at) = at {
            self.downloads_ui.scroll.scroll_to_item(at, ScrollStrategy::Nearest);
        }
    }

    fn start_rename(&mut self, item: &DownloadItem, window: &mut Window, cx: &mut Context<Self>) {
        let input = cx.new(|cx| InputState::new(window, cx).default_value(item.name.clone()));
        let events = cx.subscribe_in(&input, window, |this, _, event: &InputEvent, window, cx| match event {
            InputEvent::PressEnter { .. } => {
                this.finish_rename(cx);
                this.refocus_root(window, cx);
            }
            InputEvent::Blur => this.finish_rename(cx),
            _ => {}
        });
        let marked = 0..stem_length(&item.name);
        input.update(cx, |state, cx| {
            state.focus(window, cx);
            state.set_selected_range(marked, cx);
        });
        self.downloads_ui.rename = Some(Rename { id: item.id.clone(), input, _events: events });
    }

    /// Send the new name. The row keeps the old one until the engine reports the change.
    fn finish_rename(&mut self, cx: &mut Context<Self>) {
        let Some(rename) = self.downloads_ui.rename.take() else { return };
        let name = rename.input.read(cx).value().trim().to_string();
        let item = self.model.downloads.iter().find(|d| d.id == rename.id);
        if let Some(item) = item.filter(|d| !name.is_empty() && d.name != name) {
            // Without a revision: a download goes on while its name is typed, and that is no reason to refuse it.
            let params = json!({ "id": item.id, "display_name": name });
            self.command("set_task_options", params, "", cx);
        }
        cx.notify();
    }
}

pub(crate) fn is_failed(item: &DownloadItem) -> bool {
    matches!(item.normalized_status(), "failed" | "canceled")
}
