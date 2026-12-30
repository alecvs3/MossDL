//! System tray icon and menu.
//!
//! Pause/Resume go straight to the engine, so they work while the window is
//! hidden. Actions that need the UI are sent to the main window as a
//! `tray-command` event; `useTrayCommands.ts` maps them to the same handlers the
//! keyboard shortcuts use.

use std::collections::HashMap;
use std::sync::Mutex;

use serde_json::json;
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem},
    tray::TrayIconBuilder,
    AppHandle, Emitter, Manager, Wry,
};

use crate::{engine_request_sync, EngineState};

/// Holds live references to tray menu items so the frontend can relabel them
/// immediately whenever the user switches the display language.
#[derive(Default)]
pub struct TrayState(Mutex<HashMap<String, MenuItem<Wry>>>);

impl TrayState {
    pub fn set_labels(&self, labels: &HashMap<String, String>) -> Result<(), String> {
        let items = self.0.lock().map_err(|e| format!("tray state lock poisoned: {e}"))?;
        for (id, text) in labels {
            if let Some(item) = items.get(id) {
                item.set_text(text).map_err(|e| format!("failed to update tray item '{id}': {e}"))?;
            }
        }
        Ok(())
    }
}

const TRAY_EVENT: &str = "tray-command";

/// What a menu entry does when it is clicked.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TrayAction {
    Show,
    /// Runs an engine method without showing the window.
    Engine(&'static str),
    /// Hands the id to the frontend; `show` brings the window up first.
    Ui { show: bool },
    Quit,
}

struct Entry {
    id: &'static str,
    label: &'static str,
    action: TrayAction,
}

/// Menu contents in display order; `None` is a separator.
const ENTRIES: &[Option<Entry>] = &[
    Some(Entry { id: "show", label: "Open MossDL", action: TrayAction::Show }),
    Some(Entry { id: "add-url", label: "Add download…", action: TrayAction::Ui { show: true } }),
    None,
    Some(Entry { id: "pause-all", label: "Pause all", action: TrayAction::Engine("tasks_pause_all") }),
    Some(Entry { id: "resume-all", label: "Resume all", action: TrayAction::Engine("tasks_resume_all") }),
    None,
    Some(Entry { id: "open-folder", label: "Open downloads folder", action: TrayAction::Ui { show: false } }),
    Some(Entry { id: "go-grabber", label: "Explore", action: TrayAction::Ui { show: true } }),
    Some(Entry { id: "go-history", label: "History", action: TrayAction::Ui { show: true } }),
    Some(Entry { id: "settings", label: "Settings", action: TrayAction::Ui { show: true } }),
    None,
    Some(Entry { id: "quit", label: "Quit MossDL", action: TrayAction::Quit }),
];

fn action_for(id: &str) -> Option<TrayAction> {
    ENTRIES.iter().flatten().find(|entry| entry.id == id).map(|entry| entry.action)
}

fn show_main_window(app: &AppHandle) {
    if let Some(cp) = app.try_state::<std::sync::Arc<mossdl_control_plane::control_plane::router::RustControlPlane>>() {
        cp.events().set_ui_visible(true);
    }
    let Some(window) = app.get_webview_window("main") else {
        eprintln!("[Tray] Cannot show the window: it no longer exists");
        return;
    };
    if let Err(error) = window.show().and_then(|_| window.unminimize()).and_then(|_| window.set_focus()) {
        eprintln!("[Tray] Could not show the window: {error}");
    }
    if let Some(hwnd) = crate::win_dwm::window_hwnd(&window) {
        crate::win_shell::bring_to_front(hwnd);
    }
}

fn run_action(app: &AppHandle, id: &str) {
    let Some(action) = action_for(id) else {
        eprintln!("[Tray] Ignored unknown menu item '{id}'");
        return;
    };
    match action {
        TrayAction::Show => show_main_window(app),
        TrayAction::Engine(method) => {
            // Engine calls block on its reply; never do that on the event loop.
            let app = app.clone();
            tauri::async_runtime::spawn_blocking(move || {
                if let Err(error) = engine_request_sync(app.state::<EngineState>(), app.clone(), method.into(), json!({}), None, None) {
                    eprintln!("[Tray] {method} failed: {error}");
                }
            });
        }
        TrayAction::Ui { show } => {
            if show {
                show_main_window(app);
            }
            if let Err(error) = app.emit_to("main", TRAY_EVENT, id) {
                eprintln!("[Tray] Could not send '{id}' to the window: {error}");
            }
        }
        TrayAction::Quit => {
            // Closing every window ends the app; an open Dev Logs window would
            // otherwise keep it running without a main window.
            for (label, window) in app.webview_windows() {
                if let Err(error) = window.destroy() {
                    eprintln!("[Tray] Could not close window '{label}': {error}");
                }
            }
        }
    }
}

pub fn create(app: &tauri::App) -> tauri::Result<()> {
    let menu = Menu::new(app)?;
    let mut items: HashMap<String, MenuItem<Wry>> = HashMap::new();
    for entry in ENTRIES {
        match entry {
            Some(entry) => {
                let item = MenuItem::with_id(app, entry.id, entry.label, true, None::<&str>)?;
                menu.append(&item)?;
                items.insert(entry.id.to_string(), item);
            }
            None => menu.append(&PredefinedMenuItem::separator(app)?)?,
        }
    }
    if let Ok(mut guard) = app.state::<TrayState>().0.lock() {
        *guard = items;
    }
    TrayIconBuilder::with_id("main")
        // Without an explicit icon Windows reserves an empty slot in the tray.
        .icon(tauri::include_image!("icons/32x32.png"))
        .tooltip("MossDL")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| run_action(app, event.id.as_ref()))
        .build(app)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn icon_has_visible_pixels() {
        let icon = tauri::include_image!("icons/32x32.png");
        assert_eq!((icon.width(), icon.height()), (32, 32));
        let opaque = icon.rgba().chunks(4).filter(|pixel| pixel[3] > 200).count();
        assert!(opaque > 500, "tray icon is mostly transparent ({opaque} opaque pixels)");
    }

    #[test]
    fn menu_ids_are_unique_and_resolve() {
        let ids: Vec<_> = ENTRIES.iter().flatten().map(|entry| entry.id).collect();
        for (index, id) in ids.iter().enumerate() {
            assert!(!ids[..index].contains(id), "duplicate tray id {id}");
            assert!(action_for(id).is_some());
        }
        assert_eq!(action_for("pause-all"), Some(TrayAction::Engine("tasks_pause_all")));
        assert_eq!(action_for("missing"), None);
    }
}
