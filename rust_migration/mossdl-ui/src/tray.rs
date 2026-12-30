//! The icon near the clock: its menu, and the window that hides there instead of closing.
//!
//! Only Windows for now; elsewhere `create` says so and closing the window ends the app.

use async_channel::{Receiver, Sender};
use gpui_kit::*;
use mossdl_platform_shell::win_dwm::{bring_to_front, hide_window, show_quietly};

#[cfg(any(windows, test))]
use crate::i18n::tr;
use crate::shell_view::MossdlAppView;

/// The menu in display order: the command it runs and its text. `None` is a line between groups.
#[cfg_attr(not(windows), allow(dead_code))]
const MENU: &[Option<(&str, &str)>] = &[
    Some(("show", "nav.tray.show")),
    Some(("add-url", "nav.tray.addUrl")),
    None,
    Some(("pause-all", "nav.tray.pauseAll")),
    Some(("resume-all", "nav.tray.resumeAll")),
    None,
    Some(("open-folder", "nav.tray.openFolder")),
    Some(("go-explore", "nav.tray.explore")),
    Some(("go-history", "nav.tray.history")),
    Some(("go-settings", "nav.tray.settings")),
    None,
    Some(("quit", "nav.tray.quit")),
];

/// These work while the window stays hidden.
const WITHOUT_WINDOW: &[&str] = &["pause-all", "resume-all", "open-folder", "quit"];

/// The icon; it disappears when this is dropped.
pub struct Tray {
    #[cfg(windows)]
    items: Vec<(&'static str, tray_icon::menu::MenuItem)>,
    #[cfg(windows)]
    _icon: tray_icon::TrayIcon,
    /// The language the menu is in.
    language: String,
}

impl Tray {
    /// Shows the icon. Clicks arrive in `clicks` as command names.
    #[cfg(windows)]
    pub fn create(clicks: Sender<String>) -> Result<Self, String> {
        use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
        let menu = Menu::new();
        let mut items = Vec::new();
        for entry in MENU {
            let added = match entry {
                Some((command, text)) => {
                    let item = MenuItem::with_id(*command, tr(text).as_ref(), true, None);
                    let added = menu.append(&item);
                    items.push((*text, item));
                    added
                }
                None => menu.append(&PredefinedMenuItem::separator()),
            };
            added.map_err(|e| e.to_string())?;
        }
        MenuEvent::set_event_handler(Some(std::sync::Arc::new(move |event: MenuEvent| {
            if clicks.try_send(event.id.0).is_err() {
                eprintln!("[mossdl-ui] [TRAY] a click arrived while the window was closing");
            }
        })));
        let (pixels, width, height) = picture()?;
        let icon = tray_icon::Icon::from_rgba(pixels, width, height).map_err(|e| e.to_string())?;
        let icon = tray_icon::TrayIconBuilder::new().with_icon(icon).with_tooltip("MossDL").with_menu(Box::new(menu)).with_menu_on_left_click(true);
        Ok(Self { items, _icon: icon.build().map_err(|e| e.to_string())?, language: String::new() })
    }

    #[cfg(not(windows))]
    pub fn create(_clicks: Sender<String>) -> Result<Self, String> {
        Err("there is no tray icon on this system yet".into())
    }

    fn use_language(&mut self, language: &str) {
        if self.language != language {
            self.language = language.to_string();
            #[cfg(windows)]
            for (text, item) in &self.items {
                item.set_text(tr(text).as_ref());
            }
        }
    }
}

#[cfg(windows)]
fn picture() -> Result<(Vec<u8>, u32, u32), String> {
    let file = std::io::Cursor::new(include_bytes!("../../../src-tauri/icons/32x32.png"));
    let mut reader = png::Decoder::new(file).read_info().map_err(|e| e.to_string())?;
    let mut pixels = vec![0; reader.output_buffer_size().ok_or("the tray icon is too large")?];
    let info = reader.next_frame(&mut pixels).map_err(|e| e.to_string())?;
    Ok((pixels, info.width, info.height))
}

impl MossdlAppView {
    /// Runs what is chosen in the tray menu. `tray` is kept for as long as the window exists.
    pub fn follow_tray(&mut self, tray: Option<Tray>, clicks: Receiver<String>, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        self.tray = tray;
        cx.spawn(async move |this, cx| {
            while let Ok(command) = clicks.recv().await {
                if !WITHOUT_WINDOW.contains(&command.as_str()) {
                    let Ok(hwnd) = this.update(cx, |this, _| this.hwnd) else { return };
                    // Not inside `update`: Windows calls back into the window while it is being shown.
                    hwnd.into_iter().for_each(bring_to_front);
                }
                let told = this.update(cx, |this, cx| {
                    this.with_window(handle, cx, move |this, window, cx| this.run_tray_command(&command, window, cx));
                });
                if told.is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    fn run_tray_command(&mut self, command: &str, window: &mut Window, cx: &mut Context<Self>) {
        match command {
            "show" => {}
            "open-folder" => self.open_save_folder(cx),
            command => self.run_command(command, window, cx),
        }
    }

    pub(crate) fn open_save_folder(&mut self, cx: &mut Context<Self>) {
        if let Some(folder) = self.model.settings.get_str("general", "savePath").filter(|p| !p.is_empty()).map(str::to_string) {
            return self.open_directory(folder, cx);
        }
        self.call("get_download_directory", serde_json::json!({}), cx, |this, answer, cx| match answer {
            Ok(answer) => this.open_directory(answer["path"].as_str().unwrap_or_default().to_string(), cx),
            Err(error) => this.push_toast(error),
        });
    }

    /// Whether the window really closes. It hides when "Minimize to tray" is on and the icon is there to bring it back.
    pub fn may_close(&mut self, cx: &mut Context<Self>) -> bool {
        let (Some(hwnd), Some(_)) = (self.hwnd, &self.tray) else { return true };
        if self.model.settings.get_bool("general", "systemTray") == Some(false) {
            return true;
        }
        // After this turn, because Windows calls back into the window while it is being hidden.
        cx.spawn(async move |_, _| hide_window(hwnd)).detach();
        false
    }

    /// `to_front` is off for the off-screen window of the checks, which must not take the keyboard.
    pub(crate) fn show_again(hwnd: Option<isize>, to_front: bool) {
        hwnd.into_iter().for_each(if to_front { bring_to_front } else { show_quietly });
    }

    pub(crate) fn sync_tray(&mut self) {
        let language = self.model.settings.get_str("appearance", "language").unwrap_or_default().to_string();
        if let Some(tray) = &mut self.tray {
            tray.use_language(&language);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{tr, MENU, WITHOUT_WINDOW};

    #[test]
    fn every_entry_has_its_own_command_and_a_text() {
        let entries: Vec<_> = MENU.iter().flatten().collect();
        for (at, (command, text)) in entries.iter().enumerate() {
            assert!(entries[..at].iter().all(|(other, _)| other != command), "{command} twice");
            assert!(!tr(text).is_empty());
        }
        assert!(WITHOUT_WINDOW.iter().all(|name| entries.iter().any(|(command, _)| command == name)));
    }

    #[cfg(windows)]
    #[test]
    fn the_icon_can_be_seen() {
        let (pixels, width, height) = super::picture().unwrap();
        assert_eq!((pixels.len(), width, height), (32 * 32 * 4, 32, 32));
        assert!(pixels.chunks(4).filter(|pixel| pixel[3] > 200).count() > 500);
    }
}
