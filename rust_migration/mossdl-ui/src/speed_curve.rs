//! The shape of the speed chart, as `src/lib/chartMath.ts`: a round top value and a curve that never overshoots.

use gpui_kit::{px, point, Bounds, PathBuilder, Pixels};

const STEPS: [f32; 27] = [
    1.0, 2.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 75.0, 100.0, 125.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0, 750.0,
    1000.0, 1500.0, 2000.0, 5000.0, 10000.0, 20000.0,
];
const SMALL_STEPS: [f32; 9] = [10.0, 20.0, 50.0, 100.0, 200.0, 250.0, 500.0, 750.0, 1000.0];
const HEADROOM: f32 = 1.18;
const KB: f32 = 1024.0;

/// The round speed at the top of the chart, in bytes a second.
pub fn top_of(peak: f32) -> f32 {
    let wanted = peak.max(0.0) * HEADROOM;
    let (steps, unit): (&[f32], f32) = if wanted < KB * KB { (&SMALL_STEPS, KB) } else { (&STEPS, KB * KB) };
    let step = steps.iter().copied().find(|step| step * unit >= wanted);
    step.or(steps.last().copied()).unwrap_or(1.0) * unit
}

/// Slopes for a curve that stays between its points (Fritsch and Carlson).
fn slopes(points: &[(f32, f32)]) -> Vec<f32> {
    let rise: Vec<f32> = points.windows(2).map(|two| (two[1].1 - two[0].1) / (two[1].0 - two[0].0).max(f32::EPSILON)).collect();
    let (Some(first), Some(last)) = (rise.first(), rise.last()) else { return vec![0.0; points.len()] };
    let mut slope = vec![*first];
    slope.extend(rise.windows(2).map(|two| if two[0] * two[1] <= 0.0 { 0.0 } else { (two[0] + two[1]) / 2.0 }));
    slope.push(*last);
    for (at, rise) in rise.iter().enumerate() {
        if *rise == 0.0 {
            slope[at] = 0.0;
            slope[at + 1] = 0.0;
            continue;
        }
        let steep = (slope[at] / rise).hypot(slope[at + 1] / rise);
        if steep > 3.0 {
            slope[at] *= 3.0 / steep;
            slope[at + 1] *= 3.0 / steep;
        }
    }
    slope
}

/// The part of `speeds` on show: from sample `from` to `head`, both between two samples while they move.
/// Gives places along the chart (0 to 1) and speeds.
pub fn on_show(speeds: &[f32], from: f32, head: f32) -> Vec<(f32, f32)> {
    let Some(last) = speeds.len().checked_sub(1) else { return Vec::new() };
    let head = head.clamp(0.0, last as f32);
    let from = from.clamp(0.0, head);
    let along = |at: f32| if head > from { (at - from) / (head - from) } else { 1.0 };
    let whole = head.floor() as usize;
    let mut points: Vec<_> = (from.floor() as usize..=whole).map(|at| (along(at as f32), speeds[at])).collect();
    let past = head - whole as f32;
    if past > 0.001 {
        points.push((1.0, speeds[whole] + (speeds[(whole + 1).min(last)] - speeds[whole]) * past));
    }
    points
}

/// Adds the curve through `points` (as from [`on_show`]) to the line and to the area under it.
pub fn trace(points: &[(f32, f32)], top: f32, area: Bounds<Pixels>, line: &mut PathBuilder, under: &mut PathBuilder) {
    let (width, height) = (f32::from(area.size.width), f32::from(area.size.height));
    let places: Vec<(f32, f32)> = points.iter().map(|(x, speed)| (x * width, height * (1.0 - (speed / top).clamp(0.0, 1.0)))).collect();
    let at = |x: f32, y: f32| point(area.left() + px(x), area.top() + px(y));
    let (Some(first), Some(last)) = (places.first(), places.last()) else { return };
    line.move_to(at(first.0, first.1));
    under.move_to(at(first.0, height));
    under.line_to(at(first.0, first.1));
    let slope = slopes(&places);
    for (n, two) in places.windows(2).enumerate() {
        let third = (two[1].0 - two[0].0) / 3.0;
        let a = at(two[0].0 + third, two[0].1 + slope[n] * third);
        let b = at(two[1].0 - third, two[1].1 - slope[n + 1] * third);
        let to = at(two[1].0, two[1].1);
        line.cubic_bezier_to(to, a, b);
        under.cubic_bezier_to(to, a, b);
    }
    under.line_to(at(last.0, height));
    under.close();
}

#[cfg(test)]
mod tests {
    use super::{on_show, slopes, top_of};

    const MB: f32 = 1024.0 * 1024.0;

    #[test]
    fn the_top_is_round_and_above_the_peak() {
        assert_eq!(top_of(46.3 * MB), 60.0 * MB);
        assert_eq!(top_of(300.0 * 1024.0), 500.0 * 1024.0);
        assert_eq!(top_of(MB), 2.0 * MB);
        assert_eq!(top_of(0.0), 10.0 * 1024.0);
    }

    #[test]
    fn the_curve_does_not_overshoot() {
        let slope = slopes(&[(0.0, 5.0), (1.0, 5.0), (2.0, 0.0), (3.0, 0.0), (4.0, 9.0)]);
        assert_eq!(&slope[..4], &[0.0, 0.0, 0.0, 0.0], "flat parts and turning points stay flat");
    }

    #[test]
    fn a_new_speed_slides_in_and_none_is_made_up() {
        assert_eq!(on_show(&[0.0, 10.0, 30.0], 0.0, 1.0), [(0.0, 0.0), (1.0, 10.0)]);
        assert_eq!(on_show(&[0.0, 10.0, 30.0], 0.0, 1.5).last(), Some(&(1.0, 20.0)));
        assert_eq!(on_show(&[0.0, 10.0, 30.0], 0.0, 9.0).last(), Some(&(1.0, 30.0)), "never past the last report");
        assert_eq!(on_show(&[0.0, 10.0, 30.0], 0.5, 2.0)[0].0, -1.0 / 3.0, "it leaves on the left");
        assert!(on_show(&[], 0.0, 0.0).is_empty());
    }
}
