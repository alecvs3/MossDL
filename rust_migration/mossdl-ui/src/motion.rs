//! How things move: the short fades of `src/figma/index.css`, and values that glide to what the engine last said.
//! All of it stands still when Windows' "Animation effects" is off.

use std::time::{Duration, Instant};

use gpui_kit::base::{apply_system_reduce_motion, set_reduce_motion_preference, transition, Easing, ReduceMotionPreference, Transition};
use gpui_kit::*;

use crate::icons::{ic, icon};
use crate::theme::css;

/// Overrides Windows for checks: `1` stands still, `0` moves.
const OVERRIDE: &str = "MOSSDL_REDUCE_MOTION";
/// The width of a progress bar in the current app: `width 0.4s linear`. Here it is the shortest glide.
const GLIDE: Duration = Duration::from_millis(400);
/// The last stretch: nothing that is marked as complete may still read 75%.
const ARRIVE: Duration = Duration::from_millis(150);

/// Call on each draw: Windows is asked again when the window comes to the front.
pub fn follow_windows(was_active: &mut Option<bool>, window: &Window, cx: &mut App) {
    let active = window.is_window_active();
    let before = was_active.replace(active);
    if before.is_none() {
        match std::env::var(OVERRIDE).as_deref() {
            Ok("1") => set_reduce_motion_preference(ReduceMotionPreference::Reduce, cx),
            Ok("0") => set_reduce_motion_preference(ReduceMotionPreference::Allow, cx),
            _ => {}
        }
    } else if active && before == Some(false) {
        apply_system_reduce_motion(cx);
    }
}

/// `el` fades in and rises by `rise`, as dialogs and messages do. A new `id` plays it again.
pub fn arrive<E>(el: E, id: impl Into<ElementId>, ms: u64, rise: Rems) -> AnimationElement<E>
where
    E: IntoElement + Styled + 'static,
{
    let motion = Animation::new(Duration::from_millis(ms)).with_easing(ease_out_quint());
    el.with_animation(id, motion, move |el, t| el.opacity(t.max(0.05)).mt(rise * (1.0 - t)).mb(rise * (t - 1.0)))
}

/// The other way round. The caller takes the element away afterwards.
pub fn leave<E>(el: E, id: impl Into<ElementId>, ms: u64, sink: Rems) -> AnimationElement<E>
where
    E: IntoElement + Styled + 'static,
{
    el.with_animation(id, Animation::new(Duration::from_millis(ms)), move |el, t| el.opacity(1.0 - t).mt(sink * t).mb(sink * -t))
}

/// The last value reported, when it came, and how long the way to it takes.
#[derive(Clone, Copy)]
struct Paced {
    reported: f32,
    came: Instant,
    time: Duration,
}

/// As long as the reports are apart, and a little longer, so that the next one comes before it stands still.
fn pace(apart: Duration) -> Duration {
    // After a pause or a stall the distance says nothing.
    if apart > Duration::from_millis(2500) { GLIDE } else { (apart * 23 / 20).clamp(GLIDE, Duration::from_millis(1800)) }
}

/// Where a value is drawn on its way up to `reported`. It never passes that, falls at once and reaches 100% quickly.
pub fn glide(id: impl Into<ElementId>, reported: f32, window: &mut Window, cx: &mut App) -> f32 {
    let id = id.into();
    let now = cx.background_executor().now();
    let state = window.use_keyed_state((id.clone(), "last-reported"), cx, |_, _| Paced { reported, came: now, time: GLIDE });
    let mut last = *state.read(cx);
    if last.reported != reported {
        let time = match reported {
            fell if fell < last.reported => Duration::ZERO,
            100.0 => ARRIVE,
            _ => pace(now.saturating_duration_since(last.came)),
        };
        last = Paced { reported, came: now, time };
        state.update(cx, |state, _| *state = last);
    }
    let time = last.time;
    transition((id, "glide"), reported, Transition::new(time).easing(Easing::Linear), window, cx).min(reported)
}

/// `transition: left/transform 0.12s ease` of the switches and arrows in the current app.
const FLIP: Duration = Duration::from_millis(120);

/// 0 to 1 and back while something is switched on or off.
fn flip(id: SharedString, on: bool, ms: Duration, window: &mut Window, cx: &mut App) -> f32 {
    let end = if on { 1.0 } else { 0.0 };
    let policy = Transition::new(ms).easing(Easing::EaseInOut);
    transition((ElementId::from(id), "flip"), end, policy, window, cx)
}

fn between(from: Rgba, to: Rgba, t: f32) -> Rgba {
    let mix = |a: f32, b: f32| a + (b - a) * t;
    Rgba { r: mix(from.r, to.r), g: mix(from.g, to.g), b: mix(from.b, to.b), a: mix(from.a, to.a) }
}

/// A switch whose knob slides over. `id` must be its own on the page. Colours are (off, on).
#[derive(IntoElement)]
pub struct Knob {
    pub id: SharedString,
    pub on: bool,
    pub size: (f32, f32),
    pub knob: f32,
    pub track: (Rgba, Rgba),
    pub ink: (Rgba, Rgba),
    pub time: Duration,
}

impl RenderOnce for Knob {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let t = flip(self.id, self.on, self.time, window, cx);
        let (w, h) = self.size;
        let gap = (h - self.knob) / 2.0;
        let left = gap + (w - self.knob - 2.0 * gap) * t;
        let knob = div().absolute().top(css(gap)).left(css(left)).size(css(self.knob)).rounded_full().bg(between(self.ink.0, self.ink.1, t));
        let track = div().relative().flex_none().w(css(w)).h(css(h)).rounded_full().bg(between(self.track.0, self.track.1, t));
        track.child(if self.knob > 12.0 { knob.shadow_sm() } else { knob })
    }
}

/// The arrow of something that opens: it points right and turns down.
#[derive(IntoElement)]
pub struct Arrow {
    id: SharedString,
    open: bool,
    size: f32,
    ink: Rgba,
}

pub fn arrow(id: impl Into<SharedString>, open: bool, size: f32, ink: Rgba) -> Arrow {
    Arrow { id: id.into(), open, size, ink }
}

impl RenderOnce for Arrow {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let turn = flip(self.id, self.open, FLIP, window, cx) * 0.25;
        icon(ic::CHEVRON_RIGHT, self.size, self.ink).with_transformation(Transformation::rotate(percentage(turn)))
    }
}

/// The filled part of a bar as wide as its parent.
#[derive(IntoElement)]
pub struct Fill {
    pub id: SharedString,
    pub percent: f32,
    pub color: Rgba,
    pub round: bool,
}

impl RenderOnce for Fill {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let percent = glide(self.id, self.percent.clamp(0.0, 100.0), window, cx);
        let fill = div().h_full().w(relative(percent / 100.0)).bg(self.color);
        if self.round { fill.rounded_full() } else { fill }
    }
}

/// A number that counts up to the last one reported, in step with its bar.
#[derive(IntoElement)]
pub struct Count {
    id: SharedString,
    reported: u64,
    look: Div,
    text: Box<dyn Fn(u64) -> String>,
}

pub fn count(id: String, reported: u64, look: Div, text: impl Fn(u64) -> String + 'static) -> Count {
    Count { id: id.into(), reported, look, text: Box::new(text) }
}

impl RenderOnce for Count {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        // f32 rounds large numbers, so the end is taken from the engine's own number.
        let drawn = glide(self.id, self.reported as f32, window, cx);
        let drawn = if drawn >= self.reported as f32 { self.reported } else { (drawn as u64).min(self.reported) };
        self.look.child((self.text)(drawn))
    }
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;
    use std::rc::Rc;
    use std::time::Duration;

    use super::{flip, glide, FLIP};
    use gpui_kit::{div, Context, IntoElement, Render, TestAppContext, VisualTestContext, Window};

    struct Bar(f32, Rc<Cell<f32>>);
    impl Render for Bar {
        fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
            self.1.set(glide("bar", self.0, window, cx));
            div()
        }
    }

    struct Switch(bool, Rc<Cell<f32>>);
    impl Render for Switch {
        fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
            self.1.set(flip("switch".into(), self.0, FLIP, window, cx));
            div()
        }
    }

    #[gpui_kit::test]
    fn a_switch_slides_over_instead_of_jumping(cx: &mut TestAppContext) {
        let drawn = Rc::new(Cell::new(0.0));
        let window = cx.add_window(|_, _| Switch(false, drawn.clone()));
        let switch = window.root(cx).unwrap();
        let cx = &mut VisualTestContext::from_window(window.into(), cx);
        let after = |cx: &mut VisualTestContext, on: bool, ms: u64| {
            cx.executor().advance_clock(Duration::from_millis(ms));
            switch.update(cx, |switch, cx| {
                switch.0 = on;
                cx.notify();
            });
            cx.run_until_parked();
            drawn.get()
        };
        assert_eq!(after(cx, true, 0), 0.0);
        let half = after(cx, true, 60);
        assert!((0.2..=0.8).contains(&half), "{half}");
        assert_eq!(after(cx, true, 100), 1.0);
        cx.update(|_, cx| cx.set_reduce_motion(true));
        assert_eq!(after(cx, false, 0), 0.0, "at once when Windows asks for less motion");
    }

    #[gpui_kit::test]
    fn a_bar_glides_up_never_past_the_report_and_stands_still_when_asked(cx: &mut TestAppContext) {
        let drawn = Rc::new(Cell::new(0.0));
        let window = cx.add_window(|_, _| Bar(10.0, drawn.clone()));
        let bar = window.root(cx).unwrap();
        let cx = &mut VisualTestContext::from_window(window.into(), cx);
        let report = |cx: &mut VisualTestContext, percent: f32| {
            bar.update(cx, |bar, cx| {
                bar.0 = percent;
                cx.notify();
            });
            cx.run_until_parked();
            drawn.get()
        };
        let later = |cx: &mut VisualTestContext, ms: u64| cx.executor().advance_clock(Duration::from_millis(ms));
        assert_eq!(report(cx, 10.0), 10.0, "the first value is there at once");
        assert_eq!(report(cx, 30.0), 10.0);
        later(cx, 200);
        let half = report(cx, 30.0);
        assert!((19.0..=21.0).contains(&half), "{half}");
        // The next report comes before the end: it goes on from where it is drawn.
        assert!((report(cx, 50.0) - half).abs() < 0.5);
        later(cx, 5000);
        assert_eq!(report(cx, 50.0), 50.0);
        assert_eq!(report(cx, 5.0), 5.0, "a download that starts again does not run backwards");
        cx.update(|_, cx| cx.set_reduce_motion(true));
        assert_eq!(report(cx, 90.0), 90.0);
    }

    #[gpui_kit::test]
    fn a_bar_does_not_stop_between_reports(cx: &mut TestAppContext) {
        let drawn = Rc::new(Cell::new(0.0));
        let window = cx.add_window(|_, _| Bar(0.0, drawn.clone()));
        let bar = window.root(cx).unwrap();
        let cx = &mut VisualTestContext::from_window(window.into(), cx);
        for apart in [500_u64, 1000] {
            for report in 1..=8 {
                let start = bar.read_with(cx, |bar, _| bar.0) + 5.0;
                for _ in 0..apart / 50 {
                    let before = drawn.get();
                    bar.update(cx, |bar, cx| {
                        bar.0 = start;
                        cx.notify();
                    });
                    cx.run_until_parked();
                    // The first reports teach it how far apart they come.
                    let moved = drawn.get() - before;
                    assert!(report < 4 || (0.05..1.2).contains(&moved), "{apart} ms apart, report {report}: {moved}");
                    assert!(drawn.get() <= start);
                    cx.executor().advance_clock(Duration::from_millis(50));
                }
            }
        }
        // Complete: no slow last stretch, whatever the reports taught it.
        bar.update(cx, |bar, cx| {
            bar.0 = 100.0;
            cx.notify();
        });
        cx.run_until_parked();
        cx.executor().advance_clock(super::ARRIVE);
        bar.update(cx, |_, cx| cx.notify());
        cx.run_until_parked();
        assert_eq!(drawn.get(), 100.0);
    }
}
