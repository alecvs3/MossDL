//! P3 Seeded Property-Based Stateful UI Fuzzer through Production `Root`.
//!
//! Drives 240 randomized real-input user gestures (pointer clicks, keyboard
//! shortcuts, theme switches, zoom steps, modal opens/closes, settings tab
//! switches, viewport resizes) and asserts layout + state invariants at every
//! single step. On failure, prints the exact reproducible step trace.

use gpui_kit::component::Root;
use gpui_kit::{px, size, AppContext, Entity, Modifiers, TestAppContext, VisualTestContext};
use mossdl_ui::seed::demo_model;
use mossdl_ui::shell_view::MossdlAppView;

struct XorShift64(u64);

impl XorShift64 {
    fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }
    fn pick(&mut self, max: usize) -> usize {
        (self.next_u64() as usize) % max
    }
}

fn draw(cx: &mut VisualTestContext) {
    cx.run_until_parked();
    cx.update(|window, cx| window.draw(cx).clear(cx));
    cx.run_until_parked();
}

fn run_fuzz_seed(cx: &mut TestAppContext, seed: u64, steps: usize) {
    cx.update(|cx| gpui_kit::init(cx));
    let mut app_view: Option<Entity<MossdlAppView>> = None;
    let (_, vcx) = cx.add_window_view(|window, cx| {
        let view = cx.new(|cx| MossdlAppView::new(demo_model(false), cx));
        app_view = Some(view.clone());
        Root::new(view, window, cx)
    });
    let view = app_view.unwrap();

    let mut cur_w = 1280.0_f32;
    let mut cur_h = 820.0_f32;
    vcx.simulate_resize(size(px(cur_w), px(cur_h)));
    draw(vcx);

    let mut rng = XorShift64(seed);
    let mut trace: Vec<String> = Vec::with_capacity(steps);

    for step in 0..steps {
        let op = rng.pick(14);
        let desc = match op {
            0 => {
                if let Some(b) = vcx.debug_bounds("dl-row-0") {
                    vcx.simulate_click(b.center(), Modifiers::default());
                    "click(dl-row-0)".to_string()
                } else {
                    "skip(dl-row-0)".to_string()
                }
            }
            1 => {
                if let Some(b) = vcx.debug_bounds("dl-row-1") {
                    let secondary = vcx.update(|_, cx| Modifiers::secondary_key(cx));
                    vcx.simulate_click(b.center(), secondary);
                    "ctrl_click(dl-row-1)".to_string()
                } else {
                    "skip(dl-row-1)".to_string()
                }
            }
            2 => {
                if let Some(b) = vcx.debug_bounds("dl-row-2") {
                    vcx.simulate_click(b.center(), Modifiers::shift());
                    "shift_click(dl-row-2)".to_string()
                } else {
                    "skip(dl-row-2)".to_string()
                }
            }
            3 => {
                vcx.simulate_keystrokes("secondary-a");
                "key(secondary-a)".to_string()
            }
            4 => {
                vcx.simulate_keystrokes("escape");
                "key(escape)".to_string()
            }
            5 => {
                vcx.simulate_keystrokes("secondary-=");
                "key(secondary-=)".to_string()
            }
            6 => {
                vcx.simulate_keystrokes("secondary--");
                "key(secondary--)".to_string()
            }
            7 => {
                vcx.simulate_keystrokes("secondary-0");
                "key(secondary-0)".to_string()
            }
            8 => {
                let target = match rng.pick(4) {
                    0 => "tb-pause",
                    1 => "tb-resume",
                    2 => "tb-retry",
                    _ => "tb-add-url",
                };
                if let Some(b) = vcx.debug_bounds(target) {
                    vcx.simulate_click(b.center(), Modifiers::default());
                    format!("click({target})")
                } else {
                    format!("skip({target})")
                }
            }
            9 => {
                let nav = match rng.pick(3) {
                    0 => "nav-downloads",
                    1 => "nav-settings",
                    _ => "nav-history",
                };
                if let Some(b) = vcx.debug_bounds(nav) {
                    vcx.simulate_click(b.center(), Modifiers::default());
                    format!("click({nav})")
                } else {
                    format!("skip({nav})")
                }
            }
            10 => {
                let tab = match rng.pick(3) {
                    0 => "stab-general",
                    1 => "stab-media",
                    _ => "stab-appearance",
                };
                if let Some(b) = vcx.debug_bounds(tab) {
                    vcx.simulate_click(b.center(), Modifiers::default());
                    format!("click({tab})")
                } else {
                    format!("skip({tab})")
                }
            }
            11 => {
                view.update(vcx, |this, cx| {
                    this.dispatch(mossdl_ui_model::actions::UiAction::ToggleTheme, cx);
                });
                "toggle_theme".to_string()
            }
            12 => {
                let (nw, nh) = match rng.pick(3) {
                    0 => (1280.0, 820.0),
                    1 => (960.0, 640.0),
                    _ => (1080.0, 720.0),
                };
                cur_w = nw;
                cur_h = nh;
                vcx.simulate_resize(size(px(nw), px(nh)));
                format!("resize({nw}x{nh})")
            }
            _ => {
                vcx.simulate_keystrokes("delete");
                "key(delete)".to_string()
            }
        };
        trace.push(format!("#{step}: {desc}"));
        draw(vcx);

        // Invariant 1: zoom_percent ALWAYS matches actual window.rem_size()
        let (zoom_pct, has_modal) = view.read_with(vcx, |this, _| {
            (this.model.zoom_percent, !this.model.modal_stack.is_empty())
        });
        let rem = f32::from(vcx.update(|w, _| w.rem_size()));
        let expected_rem = 16.0 * (zoom_pct as f32) / 100.0;
        assert!(
            (rem - expected_rem).abs() < 0.15,
            "seed={seed} step={step} rem_size drift ({rem} vs {expected_rem})\ntrace: {trace:?}"
        );

        // Invariant 2: Primary chrome landmarks never collapse or disappear
        for landmark in ["menubar", "toolbar", "sidebar", "status-bar"] {
            let b = vcx.debug_bounds(landmark).unwrap_or_else(|| {
                panic!("seed={seed} step={step} missing {landmark}\ntrace: {trace:?}")
            });
            assert!(
                b.size.width > px(16.0) && b.size.height > px(14.0),
                "seed={seed} step={step} collapsed {landmark}: {:?}\ntrace: {trace:?}",
                b.size
            );
        }

        // Invariant 3: Whenever a modal is open, it is centered inside the viewport (not a bottom strip!)
        if has_modal {
            let mb = vcx.debug_bounds("active-modal").unwrap_or_else(|| {
                panic!("seed={seed} step={step} modal_stack non-empty but active-modal missing\ntrace: {trace:?}")
            });
            let cx_diff = (f32::from(mb.center().x) - cur_w * 0.5).abs();
            let cy_diff = (f32::from(mb.center().y) - cur_h * 0.5).abs();
            assert!(
                cx_diff < 50.0 && cy_diff < 120.0,
                "seed={seed} step={step} modal off-center ({:?} in {cur_w}x{cur_h})\ntrace: {trace:?}",
                mb
            );
        }
    }
}

#[gpui_kit::test]
fn p3_seeded_stateful_ui_fuzzer_240_steps(cx: &mut TestAppContext) {
    run_fuzz_seed(cx, 0x5EED_0001, 80);
    run_fuzz_seed(cx, 0x5EED_0002, 80);
    run_fuzz_seed(cx, 0x5EED_0003, 80);
}
