//! Saving a setting, including the second engine call some of them need.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::settings::{SettingType, SettingsSchema};
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;

/// Same rule as the current app (`src/lib/proxyAddress.ts`): host:port, optionally with http(s)://.
pub fn is_proxy_address(text: &str) -> bool {
    let text = text.trim();
    let rest = match text.split_once("://") {
        Some((scheme, rest)) if scheme.eq_ignore_ascii_case("http") || scheme.eq_ignore_ascii_case("https") => rest,
        Some(_) => return false,
        None => text,
    };
    let rest = rest.strip_suffix('/').unwrap_or(rest);
    let rest = rest.rsplit_once('@').map_or(rest, |(_, host)| host);
    let Some((host, port)) = rest.rsplit_once(':') else { return false };
    let host_ok = !host.is_empty()
        && !host.contains(|c: char| c.is_whitespace() || c == '/')
        && (!host.contains(':') || (host.starts_with('[') && host.ends_with(']')));
    host_ok && port.parse::<u16>().is_ok_and(|port| port > 0)
}

impl MossdlAppView {
    pub(crate) fn setting_value(&self, section: &str, key: &str) -> Value {
        self.model.settings.get(section, key).cloned().unwrap_or(Value::Null)
    }

    pub(crate) fn setting_on(&self, section: &str, key: &str) -> bool {
        self.model.settings.get_bool(section, key).unwrap_or(false)
    }

    pub(crate) fn save_value(&mut self, section: &str, key: &str, value: Value, window: &mut Window, cx: &mut Context<Self>) {
        let set = UiAction::SetSetting { section: section.into(), key: key.into(), value: value.clone() };
        let outcome = self.dispatch_with_window(set, Some(window), cx);
        if let Some(error) = outcome.error {
            return self.push_toast(fill("routesExt.couldNotSave", &[("error", &error.to_string())]));
        }
        if !outcome.changed {
            return;
        }
        match (section, key) {
            ("general", "startWithWindows") => self.register_autostart(value == json!(true), cx),
            ("captcha", "captchaFlareEndpoint") => {
                self.command("flaresolverr_configure", json!({ "endpoint": value }), "", cx);
            }
            ("media", "mediaFfmpegPath") => self.settings_ask("media_capabilities", json!({ "ffmpeg_path": value }), cx),
            // The current app switches the theme with the mode.
            ("appearance", "colorMode") => {
                let theme = match value.as_str() {
                    Some("light") => "daylight",
                    Some("system") => crate::window_look::MATCH_WINDOWS,
                    _ => "midnight",
                };
                self.dispatch_with_window(UiAction::SetTheme(theme.into()), Some(window), cx);
            }
            ("appearance", "fontFamily") => self.warn_about_missing_font(value.as_str().unwrap_or_default(), cx),
            _ => {}
        }
    }

    /// The engine writes the start-up entry; only the app knows which program that is.
    fn register_autostart(&mut self, enabled: bool, cx: &mut Context<Self>) {
        let appimage = std::env::var_os("APPIMAGE");
        let program = mossdl_platform_shell::shell_open::resolve_autostart_executable(appimage.as_deref(), std::env::current_exe().ok());
        let Some(program) = program else {
            return self.push_toast(t("native.noProgram"));
        };
        let params = json!({ "enabled": enabled, "command": format!("\"{}\"", program.display()) });
        self.call("app_set_autostart", params, cx, |this, answer, _| match answer {
            Ok(result) if result["supported"] == false => this.push_toast(t("native.winOnly")),
            Ok(_) => {}
            Err(error) => this.push_toast(fill("native.autostartFail", &[("error", &error.to_string())])),
        });
    }

    /// A typed setting: check it, then save it.
    pub(crate) fn commit_setting(&mut self, key: &'static str, typed: String, window: &mut Window, cx: &mut Context<Self>) {
        let schema = SettingsSchema::global();
        let Some((section, spec)) = schema.sections.iter().find_map(|(section, keys)| Some((section.clone(), keys.get(key)?))) else {
            return self.push_toast(fill("native.unknownSetting", &[("key", key)]));
        };
        let current = self.setting_value(&section, key);
        if spec.setting_type == SettingType::Number {
            let Ok(number) = typed.parse::<i64>() else {
                if !typed.is_empty() {
                    self.push_toast(t("native.wholeNumber"));
                }
                return;
            };
            if current.as_f64() != Some(number as f64) {
                self.save_value(&section, key, json!(number), window, cx);
            }
            return;
        }
        if current.as_str() == Some(typed.as_str()) {
            return;
        }
        match key {
            "proxyAddr" => self.save_proxy(typed, cx),
            "savePath" => self.save_folder(typed, cx),
            _ => self.save_value(&section, key, Value::String(typed), window, cx),
        }
    }

    /// The address and the switch go in one request, so the switch can never look on unapplied.
    pub(crate) fn save_proxy(&mut self, address: String, cx: &mut Context<Self>) {
        if !is_proxy_address(&address) {
            // The row shows why.
            return cx.notify();
        }
        let patch = json!({ "settings": { "network": { "proxy": true, "proxyAddr": address } } });
        self.settings_ui.proxy_entering = false;
        self.command("ui_settings_update", patch, t("native.proxySaved"), cx);
    }

    /// A typed download folder is used only if the engine can write to it.
    fn save_folder(&mut self, folder: String, cx: &mut Context<Self>) {
        self.work(
            cx,
            move |engine| {
                let check = engine.request("validate_download_directory", json!({ "directory": folder }))?;
                if check["valid"] == false {
                    return Err(check["error"].as_str().unwrap_or(t("native.folderUnusable")).to_string());
                }
                engine.request("ui_settings_update", json!({ "settings": { "general": { "savePath": folder } } }))
            },
            |this, answer, cx| {
                match answer {
                    Ok(_) => this.push_toast(t("native.folderSaved")),
                    Err(error) => this.push_toast(fill("native.folderNotSaved", &[("error", &error.to_string())])),
                }
                this.refresh(cx);
            },
        );
    }

    pub(crate) fn pick_extract_folder(&mut self, cx: &mut Context<Self>) {
        let current = self.model.settings.get_str("general", "extractPath").filter(|p| !p.is_empty()).map(Into::into);
        self.work(
            cx,
            move |_| Ok(crate::folder_picker::pick_directory(current)),
            |this, answer, cx| match answer {
                Ok(Some(folder)) => {
                    let value = Value::String(folder.to_string_lossy().into_owned());
                    this.dispatch(UiAction::SetSetting { section: "general".into(), key: "extractPath".into(), value }, cx);
                }
                Ok(None) => {}
                Err(error) => this.push_toast(error),
            },
        );
    }
}

#[cfg(test)]
mod tests {
    use super::is_proxy_address;

    #[test]
    fn proxy_addresses() {
        for good in ["127.0.0.1:8080", "http://host:1", "https://user:pw@host:3128/", "[::1]:80"] {
            assert!(is_proxy_address(good), "{good}");
        }
        for bad in ["", "host", "host:0", "host:70000", "socks5://host:1", "a b:1", "::1:80"] {
            assert!(!is_proxy_address(bad), "{bad}");
        }
    }
}
