//! What a download is doing, in words: the badge, why it stands still, and what fixes it.
//! Follows `src/figma/liveAdapters.ts`, `src/lib/stopReason.ts` and `failureReason.ts`.

use std::time::{SystemTime, UNIX_EPOCH};

use gpui_kit::{rgb, Rgba};
use mossdl_ui_model::downloads::DownloadItem;
use serde_json::Value;

use crate::archive_retry::locked;
use crate::i18n::{t, tr};
use crate::move_download::{is_moving, moving_label};
use crate::theme::{format_bytes, UiPalette};

pub struct Badge {
    pub label: String,
    pub tint: Rgba,
    /// A dot marks work in progress.
    pub dot: bool,
}

/// What fixes a failed download besides trying again.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Fix {
    Retry,
    Account,
    Connections,
    MediaSettings,
    /// Trying again cannot help: the file is gone, the link is dead or the format is unsupported.
    None,
}

pub struct Failure {
    code: &'static str,
    pub fix: Fix,
}

/// Codes from `engine/failure_reasons.json`; wording as in the current app.
const FAILURES: &[Failure] = &[
    failure("removed", Fix::None),
    failure("login", Fix::Account),
    failure("denied", Fix::Retry),
    failure("busy", Fix::Retry),
    failure("expired", Fix::None),
    failure("network", Fix::Retry),
    failure("disk", Fix::Retry),
    failure("folder", Fix::Retry),
    failure("content", Fix::Retry),
    failure("unsupported", Fix::None),
    failure("route", Fix::Connections),
    failure("ffmpeg", Fix::MediaSettings),
];

const fn failure(code: &'static str, fix: Fix) -> Failure {
    Failure { code, fix }
}

impl Failure {
    pub fn title(&self) -> String {
        tr(&format!("errors.failure.{}.title", self.code)).to_string()
    }

    pub fn help(&self) -> String {
        tr(&format!("errors.failure.{}.help", self.code)).to_string()
    }
}

pub fn failure_of(item: &DownloadItem, task: &Value) -> Option<&'static Failure> {
    let code = task["stage_detail"]["failure_code"].as_str()?;
    FAILURES.iter().find(|f| item.normalized_status() == "failed" && f.code == code)
}

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// A solver is on it, so nothing is asked of the user yet.
pub fn is_solving(item: &DownloadItem, task: &Value) -> bool {
    let challenge = &task["user_challenge"];
    if item.normalized_status() != "needs_user" {
        return false;
    }
    if challenge["solver_active"] == true || challenge["verifying"] == true {
        return true;
    }
    if challenge["solver_active"] == false || !challenge["solver_error"].is_null() {
        return false;
    }
    let captcha = task["user_action"].is_null() || needs_kind(task) == "captcha";
    captcha && matches!(item.stage.as_deref(), Some("hoster_wait_timer" | "captcha_solving" | "captcha_verifying"))
}

pub fn waits_for_user(item: &DownloadItem, task: &Value) -> bool {
    item.normalized_status() == "needs_user" && !is_solving(item, task)
}

fn needs_kind(task: &Value) -> &'static str {
    match task["user_action"].as_str().unwrap_or("") {
        "captcha" | "turnstile" | "hcaptcha" | "recaptcha" => "captcha",
        "browser_handoff" => "browser",
        "password" | "archive_password" => "password",
        "login" | "account" | "session_required" => "login",
        "quota" => "quota",
        "disk_space" => "disk",
        "destination_conflict" => "conflict",
        _ => {
            let challenge = &task["user_challenge"];
            let known = ["id", "challenge_id", "captcha_type"].iter().any(|key| challenge[*key].is_string());
            if known { "captcha" } else { "other" }
        }
    }
}

/// The page to continue on in the browser, when that is what helps.
pub fn browser_page(item: &DownloadItem, task: &Value) -> Option<String> {
    if !waits_for_user(item, task) || !matches!(needs_kind(task), "browser" | "password" | "login") {
        return None;
    }
    let challenge = &task["user_challenge"];
    [challenge["url"].as_str(), challenge["page_url"].as_str(), Some(item.url.as_str())]
        .into_iter()
        .flatten()
        .find(|url| url.starts_with("http://") || url.starts_with("https://"))
        .map(String::from)
}

/// Why it stands still, or `None` when there is nothing to add to the badge.
pub fn stop_reason(item: &DownloadItem, task: &Value) -> Option<String> {
    let text = |value: &Value| value.as_str().map(str::trim).filter(|s| !s.is_empty()).map(String::from);
    let pause = |reason: Option<String>| {
        reason.filter(|r| !matches!(r.to_lowercase().as_str(), "paused by user" | "paused by global control"))
    };
    let error = item.error.clone().filter(|e| !e.trim().is_empty());
    if is_moving(item) {
        return text(&task["stage_detail"]["to"]);
    }
    match item.normalized_status() {
        "needs_user" if waits_for_user(item, task) => {
            text(&task["user_challenge"]["solver_error"]).or(error).or(pause(text(&task["paused_reason"])))
        }
        "paused" => pause(text(&task["paused_reason"])).or(pause(error)),
        "failed" => failure_of(item, task).map(Failure::title).or(error),
        _ => None,
    }
}

pub fn badge(item: &DownloadItem, task: &Value, p: UiPalette) -> Badge {
    let of = |label: &str, tint: Rgba, dot: bool| Badge { label: label.into(), tint, dot };
    let (blue, violet, archive) = if p.is_dark {
        (rgb(0x38bdf8), rgb(0xa78bfa), rgb(0xc084fc))
    } else {
        (rgb(0x0369a1), rgb(0x6d4fd6), p.archive_accent)
    };
    let detail = &task["stage_detail"];
    let status = item.normalized_status();
    let running = !matches!(status, "paused" | "failed" | "canceled" | "completed");
    match item.stage.as_deref().unwrap_or("") {
        "moving" => return of(&moving_label(task), blue, true),
        "archive_failed" => return of(t("shellExt.pkgExtractionFailed"), p.danger, false),
        "archive_needs_user" if locked(task).is_some() => return of(t("native.passwordNeeded"), p.warning, false),
        "archive_needs_user" => return of(t("downloads.status.needsYou"), p.warning, false),
        "hoster_wait_timer" if running => {
            let started = task["stage_entered_at"].as_f64().unwrap_or_else(now);
            return match detail["countdown_seconds"].as_f64() {
                Some(total) => of(&format!("{} ({}s)", t("downloads.status.waiting"), (started + total - now()).max(0.0).ceil()), p.warning, true),
                None => of(t("downloads.status.waiting"), p.warning, true),
            };
        }
        "captcha_challenge_detected" if running && detail["manual_required"] == true => {
            return of(t("downloads.status.captcha"), violet, true)
        }
        "captcha_challenge_detected" | "captcha_solving" if running && !waits_for_user(item, task) => {
            return of(t("native.solvingCaptcha"), violet, true)
        }
        "captcha_verifying" if running => return of(t("downloads.status.verifying"), violet, true),
        "unraring_pending" if running => return of(t("native.waitingToUnpack"), archive, true),
        "unraring_extracting" if running => {
            let written = detail["progress_bytes"].as_u64().filter(|_| detail["operation"] == "extract").unwrap_or(0);
            return if written > 0 {
                of(&format!("{} ({})", t("downloads.status.extracting"), format_bytes(written)), archive, true)
            } else {
                of(t("downloads.status.extracting"), archive, true)
            };
        }
        "archive_cleanup" if running => return of(t("shellExt.pkgCleaningUpArchives"), archive, true),
        _ => {}
    }
    match status {
        "downloading" => match detail["transfer_phase"].as_str() {
            Some("connecting") => of(t("settingsExt.routeConnecting").trim_end_matches('…'), p.fg_accent, true),
            Some("waiting_slot") => of(t("errors.queueWait.download_slot"), p.fg_muted, false),
            _ => of(t("downloads.status.downloading"), p.fg_accent, true),
        },
        "resolving" => of(t("downloads.status.resolving"), blue, true),
        "preflight" => of(t("native.preparing"), blue, true),
        "verifying" => of(t("downloads.status.verifying"), violet, true),
        "postprocessing" => of(t("downloads.status.extracting"), archive, true),
        "retrying" => of(t("native.retrying"), p.warning, true),
        "pending_probe" => of(t("downloads.status.waitingPart1"), p.fg_muted, false),
        "queued" => {
            let wait = &task["queue_wait"];
            let label = queue_label(wait);
            match wait["until"].as_f64().map(|until| until - now()).filter(|left| *left > 0.0) {
                Some(left) => of(&format!("{label} ({}:{:02})", left as u64 / 60, left as u64 % 60), p.fg_muted, false),
                None => of(label, p.fg_muted, false),
            }
        }
        "needs_user" if is_solving(item, task) => of(t("native.solvingCaptcha"), violet, true),
        "needs_user" => of(
            match needs_kind(task) {
                "captcha" => t("downloads.status.captcha"),
                "login" => t("errors.failure.login.title"),
                "quota" => t("errors.failure.busy.title"),
                "disk" => t("errors.failure.disk.title"),
                "conflict" => t("errors.failure.folder.title"),
                "password" => t("native.passwordNeeded"),
                _ => t("downloads.status.needsYou"),
            },
            p.warning,
            false,
        ),
        "paused" => of(t(status_key("paused")), p.warning, false),
        "completed" => of(t(status_key("completed")), p.success, false),
        "failed" => of(t(status_key("failed")), p.danger, false),
        "canceled" => of(t(status_key("canceled")), p.fg_muted, false),
        _ => of(t(status_key("queued")), p.fg_muted, false),
    }
}

/// The text key of a download's plain state.
pub fn status_key(status: &str) -> &'static str {
    match status {
        "downloading" => "downloads.status.downloading",
        "paused" => "downloads.status.paused",
        "completed" => "downloads.status.completed",
        "failed" => "downloads.status.failed",
        "canceled" => "downloads.status.cancelled",
        "needs_user" => "downloads.status.needsYou",
        "verifying" => "downloads.status.verifying",
        "postprocessing" => "downloads.status.extracting",
        "resolving" => "downloads.status.resolving",
        _ => "downloads.status.queued",
    }
}

/// Why it waits in the queue. The engine names the reason and also words it in English.
fn queue_label(wait: &Value) -> &str {
    let known = match wait["code"].as_str().unwrap_or("") {
        "engine_paused" => "errors.queueWait.engine_paused",
        "auto_start_off" => "errors.queueWait.auto_start_off",
        "download_slot" => "errors.queueWait.download_slot",
        "queue_paused" => "errors.queueWait.queue_paused",
        "queue_window" => "errors.queueWait.queue_window",
        "scheduled" => "errors.queueWait.scheduled",
        "free_limit" => "errors.queueWait.free_limit",
        "host_cooldown" => "errors.queueWait.host_cooldown",
        _ => return wait["label"].as_str().filter(|l| !l.is_empty()).unwrap_or_else(|| t("downloads.status.queued")),
    };
    t(known)
}

/// Where the finished file is. The engine gives either the folder or the full path.
pub fn file_path(item: &DownloadItem) -> Option<String> {
    let folder = item.destination.trim();
    if item.normalized_status() != "completed" || folder.is_empty() {
        return None;
    }
    let ends_with_name = folder.to_lowercase().ends_with(&item.name.to_lowercase())
        && folder[..folder.len() - item.name.len()].ends_with(['/', '\\']);
    if ends_with_name {
        return Some(folder.into());
    }
    let separator = if folder.contains('\\') { '\\' } else { '/' };
    Some(format!("{}{separator}{}", folder.trim_end_matches(['/', '\\']), item.name))
}

/// The folder an archive was unpacked to, once that finished.
pub fn unpacked_folder(item: &DownloadItem, task: &Value) -> Option<String> {
    let folder = task["stage_detail"]["output_directory"].as_str().filter(|f| !f.is_empty())?;
    (item.normalized_status() == "completed" && !matches!(item.stage.as_deref(), Some("archive_failed" | "archive_needs_user")))
        .then(|| folder.to_string())
}

#[cfg(test)]
mod tests {
    use super::{badge, browser_page, failure_of, file_path, stop_reason, waits_for_user, Fix};
    use crate::theme::UiPalette;
    use mossdl_ui_model::downloads::DownloadItem;
    use serde_json::{json, Value};

    fn read(task: Value) -> (DownloadItem, Value) {
        (DownloadItem::from_task(&task).unwrap(), task)
    }

    #[test]
    fn badges_say_what_happens() {
        let p = UiPalette::for_theme("midnight");
        for (task, label) in [
            (json!({"id": "1", "state": "downloading", "stage_detail": {"transfer_phase": "connecting"}}), "Connecting"),
            (json!({"id": "1", "state": "paused", "stage": "unraring_extracting"}), "Paused"),
            (json!({"id": "1", "state": "needs_user", "user_action": "login"}), "Sign-in needed"),
            (json!({"id": "1", "state": "needs_user", "user_challenge": {"solver_active": true}}), "Solving CAPTCHA"),
            (json!({"id": "1", "state": "completed", "stage": "archive_failed"}), "Extraction failed"),
            (json!({"id": "1", "state": "completed", "stage": "archive_needs_user", "stage_detail": {"job_id": "j", "recovery_reason": "wrong_password"}}), "Password needed"),
            (json!({"id": "1", "state": "queued", "queue_wait": {"label": "Host is busy"}}), "Host is busy"),
        ] {
            let (item, task) = read(task);
            assert_eq!(badge(&item, &task, p).label, label);
        }
    }

    #[test]
    fn reasons_leave_out_what_the_user_did() {
        let (item, task) = read(json!({"id": "1", "state": "paused", "paused_reason": "Paused by user"}));
        assert_eq!(stop_reason(&item, &task), None);
        let (item, task) = read(json!({"id": "1", "state": "paused", "paused_reason": "Mullvad is off. Reconnect it, then press Resume"}));
        assert!(stop_reason(&item, &task).unwrap().starts_with("Mullvad is off"));
        let (item, task) = read(json!({"id": "1", "state": "failed", "stage_detail": {"failure_code": "removed"}, "error": "HTTP 404"}));
        assert_eq!(stop_reason(&item, &task).as_deref(), Some("File no longer there"));
        assert_eq!(failure_of(&item, &task).unwrap().fix, Fix::None);
    }

    #[test]
    fn a_login_stop_offers_the_page_and_a_solver_does_not() {
        let (item, task) = read(json!({"id": "1", "state": "needs_user", "user_action": "login", "source_url": "https://a.test/f"}));
        assert_eq!(browser_page(&item, &task).as_deref(), Some("https://a.test/f"));
        let (item, task) = read(json!({"id": "1", "state": "needs_user", "stage": "captcha_solving", "source_url": "https://a.test/f"}));
        assert!(!waits_for_user(&item, &task) && browser_page(&item, &task).is_none());
    }

    #[test]
    fn file_paths_work_for_folders_and_full_paths() {
        for (folder, path) in [
            ("D:\\Downloads", Some("D:\\Downloads\\a.zip")),
            ("D:\\", Some("D:\\a.zip")),
            ("/home/u/dl/", Some("/home/u/dl/a.zip")),
            ("D:\\Downloads\\A.zip", Some("D:\\Downloads\\A.zip")),
            ("D:\\xa.zip", Some("D:\\xa.zip\\a.zip")),
            ("", None),
        ] {
            let (item, _) = read(json!({"id": "1", "state": "completed", "display_name": "a.zip", "destination": folder}));
            assert_eq!(file_path(&item).as_deref(), path, "{folder}");
        }
    }
}
