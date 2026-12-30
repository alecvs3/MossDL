//! The keys of a row of tabs, as in `src/figma/ui/PageTabs.tsx`: Tab stops once at the row, the arrows change the tab.

use gpui_kit::base::LayoutDirection;
use gpui_kit::*;

use crate::theme::UiPalette;

#[derive(Clone, Copy, PartialEq)]
pub enum TabsLie {
    Across,
    Down,
}

/// The tabs of a page. `tabs` holds them as they are drawn, each marked with [`tab_state`];
/// `at` is the open one of `count`, and `pick` opens another.
#[derive(IntoElement)]
pub struct TabStrip {
    pub id: &'static str,
    pub label: SharedString,
    pub lie: TabsLie,
    pub tabs: Div,
    pub at: usize,
    pub count: usize,
    pub pick: Box<dyn Fn(&usize, &mut Window, &mut App)>,
    pub palette: UiPalette,
}

/// Tells a screen reader which tab this is, and that the open one has the focus when the row has it.
pub fn tab_state<E: StatefulInteractiveElement>(tab: E, at: usize, count: usize, on: bool) -> E {
    let tab = tab.role(Role::Tab).aria_selected(on).aria_position_in_set(at + 1).aria_size_of_set(count);
    if on {
        tab.aria_active_descendant()
    } else {
        tab
    }
}

/// Where a key leads from tab `at`; the row goes round.
fn next_tab(key: &str, lie: TabsLie, rtl: bool, at: usize, count: usize) -> Option<usize> {
    let (back, on) = match (lie, rtl) {
        (TabsLie::Down, _) => ("up", "down"),
        (TabsLie::Across, false) => ("left", "right"),
        (TabsLie::Across, true) => ("right", "left"),
    };
    match key {
        _ if count == 0 => None,
        "home" => Some(0),
        "end" => Some(count - 1),
        key if key == on => Some((at + 1) % count),
        key if key == back => Some((at + count - 1) % count),
        _ => None,
    }
}

impl RenderOnce for TabStrip {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let Self { id, label, lie, tabs, at, count, pick, palette } = self;
        let focus = window.use_keyed_state(id, cx, |_, cx| cx.focus_handle()).read(cx).clone().tab_index(0).tab_stop(true);
        let mine = focus.clone();
        tabs.id(id)
            .role(Role::TabList)
            .aria_label(label)
            .track_focus(&focus)
            .rounded(px(5.0))
            .focus_visible(move |s| s.bg(palette.bg_surface_2))
            .on_key_down(move |event, window, cx| {
                if event.keystroke.modifiers.modified() {
                    return;
                }
                let rtl = LayoutDirection::global(cx).is_rtl();
                if let Some(next) = next_tab(&event.keystroke.key, lie, rtl, at, count) {
                    pick(&next, window, cx);
                    // Opening a page can give the focus to the window; the keys go on here.
                    window.focus(&mine, cx);
                    cx.stop_propagation();
                }
            })
    }
}

#[cfg(test)]
mod tests {
    use super::{next_tab, TabsLie};

    #[test]
    fn arrows_go_round_and_follow_the_writing_direction() {
        let across = |key, rtl, at| next_tab(key, TabsLie::Across, rtl, at, 4);
        assert_eq!((across("right", false, 0), across("right", false, 3), across("left", false, 0)), (Some(1), Some(0), Some(3)));
        assert_eq!((across("right", true, 1), across("left", true, 1)), (Some(0), Some(2)));
        assert_eq!((across("home", false, 2), across("end", false, 0), across("down", false, 0)), (Some(0), Some(3), None));
        assert_eq!((next_tab("down", TabsLie::Down, false, 0, 4), next_tab("right", TabsLie::Down, false, 0, 4)), (Some(1), None));
        assert_eq!(next_tab("home", TabsLie::Across, false, 0, 0), None);
    }
}
