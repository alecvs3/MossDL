//! How captchas, shortlinks and a download's past are shown, so the Captchas and History pages
//! read the same way. Follows `src/figma/components/activity.tsx`.

use std::sync::{Arc, LazyLock};
use std::time::{SystemTime, UNIX_EPOCH};

use gpui_kit::*;
use serde_json::Value;

use crate::form_parts::{hint, mono};
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::test_hook::ObserveExt as _;
use crate::local_format::{short_day, time_of_day};
use crate::theme::{css, UiPalette};
use crate::widgets::Reachable as _;

const UNKNOWN: &str = "—";

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

pub fn fmt_duration(seconds: Option<f64>) -> String {
    let Some(s) = seconds.filter(|s| s.is_finite() && *s >= 0.0) else { return UNKNOWN.into() };
    let minutes = (s / 60.0) as u64;
    match s {
        s if s < 1.0 => format!("{:.0}ms", s * 1000.0),
        s if s < 10.0 => format!("{s:.1}s"),
        s if s < 60.0 => format!("{s:.0}s"),
        s if minutes < 60 => format!("{minutes}m {}s", s as u64 % 60),
        _ => format!("{}h {}m", minutes / 60, minutes % 60),
    }
}

/// "5m ago" for today, else the local date.
pub fn fmt_when(at: Option<f64>, now: f64) -> String {
    let Some(at) = at.filter(|at| *at > 0.0) else { return UNKNOWN.into() };
    match now - at {
        ago if ago < 60.0 => t("exploreExt.activityJustNow").into(),
        ago if ago < 3600.0 => fill("exploreExt.activityMinAgo", &[("count", &((ago / 60.0) as u64).to_string())]),
        ago if ago < 86400.0 => fill("exploreExt.activityHourAgo", &[("count", &((ago / 3600.0) as u64).to_string())]),
        _ => short_day(at),
    }
}

pub fn local_time(at: f64, format: &str) -> String {
    jiff::Timestamp::from_second(at as i64)
        .map_or_else(|_| UNKNOWN.into(), |t| t.to_zoned(jiff::tz::TimeZone::system()).strftime(format).to_string())
}

/// The time today, the date before that.
pub fn short_time(at: f64) -> String {
    let today = local_time(at, "%F") == local_time(now(), "%F");
    if today { time_of_day(at) } else { short_day(at) }
}

pub fn outcome_look(outcome: &str, p: UiPalette) -> (&'static str, Rgba) {
    match outcome {
        "solved" => (t("exploreExt.activityOutcomeSolved"), p.success),
        "failed" => (t("exploreExt.activityOutcomeFailed"), p.danger),
        "stalled" => (t("exploreExt.activityOutcomeStalled"), p.warning),
        "skipped" => (t("exploreExt.activityOutcomeSkipped"), p.fg_muted),
        "pending" => (t("exploreExt.activityOutcomePending"), p.fg_accent),
        _ => (UNKNOWN, p.fg_muted),
    }
}

fn tone_ink(event: &Value, plain: Rgba, p: UiPalette) -> Rgba {
    match event["tone"].as_str() {
        Some("success") => p.success,
        Some("error") => p.danger,
        Some("warning") => p.warning,
        _ => plain,
    }
}

/// Simplified brand marks, so each captcha is recognisable at a glance.
static MARKS: LazyLock<[Arc<Image>; 4]> = LazyLock::new(|| {
    [
        r##"<path fill="#F38020" d="M16.9 16.5H5.2a3.2 3.2 0 0 1-.4-6.4 4.6 4.6 0 0 1 8.7-1.9 3.6 3.6 0 0 1 5.5 2.6 3 3 0 0 1-.2 5.7z"/><path fill="#FBAD41" d="M19.3 16.5h-2.1l.6-2.1a1.7 1.7 0 0 0-1.6-2.2h-.6a2.9 2.9 0 0 1 5.4 1.4 2.9 2.9 0 0 1-1.7 2.9z"/>"##,
        r##"<path fill="none" stroke="#4A90E2" stroke-width="2.4" stroke-linecap="round" d="M19.5 12a7.5 7.5 0 0 1-12.8 5.3"/><path fill="none" stroke="#1C3AA9" stroke-width="2.4" stroke-linecap="round" d="M4.5 12a7.5 7.5 0 0 1 12.8-5.3"/><path fill="#1C3AA9" d="M17.8 3.2v5.1h-5.1z"/><path fill="#4A90E2" d="M6.2 20.8v-5.1h5.1z"/><circle cx="12" cy="12" r="2" fill="#ABABAB"/>"##,
        r##"<rect x="3" y="3" width="18" height="18" rx="4" fill="#0074BF"/><path fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" d="M9 7.5v9M15 7.5v9M9 12h6"/>"##,
        r##"<rect x="3" y="4" width="18" height="16" rx="3" fill="#94a3b8" fill-opacity=".25" stroke="#94a3b8" stroke-width="1.5"/><path fill="none" stroke="#94a3b8" stroke-width="1.8" stroke-linecap="round" d="M7 14.5l2.5-3 2.5 3 2-2 3 3"/><circle cx="15.5" cy="8.5" r="1.4" fill="#94a3b8"/>"##,
    ]
    .map(|shapes| {
        let svg = format!(r#"<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72" viewBox="0 0 24 24">{shapes}</svg>"#);
        Arc::new(Image::from_bytes(ImageFormat::Svg, svg.into_bytes()))
    })
});

pub fn vendor_mark(vendor: &str, size: f32) -> Img {
    let ix = ["cloudflare", "google", "hcaptcha"].iter().position(|v| *v == vendor).unwrap_or(3);
    img(MARKS[ix].clone()).size(css(size)).flex_none()
}

/// The small "open in browser" arrow next to something that has a page.
pub fn open_page_button(id: String, url: &str, label: &'static str, p: UiPalette) -> Option<impl IntoElement> {
    let url = url.to_string();
    is_web(&url).then(|| {
        div()
            .id(SharedString::from(id))
            .observe()
            .role(Role::Button)
            .reachable(p)
            .aria_label(label)
            .flex_none()
            .p(css(4.0))
            .rounded(px(5.0))
            .hover(move |s| s.bg(p.accent_soft))
            .tooltip(hint(format!("{label}: {url}")))
            .on_click(move |_, _, cx| {
                cx.stop_propagation();
                crate::opener::browse(&url, cx);
            })
            .child(icon(ic::EXTERNAL_LINK, 13.0, p.fg_accent))
    })
}

/// Links come from websites, so nothing but a web address may reach the system's opener.
pub fn is_web(url: &str) -> bool {
    url.starts_with("https://") || url.starts_with("http://")
}

fn fact(label: &'static str, value: String, ink: Rgba, p: UiPalette) -> Div {
    div()
        .max_w(css(320.0))
        .px(css(8.0))
        .py(css(2.0))
        .rounded(px(6.0))
        .bg(p.bg_surface_2)
        .border_1()
        .border_color(p.border_subtle)
        .flex()
        .flex_row()
        .gap(css(4.0))
        .text_size(css(10.5))
        .child(div().flex_none().text_color(p.fg_subtle).child(label))
        .child(div().min_w_0().truncate().font_weight(FontWeight::MEDIUM).text_color(ink).child(value))
}

/// Everything the engine recorded about one download, oldest first.
pub fn timeline_view(id: &str, timeline: &Value, p: UiPalette) -> Div {
    let captchas = &timeline["captchas"];
    let (total, failed) = (captchas["total"].as_u64().unwrap_or(0), captchas["failed"].as_u64().unwrap_or(0));
    let solved = if total > 0 { fill("exploreExt.activityCaptchasSolved", &[("solved", &captchas["solved"].as_u64().unwrap_or(0).to_string()), ("total", &total.to_string())]) } else { t("exploreExt.activityNone").into() };
    let ink = if failed > 0 { p.warning } else if total > 0 { p.success } else { p.fg_strong };
    let hops = timeline["shortlink_hops"].as_u64().map_or(UNKNOWN.into(), |n| n.to_string());
    let facts = div()
        .flex()
        .flex_row()
        .flex_wrap()
        .gap(css(8.0))
        .child(fact(t("exploreExt.activityTotalTime"), fmt_duration(timeline["duration_seconds"].as_f64()), p.fg_strong, p))
        .child(fact(t("exploreExt.activityCaptchas"), solved, ink, p))
        .child(fact(t("exploreExt.activityShortlinkHops"), hops, p.fg_strong, p))
        .children(timeline["stalled_at"].as_str().map(|at| fact(t("exploreExt.activityStalledAt"), at.into(), p.warning, p)))
        .children(timeline["error"].as_str().map(|e| fact(t("exploreExt.activityError"), e.into(), p.danger, p)));

    let events = timeline["events"].as_array().map_or(&[][..], Vec::as_slice);
    let origin = timeline["started_at"].as_f64().or_else(|| events.first()?["at"].as_f64()).unwrap_or(0.0);
    let mut steps = div().ml(css(8.0)).border_l_1().border_color(p.border).flex().flex_col().gap(css(5.0));
    for (ix, event) in events.iter().enumerate() {
        steps = steps.child(step(&format!("{id}-{ix}"), event, origin, p));
    }
    if events.is_empty() {
        steps = div().text_size(css(11.0)).text_color(p.fg_subtle).child(t("exploreExt.activityNoRecorded"));
    }
    div().flex().flex_col().gap(css(8.0)).child(facts).child(steps)
}

fn step(id: &str, event: &Value, origin: f64, p: UiPalette) -> Div {
    let title = event["title"].as_str().unwrap_or(UNKNOWN).to_string();
    let glyph = match event["kind"].as_str() {
        Some("stage") => ic::CHEVRON_RIGHT,
        Some("shortlink") => ic::LINK,
        Some("provider") => ic::DOWNLOAD,
        _ => ic::ALERT_TRIANGLE,
    };
    let captcha = &event["captcha"];
    let mark = match captcha["vendor"].as_str() {
        Some(vendor) => vendor_mark(vendor, 14.0).into_any_element(),
        None => icon(glyph, 13.0, tone_ink(event, p.fg_subtle, p)).into_any_element(),
    };
    let detail = event["detail"].as_str().filter(|d| event["kind"] != "stage" && *d != title);
    let since = event["at"].as_f64().map(|at| (at - origin).max(0.0));
    let line = div()
        .flex()
        .flex_row()
        .items_center()
        .gap(css(8.0))
        .min_w_0()
        .child(div().flex_none().w(css(48.0)).flex().justify_end().child(mono(format!("+{}", fmt_duration(since)), 9.5, p.fg_faint)))
        .child(mark)
        .child(div().min_w_0().truncate().text_size(css(11.0)).text_color(tone_ink(event, p.fg_secondary, p)).child(title.clone()))
        .children((event["stalled"] == true).then(|| {
            div().flex_none().px(css(4.0)).rounded(px(3.0)).bg(Rgba { a: 0.2, ..p.warning }).text_size(css(9.0)).text_color(p.warning).child(t("exploreExt.activityStalledBadge"))
        }))
        .children(event["duration_seconds"].as_f64().map(|s| mono(fmt_duration(Some(s)), 10.0, p.fg_subtle)))
        .children(open_page_button(
            format!("timeline-page-{id}"),
            captcha["page_url"].as_str().unwrap_or_default(),
            t("exploreExt.activityOpenCaptchaPage"),
            p,
        ));
    div()
        .relative()
        .pl(css(16.0))
        .child(div().absolute().left(px(-5.0)).top(css(4.0)).size(px(9.0)).rounded_full().bg(tone_ink(event, p.fg_subtle, p)))
        .child(line)
        .children(detail.map(|d| div().ml(css(56.0)).truncate().text_size(css(10.0)).text_color(p.fg_subtle).child(d.to_string())))
}

#[cfg(test)]
mod tests {
    use super::{fmt_duration, fmt_when, is_web};

    #[test]
    fn times_read_like_the_current_app() {
        for (seconds, text) in [(0.0, "0ms"), (0.25, "250ms"), (4.21, "4.2s"), (42.4, "42s"), (125.0, "2m 5s"), (7260.0, "2h 1m")] {
            assert_eq!(fmt_duration(Some(seconds)), text);
        }
        assert_eq!(fmt_duration(None), "—");
        assert_eq!(fmt_when(Some(1000.0), 1030.0), "just now");
        assert_eq!(fmt_when(Some(1000.0), 1000.0 + 7300.0), "2h ago");
        assert_eq!(fmt_when(None, 5.0), "—");
        assert!(is_web("https://a.test/x") && !is_web("file:///c:/x") && !is_web("javascript:1"));
    }
}
