//! New versions of MossDL: looked for shortly after the start and from Settings, installed when the user says so.

use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use gpui_kit::*;
use mossdl_self_update::{check, download, start_installer, Release, Source, CAN_INSTALL};

use crate::i18n::tr;
use crate::icons::{ic, icon};
use crate::settings_controls::{frame, heading};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const DOWNLOADS: &str = "https://github.com/alecvs3/MossDL/releases/latest";
const DISCORD: &str = "https://discord.gg/EfgvaACc6m";
/// The start itself comes first.
const FIRST_LOOK: Duration = Duration::from_secs(8);
/// Verified, and started once the engine has stopped.
static READY: Mutex<Option<PathBuf>> = Mutex::new(None);

#[derive(Clone, Default)]
pub enum UpdateState {
    #[default]
    Unknown,
    Checking,
    Latest,
    Available(Release),
    /// Percent, when the server tells the size.
    Loading(Release, Option<u64>),
    CheckFailed(String),
    InstallFailed(Release, String),
}

#[derive(Default)]
pub struct UpdateUi {
    pub state: UpdateState,
    later: bool,
}

/// Where this build gets its updates. A checked build can be pointed at a server of its own.
fn source() -> Option<Source> {
    #[cfg(feature = "driver")]
    if let Ok(given) = std::env::var("MOSSDL_DRIVER_UPDATES") {
        let (feed, public_key) = given.split_once('|')?;
        return Some(Source { feed: feed.into(), public_key: public_key.into(), allow_http: true });
    }
    Source::built_in()
}

/// After everything else has stopped, because the installer replaces the files in use.
pub fn install_pending() {
    let Some(file) = READY.lock().unwrap_or_else(|broken| broken.into_inner()).take() else { return };
    let started = if crate::opener::noted("install", &file.to_string_lossy()) == Ok(true) { Ok(()) } else { start_installer(&file) };
    if let Err(error) = started {
        eprintln!("[mossdl-ui] [UPDATE] {}: {error}", file.display());
    }
}

impl MossdlAppView {
    pub fn look_for_updates_soon(&mut self, cx: &mut Context<Self>) {
        if source().is_none() {
            return;
        }
        cx.spawn(async move |this, cx| {
            cx.background_executor().timer(FIRST_LOOK).await;
            if this.update(cx, |this, cx| this.check_for_update(cx)).is_err() {
                eprintln!("[mossdl-ui] [UPDATE] not looked for: the window is closed");
            }
        })
        .detach();
    }

    pub(crate) fn check_for_update(&mut self, cx: &mut Context<Self>) {
        if matches!(self.update_ui.state, UpdateState::Checking | UpdateState::Loading(..)) {
            return;
        }
        let Some(source) = source() else { return };
        self.update_ui = UpdateUi { state: UpdateState::Checking, later: false };
        let answer = cx.background_spawn(async move { check(&source, VERSION) });
        cx.spawn(async move |this, cx| {
            let answer = answer.await;
            if let Err(error) = &answer {
                eprintln!("[mossdl-ui] [UPDATE] check failed: {error}");
            }
            let told = this.update(cx, |this, cx| {
                this.update_ui.state = match answer {
                    Ok(Some(release)) => UpdateState::Available(release),
                    Ok(None) => UpdateState::Latest,
                    Err(error) => UpdateState::CheckFailed(error),
                };
                cx.notify();
            });
            if told.is_err() {
                eprintln!("[mossdl-ui] [UPDATE] the window closed during the check");
            }
        })
        .detach();
        cx.notify();
    }

    fn install_update(&mut self, cx: &mut Context<Self>) {
        let (UpdateState::Available(release) | UpdateState::InstallFailed(release, _)) = self.update_ui.state.clone() else { return };
        if !CAN_INSTALL {
            return crate::opener::browse(DOWNLOADS, cx);
        }
        let Some(source) = source() else { return };
        self.update_ui.state = UpdateState::Loading(release.clone(), None);
        let (report, reports) = async_channel::unbounded();
        let wanted = release.clone();
        let saved = cx.background_spawn(async move {
            let last = std::cell::Cell::new(None);
            download(&source, &wanted, &|done, size| {
                let percent = size.filter(|size| *size > 0).map(|size| (done * 100 / size).min(100));
                if last.replace(percent) != percent && report.try_send(percent).is_err() {
                    eprintln!("[mossdl-ui] [UPDATE] nobody watches the progress: the window is closed");
                }
            })
        });
        cx.spawn(async move |this, cx| {
            while let Ok(percent) = reports.recv().await {
                let shown = this.update(cx, |this, cx| {
                    if let UpdateState::Loading(_, now) = &mut this.update_ui.state {
                        *now = percent;
                    }
                    cx.notify();
                });
                if shown.is_err() {
                    return;
                }
            }
            let saved = saved.await;
            let told = this.update(cx, |this, cx| match saved {
                Ok(file) => {
                    *READY.lock().unwrap_or_else(|broken| broken.into_inner()) = Some(file);
                    cx.quit();
                }
                Err(error) => {
                    eprintln!("[mossdl-ui] [UPDATE] {} not installed: {error}", release.version);
                    this.update_ui = UpdateUi { state: UpdateState::InstallFailed(release, error), later: false };
                    cx.notify();
                }
            });
            if told.is_err() {
                eprintln!("[mossdl-ui] [UPDATE] the window closed before the update was ready");
            }
        })
        .detach();
        cx.notify();
    }

    pub(crate) fn render_update_banner(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let (release, error, loading) = match &self.update_ui.state {
            UpdateState::Available(release) => (release, None, None),
            UpdateState::InstallFailed(release, error) => (release, Some(error), None),
            UpdateState::Loading(release, percent) => (release, None, Some(*percent)),
            _ => return None,
        };
        if self.update_ui.later {
            return None;
        }
        let mut text = tr("shellExt.updateAvailable").replace("{{version}}", &release.version);
        if let Some(error) = error {
            text = format!("{text} {}", tr("shellExt.updateFailed").replace("{{error}}", error));
        }
        let label = match loading {
            Some(Some(percent)) => format!("{} {percent}%", tr("shellExt.installing")),
            Some(None) => tr("shellExt.installing").to_string(),
            None => tr("shellExt.installUpdate").to_string(),
        };
        let idle = loading.is_none();
        let ink = if error.is_some() { p.danger } else { p.fg_accent };
        Some(
            div()
                .flex_none()
                .w_full()
                .px(css(12.0))
                .py(css(7.0))
                .border_b_1()
                .border_color(p.border_subtle)
                .bg(Rgba { a: 0.10, ..ink })
                .flex()
                .items_center()
                .gap(css(8.0))
                .text_size(css(12.0))
                .text_color(p.fg_strong)
                .child(icon(ic::DOWNLOAD, 15.0, ink))
                .child(div().id("update-text").observe().role(Role::Status).aria_label(text.clone()).flex_1().min_w_0().truncate().child(text))
                .child(button("update-install", &label, None, ButtonKind::Primary, idle, p).flex_none().on_click(cx.listener(|this, _, _, cx| this.install_update(cx))))
                .child(button("update-later", &tr("shellExt.later"), None, ButtonKind::Secondary, idle, p).flex_none().on_click(cx.listener(move |this, _, _, cx| {
                    this.update_ui.later = idle;
                    cx.notify();
                }))),
        )
    }

    /// "Updates" on the General tab.
    pub(crate) fn update_rows(&self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let state = &self.update_ui.state;
        let known = source().is_some();
        let about = match state {
            _ if !known => tr("settingsExt.updateNotConfigured").to_string(),
            UpdateState::Unknown => tr("settingsExt.updateNotChecked").to_string(),
            UpdateState::Checking => tr("common.checking").to_string(),
            UpdateState::Latest => tr("settingsExt.updateLatest").to_string(),
            UpdateState::Available(release) | UpdateState::Loading(release, _) => {
                tr("settingsExt.updateAvailable").replace("{{version}}", &release.version).replace("{{current}}", VERSION)
            }
            UpdateState::CheckFailed(error) => tr("settingsExt.updateCheckError").replace("{{error}}", error),
            UpdateState::InstallFailed(_, error) => tr("settingsExt.updateInstallError").replace("{{error}}", error),
        };
        let action = match state {
            UpdateState::Available(_) | UpdateState::InstallFailed(..) => {
                button("update-now", &tr("settingsExt.updateInstallRestart"), None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, _, cx| this.install_update(cx)))
            }
            UpdateState::Loading(..) => button("update-now", &tr("settingsExt.updateInstalling"), None, ButtonKind::Primary, false, p),
            _ => {
                let free = known && !matches!(state, UpdateState::Checking);
                button("update-check", &tr("settingsExt.updateCheckNow"), None, ButtonKind::Secondary, free, p)
                    .on_click(cx.listener(|this, _, _, cx| this.check_for_update(cx)))
            }
        };
        body.child(heading(tr("settings.tabs.updates").to_uppercase(), p))
            .child(frame(ix, tr("settingsExt.appUpdates"), about, p).child(action))
            .child(
                frame(ix, "MossDL Discord", tr("settingsExt.discordCommunity"), p)
                    .child(button("open-discord", "Discord", Some(ic::EXTERNAL_LINK), ButtonKind::Secondary, true, p).on_click(|_, _, cx| crate::opener::browse(DISCORD, cx))),
            )
    }
}
