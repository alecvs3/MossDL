//! Menus: the floating panel and its rows, with the keys and the focus every menu needs.
//!
//! A page only builds the panel and its rows. The panel takes the focus while it is open and gives it back,
//! so all menus follow the arrows, Home, End, Enter, Space, a letter, Tab and Escape without code of their own.
//! Escape goes on to the page after the focus is back, because only the page can close its menu.

use std::cell::RefCell;
use std::rc::Rc;
use std::time::Duration;

use gpui_kit::base::{Presence, Transition};
use gpui_kit::*;

use crate::i18n::t;
use crate::icons::icon;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{UiPalette, MONO_FONT};

/// `.context-menu` in `src/figma/index.css`.
const OPENING: Duration = Duration::from_millis(80);

/// The floating panel every menu uses.
pub fn menu_panel(p: UiPalette) -> MenuPanel {
    let base = div()
        .id("menu-panel")
        .role(Role::Menu)
        .p(rems(0.25))
        .rounded(px(7.0))
        .bg(p.bg_menu)
        .border_1()
        .border_color(p.border_strong)
        .shadow_xl()
        .flex()
        .flex_col();
    MenuPanel { base, search: false }
}

pub fn menu_separator(p: UiPalette) -> Div {
    div().h(px(1.0)).mx(rems(0.25)).my(rems(0.19)).bg(p.border)
}

pub fn menu_row(
    id: &str,
    glyph: Option<&'static str>,
    checked: bool,
    label: String,
    shortcut: Option<String>,
    enabled: bool,
    p: UiPalette,
) -> ObservedStatefulDiv {
    let ink = if enabled { p.fg_secondary } else { p.fg_disabled };
    let glyph_ink = if checked { p.fg_accent } else if enabled { p.fg_muted } else { p.fg_disabled };
    let selector = id.to_string();
    let mut row = div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(if checked { Role::MenuItemCheckBox } else { Role::MenuItem })
        .aria_label(label.clone())
        .min_h(rems(1.68))
        .px(rems(0.5))
        .rounded(px(4.0))
        .flex()
        .flex_row()
        .items_center()
        .gap(rems(0.5))
        .text_size(rems(0.72))
        .font_weight(FontWeight::NORMAL)
        .text_color(ink)
        .child(div().w(rems(0.875)).flex_none().children(glyph.map(|path| icon(path, 12.0, glyph_ink))))
        .child(div().flex_1().whitespace_nowrap().child(label.clone()));
    if checked {
        row = row.aria_toggled(Toggled::True);
    }
    if let Some(keys) = shortcut {
        row = row
            .aria_keyshortcuts(keys.clone())
            .child(div().pl(rems(1.25)).font_family(MONO_FONT).text_size(rems(0.64)).text_color(p.fg_subtle).child(keys));
    }
    if enabled {
        menu_stop(row, label, p).hover(move |s| s.bg(p.bg_menu_hover).text_color(p.fg_primary))
    } else {
        row.aria_description(t("shellExt.actionNotAvailableYet"))
    }
}

/// Makes an element a place the keys of a menu stop on. [`menu_row`] does this itself.
pub fn menu_stop<E: InteractiveElement + ParentElement>(row: E, label: impl Into<SharedString>, p: UiPalette) -> E {
    let label = label.into();
    let mark = canvas(
        move |bounds, _, _| {
            PLACES.with_borrow_mut(|panels| {
                if let Some(places) = panels.last_mut() {
                    places.push(Place { bounds, label });
                }
            })
        },
        |_, _, _, _| {},
    );
    // Only for the keys: under the pointer the hover colour does it, so never two rows are lit.
    row.tab_index(0)
        .focus_visible(move |s| s.bg(p.bg_menu_hover).text_color(p.fg_primary))
        .child(mark.absolute().inset_0())
}

pub struct Place {
    bounds: Bounds<Pixels>,
    label: SharedString,
}

thread_local! {
    /// The places of the panels being laid out, the innermost last. Empty between two drawings.
    static PLACES: RefCell<Vec<Vec<Place>>> = const { RefCell::new(Vec::new()) };
}

/// Where the focus goes when the last open menu closes.
#[derive(Default)]
struct FocusBefore {
    open: usize,
    handle: Option<FocusHandle>,
}

impl Global for FocusBefore {}

pub struct Keys {
    search: bool,
    panel: FocusHandle,
    scroll: ScrollHandle,
    /// The rows in use, as they were drawn last.
    places: RefCell<Vec<Place>>,
}

impl Keys {
    fn open(search: bool, window: &mut Window, cx: &mut App) -> Rc<Self> {
        let panel = cx.focus_handle();
        let focused = window.focused(cx);
        let before = cx.default_global::<FocusBefore>();
        // Moving along the menu bar opens the next menu before the last one is gone.
        if before.open == 0 {
            before.handle = focused;
        }
        before.open += 1;
        if !search {
            window.focus(&panel, cx);
            if window.last_input_was_keyboard() {
                let panel = panel.clone();
                window.on_next_frame(move |window, cx| {
                    if panel.is_focused(window) {
                        window.focus_next(cx);
                    }
                });
            }
        }
        Rc::new(Self { search, panel, scroll: ScrollHandle::new(), places: Default::default() })
    }

    /// The rows in the order they are drawn.
    fn rows(&self, window: &mut Window, cx: &mut App) -> Vec<FocusHandle> {
        let focused = window.focused(cx);
        let mut rows: Vec<FocusHandle> = Vec::new();
        window.focus(&self.panel, cx);
        loop {
            window.focus_next(cx);
            match window.focused(cx) {
                Some(row) if row != self.panel && self.panel.contains(&row, window) && !rows.contains(&row) => rows.push(row),
                _ => break,
            }
        }
        window.focus(focused.as_ref().unwrap_or(&self.panel), cx);
        // A search box above the rows is no row.
        let boxes = rows.len().saturating_sub(self.places.borrow().len());
        rows.split_off(boxes)
    }

    fn go(&self, row: &FocusHandle, at: usize, window: &mut Window, cx: &mut App) {
        window.focus(row, cx);
        let (Some(place), view) = (self.places.borrow().get(at).map(|place| place.bounds), self.scroll.bounds()) else { return };
        let mut offset = self.scroll.offset();
        if place.bottom() > view.bottom() {
            offset.y -= place.bottom() - view.bottom();
        } else if place.top() < view.top() {
            offset.y += view.top() - place.top();
        }
        self.scroll.set_offset(offset);
    }

    fn press(&self, event: &KeyDownEvent, window: &mut Window, cx: &mut App) {
        let stroke = &event.keystroke;
        let mods = stroke.modifiers;
        // Before looking at the rows: GPUI forgets a pressed key when the focus moves, even there and back.
        let on_row = window.focused(cx).is_some_and(|now| now != self.panel && self.panel.contains(&now, window));
        if on_row && matches!(stroke.key.as_str(), "enter" | "space") && !mods.modified() {
            if !event.is_held {
                // GPUI clicks when the key comes up. Menus act when it goes down, so it comes up at once.
                let up = KeyUpEvent { keystroke: stroke.clone() };
                window.defer(cx, |window, cx| {
                    window.dispatch_event(PlatformInput::KeyUp(up), cx);
                });
            }
            return cx.stop_propagation();
        }
        // Everything else belongs to the search box.
        if self.search && !matches!(stroke.key.as_str(), "down" | "up" | "escape") {
            return;
        }
        let rows = self.rows(window, cx);
        let current = rows.iter().position(|row| row.is_focused(window));
        let last = rows.len().saturating_sub(1);
        let to = match stroke.key.as_str() {
            "escape" => return give_back(window, cx),
            "down" => Some(current.map_or(0, |at| if at == last { 0 } else { at + 1 })),
            "up" => Some(current.map_or(last, |at| if at == 0 { last } else { at - 1 })),
            // The menu bar opens the menu beside this one, or closes it.
            "left" | "right" | "f10" => return,
            "home" => Some(0),
            "end" => Some(last),
            "enter" | "space" => None,
            _ if mods.control || mods.alt || mods.platform => None,
            key => {
                let typed = stroke.key_char.as_deref().unwrap_or(key).to_lowercase();
                next_starting_with(&typed, &self.places.borrow(), current)
            }
        };
        if let Some((at, row)) = to.and_then(|at| Some((at, rows.get(at)?))) {
            self.go(row, at, window, cx);
        }
        // The list underneath must not also act on keys meant for the menu.
        cx.stop_propagation();
    }

    /// The keys go on from the row under the pointer.
    fn follow_pointer(&self, position: Point<Pixels>, window: &mut Window, cx: &mut App) {
        let over = self.places.borrow().iter().position(|place| place.bounds.contains(&position));
        let Some(at) = over else { return };
        let rows = self.rows(window, cx);
        // Someone typing in the search box goes on typing.
        if self.panel.is_focused(window) || rows.iter().any(|row| row.is_focused(window)) {
            if let Some(row) = rows.get(at) {
                window.focus(row, cx);
            }
        }
    }
}

fn next_starting_with(typed: &str, places: &[Place], current: Option<usize>) -> Option<usize> {
    let start = current.map_or(0, |at| at + 1);
    (0..places.len()).map(|step| (start + step) % places.len()).find(|at| places[*at].label.to_lowercase().starts_with(typed))
}

fn give_back(window: &mut Window, cx: &mut App) {
    if let Some(before) = cx.default_global::<FocusBefore>().handle.clone() {
        window.focus(&before, cx);
    }
}

/// Tab closes a menu, where GPUI would go on to the next button behind it.
fn close_with_tab(window: &mut Window, cx: &mut App) {
    give_back(window, cx);
    window.defer(cx, |window, cx| {
        window.dispatch_keystroke(Keystroke { key: "escape".into(), ..Default::default() }, cx);
    });
}

/// Gives the focus back, unless what was chosen has put it somewhere itself.
fn close(cx: &mut App, window: AnyWindowHandle) {
    let before = cx.default_global::<FocusBefore>();
    before.open = before.open.saturating_sub(1);
    if before.open > 0 {
        return;
    }
    let Some(handle) = before.handle.take() else { return };
    cx.defer(move |cx| {
        // The window can close together with its menu.
        let _ = window.update(cx, |_, window, cx| {
            if window.focused(cx).is_none_or(|now| now.contains(&handle, window)) {
                window.focus(&handle, cx);
            }
        });
    });
}

/// See [`menu_panel`].
pub struct MenuPanel {
    base: Stateful<Div>,
    search: bool,
}

impl MenuPanel {
    /// For a panel with a search box, which keeps the focus.
    pub fn with_search(mut self, has_search: bool) -> Self {
        self.search = has_search;
        self
    }
}

impl Styled for MenuPanel {
    fn style(&mut self) -> &mut StyleRefinement {
        self.base.style()
    }
}

impl InteractiveElement for MenuPanel {
    fn interactivity(&mut self) -> &mut Interactivity {
        self.base.interactivity()
    }
}

impl StatefulInteractiveElement for MenuPanel {}

impl ParentElement for MenuPanel {
    fn extend(&mut self, elements: impl IntoIterator<Item = AnyElement>) {
        self.base.extend(elements);
    }
}

impl Element for MenuPanel {
    type RequestLayoutState = (<Stateful<Div> as Element>::RequestLayoutState, Rc<Keys>);
    type PrepaintState = <Stateful<Div> as Element>::PrepaintState;

    fn id(&self) -> Option<ElementId> {
        Element::id(&self.base)
    }

    fn source_location(&self) -> Option<&'static std::panic::Location<'static>> {
        None
    }

    fn a11y_role(&self) -> Option<Role> {
        self.base.a11y_role()
    }

    fn write_a11y_info(&self, node: &mut accesskit::Node) {
        self.base.write_a11y_info(node);
    }

    fn request_layout(
        &mut self,
        id: Option<&GlobalElementId>,
        inspector: Option<&InspectorElementId>,
        window: &mut Window,
        cx: &mut App,
    ) -> (LayoutId, Self::RequestLayoutState) {
        let search = self.search;
        let state = window.use_keyed_state("menu-keys", cx, |window, cx| {
            let handle = window.window_handle();
            cx.on_release(move |_, cx| close(cx, handle)).detach();
            Keys::open(search, window, cx)
        });
        let keys = state.read(cx).clone();
        let shown = Presence::new("menu-opening", true).transition(Transition::new(OPENING)).sample(window, cx);
        if shown.progress < 1.0 {
            self.base.style().opacity = Some(shown.progress.max(0.05));
        }
        let (pressed, moved) = (keys.clone(), keys.clone());
        let base = self.base.interactivity();
        base.on_key_down(move |event, window, cx| pressed.press(event, window, cx));
        base.on_mouse_move(move |event, window, cx| moved.follow_pointer(event.position, window, cx));
        for name in ["root::Tab", "root::TabPrev"] {
            match cx.build_action(name, None) {
                Ok(action) => base.on_boxed_action(&*action, |_, window, cx| close_with_tab(window, cx)),
                Err(error) => debug_assert!(false, "{name}: {error}"),
            }
        }
        let bare = std::mem::replace(&mut self.base, div().id("menu-panel"));
        self.base = bare.track_focus(&keys.panel).track_scroll(&keys.scroll).tab_group();
        let (layout, state) = self.base.request_layout(id, inspector, window, cx);
        (layout, (state, keys))
    }

    fn prepaint(
        &mut self,
        id: Option<&GlobalElementId>,
        inspector: Option<&InspectorElementId>,
        bounds: Bounds<Pixels>,
        layout: &mut Self::RequestLayoutState,
        window: &mut Window,
        cx: &mut App,
    ) -> Self::PrepaintState {
        PLACES.with_borrow_mut(|panels| panels.push(Vec::new()));
        let hitbox = self.base.prepaint(id, inspector, bounds, &mut layout.0, window, cx);
        let places = PLACES.with_borrow_mut(Vec::pop).unwrap_or_default();
        layout.1.places.replace(places);
        hitbox
    }

    fn paint(
        &mut self,
        id: Option<&GlobalElementId>,
        inspector: Option<&InspectorElementId>,
        bounds: Bounds<Pixels>,
        layout: &mut Self::RequestLayoutState,
        hitbox: &mut Self::PrepaintState,
        window: &mut Window,
        cx: &mut App,
    ) {
        self.base.paint(id, inspector, bounds, &mut layout.0, hitbox, window, cx);
    }
}
