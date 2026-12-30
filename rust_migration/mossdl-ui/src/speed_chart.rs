//! The speed of one download over the last minutes, from what the engine reported. As `TransferSpeedChart.tsx`.

use std::cell::Cell;
use std::collections::VecDeque;
use std::rc::Rc;
use std::time::{Duration, Instant};

use gpui_kit::base::{transition, Easing, Transition};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::i18n::t;
use crate::motion::glide;
use crate::speed_curve::{on_show, top_of, trace};
use crate::local_format::{format_seconds, format_speed_tick};
use crate::theme::{format_speed, UiPalette, MONO_FONT};

/// How many reports are kept of each download.
const KEPT: usize = 240;

/// The speeds reported for one download.
#[derive(Default)]
pub struct SpeedLog {
    pub speeds: VecDeque<f32>,
    times: VecDeque<Instant>,
    /// Reports that were let go, so that a place in the chart keeps its number.
    dropped: usize,
}

impl SpeedLog {
    pub fn add(&mut self, speed: f32) {
        self.speeds.push_back(speed);
        self.times.push_back(Instant::now());
        if self.speeds.len() > KEPT {
            self.speeds.pop_front();
            self.times.pop_front();
            self.dropped += 1;
        }
    }

    /// Seconds between a report and the last one.
    fn before_last(&self, at: usize) -> u64 {
        let (Some(then), Some(last)) = (self.times.get(at), self.times.back()) else { return 0 };
        last.saturating_duration_since(*then).as_secs_f32().round() as u64
    }

    pub fn when(&self, at: usize) -> String {
        match self.before_last(at) {
            0 => t("shellExt.chartNow").into(),
            seconds => format!("-{}", format_seconds(seconds)),
        }
    }
}

/// Highest speed, and the average of the moments in which something arrived.
pub fn peak_and_average(speeds: &[f32]) -> (f32, f32) {
    let moving: Vec<f32> = speeds.iter().copied().filter(|speed| *speed > 0.0).collect();
    let average = if moving.is_empty() { 0.0 } else { moving.iter().sum::<f32>() / moving.len() as f32 };
    (moving.iter().copied().fold(0.0, f32::max), average)
}

/// The sample under the pointer, for a chart drawn at `area`.
pub fn sample_at(area: Bounds<Pixels>, x: Pixels, count: usize) -> Option<usize> {
    if count < 2 || area.size.width <= px(0.0) {
        return None;
    }
    let along = ((x - area.left()) / area.size.width).clamp(0.0, 1.0);
    Some((along * (count - 1) as f32).round() as usize)
}

/// The drawing, without its heading. New reports slide in from the right.
#[derive(IntoElement)]
pub struct SpeedChart {
    id: SharedString,
    speeds: Vec<f32>,
    dropped: usize,
    marked: Option<(usize, String)>,
    /// Receives where the chart was drawn, for [`sample_at`].
    area: Rc<Cell<Bounds<Pixels>>>,
    running: bool,
    p: UiPalette,
}

impl SpeedChart {
    pub fn new(id: &str, log: &SpeedLog, marked: Option<usize>, area: Rc<Cell<Bounds<Pixels>>>, running: bool, p: UiPalette) -> Self {
        let marked = marked.map(|at| (at, log.when(at)));
        Self { id: format!("speed-{id}").into(), speeds: log.speeds.iter().copied().collect(), dropped: log.dropped, marked, area, running, p }
    }
}

impl RenderOnce for SpeedChart {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let p = self.p;
        let (peak, average) = peak_and_average(&self.speeds);
        let last = self.speeds.len().saturating_sub(1);
        let grow = Transition::new(Duration::from_millis(350)).easing(Easing::EaseInOut);
        let top = transition((ElementId::from(self.id.clone()), "top"), top_of(peak), grow, window, cx).max(1.0);
        // The curve runs on evenly from report to report, and stops at the last one.
        let head = glide((ElementId::from(self.id.clone()), "head"), (self.dropped + last) as f32, window, cx) - self.dropped as f32;
        let from = (head - (KEPT - 2) as f32).max(0.0);
        let points = on_show(&self.speeds, from, head);
        let height = move |speed: f32| 1.0 - (speed / top).clamp(0.0, 1.0);

        let (area, drawn, ends) = (self.area.clone(), points.clone(), points.last().copied());
        let curve = canvas(
            move |bounds, _, _| area.set(bounds),
            move |bounds, _, window, _| {
                let (mut line, mut under) = (PathBuilder::stroke(px(1.85)), PathBuilder::fill());
                trace(&drawn, top, bounds, &mut line, &mut under);
                let fade = linear_gradient(
                    180.0,
                    linear_color_stop(Rgba { a: 0.26, ..p.fg_accent }, 0.0),
                    linear_color_stop(Rgba { a: 0.0, ..p.fg_accent }, 1.0),
                );
                let level = bounds.top() + bounds.size.height * height(average);
                let mut dashes = PathBuilder::stroke(px(1.0)).dash_array(&[px(3.0), px(4.0)]);
                dashes.move_to(point(bounds.left(), level));
                dashes.line_to(point(bounds.right(), level));
                let paths = [(under.build(), fade), (dashes.build(), Rgba { a: 0.25, ..p.fg_accent }.into()), (line.build(), p.fg_accent.into())];
                for (path, ink) in paths {
                    match path {
                        Ok(path) => window.paint_path(path, ink),
                        Err(error) => eprintln!("[mossdl-ui] speed chart not drawn: {error}"),
                    }
                }
            },
        )
        .size_full();

        let grid = |at: f32| div().absolute().left_0().right_0().top(relative(at)).h(px(1.0)).bg(p.surface(5.0));
        let tick = |text: String, ink: Rgba| {
            div()
                .absolute()
                .mt(px(-7.0))
                .px(px(5.0))
                .py(px(2.0))
                .rounded(px(4.0))
                .bg(Rgba { a: 0.72, ..p.bg_modal })
                .font_family(MONO_FONT)
                .text_size(px(9.5))
                .line_height(px(10.0))
                .text_color(ink)
                .child(text)
        };
        let dot = |size: f32| div().absolute().size(px(size)).ml(px(-size / 2.0)).mt(px(-size / 2.0)).rounded_full();
        let mut plot = div().relative().size_full().children([0.0, 0.5, 1.0].map(grid)).child(div().absolute().inset_0().child(curve));
        plot = plot.child(tick(format_speed_tick(top_of(peak) as f64), p.ink(40)).left(px(8.0)).top_0());
        plot = plot.child(tick(format_speed_tick(top_of(peak) as f64 / 2.0), p.ink(40)).left(px(8.0)).top(relative(0.5)));
        plot = plot.child(tick(t("shellExt.chartAvgShort").into(), Rgba { a: 0.6, ..p.fg_accent }).right(px(8.0)).top(relative(height(average))));

        let marked = self.marked.and_then(|(at, when)| Some((at, *self.speeds.get(at)?, when)));
        if let Some((at, speed, when)) = marked {
            let along = if head > from { ((at as f32 - from) / (head - from)).clamp(0.0, 1.0) } else { 1.0 };
            let up = height(speed);
            plot = plot
                .child(div().absolute().top_0().bottom_0().left(relative(along)).w(px(1.0)).bg(p.ink(35)))
                .child(dot(15.0).left(relative(along)).top(relative(up)).bg(Rgba { a: 0.2, ..p.fg_accent }))
                .child(dot(7.0).left(relative(along)).top(relative(up)).bg(p.fg_accent))
                .child(told(speed, average, when, p).top(relative(up.min(0.6))).map(|told| {
                    // Beside the line, on the side with room.
                    if along > 0.62 { told.right(relative(1.0 - along)).mr(px(10.0)) } else { told.left(relative(along)).ml(px(10.0)) }
                }));
        } else if let Some((_, speed)) = ends {
            let up = height(speed);
            if self.running {
                let beat = Animation::new(Duration::from_millis(1900)).repeat().with_easing(ease_out_quint());
                plot = plot.child(div().absolute().right_0().top(relative(up)).with_animation("chart-beacon", beat, move |spot, t| {
                    spot.child(dot(7.0 + 15.0 * t).bg(Rgba { a: 0.5 * (1.0 - t), ..p.fg_accent }))
                }));
            }
            plot = plot.child(div().absolute().right_0().top(relative(up)).child(dot(7.0).bg(p.fg_accent).border_1().border_color(p.bg_modal)));
        }
        div().size_full().overflow_hidden().pt(px(10.0)).pr(px(6.0)).pb(px(2.0)).child(plot)
    }
}

/// The box beside the pointer: speed, when, and how that compares with the average.
fn told(speed: f32, average: f32, when: String, p: UiPalette) -> Div {
    let apart = if average > 0.0 { ((speed - average) / average * 100.0).round() as i32 } else { 0 };
    let compared = (apart.abs() >= 2).then(|| {
        let ink = if apart > 0 { p.fg_accent } else { p.ink(50) };
        div().text_size(px(9.5)).text_color(ink).child(format!("{apart:+}% {}", t("shellExt.chartVsAvg")))
    });
    div()
        .absolute()
        .min_w(px(106.0))
        .px(px(8.0))
        .py(px(5.0))
        .rounded(px(6.0))
        .bg(Rgba { a: 0.96, ..p.bg_modal })
        .border_1()
        .border_color(p.border_strong)
        .shadow_md()
        .font_family(MONO_FONT)
        .whitespace_nowrap()
        .line_height(px(14.0))
        .child(
            div()
                .flex()
                .flex_row()
                .justify_between()
                .gap(px(8.0))
                .child(div().text_size(px(11.0)).font_weight(FontWeight::BOLD).text_color(p.fg_primary).child(format_speed(speed as f64)))
                .child(div().text_size(px(9.5)).text_color(p.ink(40)).child(when)),
        )
        .children(compared)
}

#[cfg(test)]
mod tests {
    use super::{peak_and_average, sample_at, SpeedLog, KEPT};
    use gpui_kit::{point, px, size, Bounds};

    #[test]
    fn pauses_do_not_lower_the_average() {
        assert_eq!(peak_and_average(&[0.0, 10.0, 0.0, 30.0]), (30.0, 20.0));
        assert_eq!(peak_and_average(&[0.0, 0.0]), (0.0, 0.0));
    }

    #[test]
    fn only_the_last_minutes_are_kept_and_counted() {
        let mut log = SpeedLog::default();
        (0..KEPT + 3).for_each(|n| log.add(n as f32));
        assert_eq!((log.speeds.len(), log.dropped, log.speeds[0]), (KEPT, 3, 3.0));
        assert_eq!(log.when(KEPT - 1), "Now");
    }

    #[test]
    fn the_pointer_finds_the_nearest_sample() {
        let area = Bounds::new(point(px(100.0), px(0.0)), size(px(200.0), px(50.0)));
        let found: Vec<_> = [90.0, 100.0, 199.0, 260.0, 400.0].map(|x| sample_at(area, px(x), 5)).into_iter().flatten().collect();
        assert_eq!(found, [0, 0, 2, 3, 4]);
        assert_eq!(sample_at(area, px(150.0), 1), None);
    }
}
