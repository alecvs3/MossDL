//! Single source of truth for every keyboard shortcut in MossDL.
//!
//! Bindings are stored in `general.hotkeys` as a JSON map from canonical
//! command ID (matching `src/lib/hotkeys.ts` for seamless 0.5 ↔ 0.6 profile
//! compatibility) to normalized key strings such as `"ctrl+shift+p"`.

use std::collections::BTreeMap;

use gpui_kit::Keystroke;
use serde_json::{Map, Value};

use crate::i18n::{fill, t};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HotkeyGroup {
    General,
    Transfers,
    /// What is selected on the Downloads page.
    Files,
    Navigation,
    View,
}

impl HotkeyGroup {
    pub const ALL: &'static [Self] = &[Self::General, Self::Transfers, Self::Files, Self::Navigation, Self::View];

    pub fn heading(self) -> String {
        heading_of(match self {
            Self::General => "settings.tabs.general",
            Self::Transfers => "native.hkTransfers",
            Self::Files => "shellExt.menuFile",
            Self::Navigation => "native.hkNavigation",
            Self::View => "shellExt.menuView",
        })
    }
}

#[derive(Debug, Clone, Copy)]
pub struct HotkeyCommand {
    /// Internal command ID used across `commands.rs`, menus, and tests.
    pub id: &'static str,
    /// Canonical storage ID written to `general.hotkeys` (matches `src/lib/hotkeys.ts`).
    pub storage_id: &'static str,
    /// Text keys, looked up where they are drawn.
    pub label: &'static str,
    pub description: &'static str,
    pub group: HotkeyGroup,
    pub default_bindings: &'static [&'static str],
    /// Fixed shortcuts cannot be rebound (system or core text-editing semantics).
    pub fixed: bool,
}

impl HotkeyCommand {
    pub fn name(&self) -> &'static str {
        t(self.label)
    }

    pub fn about(&self) -> String {
        // The name of some commands says it all.
        if self.description.is_empty() {
            return String::new();
        }
        fill(self.description, &[("page", self.name())])
    }
}

/// A group title in capitals.
pub fn heading_of(key: &'static str) -> String {
    t(key).to_uppercase()
}

#[derive(Debug, Clone, Copy)]
pub struct ContextualShortcut {
    pub group: &'static str,
    pub label: &'static str,
    pub description: &'static str,
    pub keys: &'static [&'static str],
}

/// Every app-wide keyboard command in display order.
pub const COMMANDS: &[HotkeyCommand] = &[
    HotkeyCommand {
        id: "add-url",
        storage_id: "add-url",
        label: "nav.addDownload",
        description: "native.hkAddDesc",
        group: HotkeyGroup::General,
        default_bindings: &["ctrl+n", "ctrl+o"],
        fixed: false,
    },
    HotkeyCommand {
        id: "add-clipboard",
        storage_id: "add-from-clipboard",
        label: "native.hkClipboard",
        description: "native.hkClipboardDesc",
        group: HotkeyGroup::General,
        default_bindings: &["ctrl+shift+v", "ctrl+v"],
        fixed: false,
    },
    HotkeyCommand {
        id: "search",
        storage_id: "focus-search",
        label: "native.hkSearch",
        description: "native.hkSearchDesc",
        group: HotkeyGroup::General,
        default_bindings: &["ctrl+f"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-settings",
        storage_id: "settings",
        label: "nav.settings",
        description: "native.hkGoDesc",
        group: HotkeyGroup::General,
        default_bindings: &["ctrl+,"],
        fixed: false,
    },
    HotkeyCommand {
        id: "pause-all",
        storage_id: "pause-all",
        label: "nav.pauseAll",
        description: "native.hkPauseDesc",
        group: HotkeyGroup::Transfers,
        default_bindings: &["ctrl+shift+p"],
        fixed: false,
    },
    HotkeyCommand {
        id: "resume-all",
        storage_id: "resume-all",
        label: "nav.resumeAll",
        description: "native.hkResumeDesc",
        group: HotkeyGroup::Transfers,
        default_bindings: &["ctrl+shift+r"],
        fixed: false,
    },
    HotkeyCommand {
        id: "clear-finished",
        storage_id: "clear-finished",
        label: "native.hkClearFinished",
        description: "native.hkClearFinishedDesc",
        group: HotkeyGroup::Transfers,
        default_bindings: &["ctrl+shift+l"],
        fixed: false,
    },
    HotkeyCommand {
        id: "delete",
        storage_id: "delete-selected",
        label: "native.hkRemoveSelected",
        description: "native.hkRemoveSelectedDesc",
        group: HotkeyGroup::Transfers,
        default_bindings: &["delete", "backspace", "shift+delete"],
        fixed: false,
    },
    HotkeyCommand {
        id: "select-all",
        storage_id: "select-all",
        label: "native.hkSelectEverything",
        description: "native.hkSelectEverythingDesc",
        group: HotkeyGroup::Transfers,
        default_bindings: &["ctrl+a"],
        fixed: true,
    },
    HotkeyCommand {
        id: "file-rename",
        storage_id: "file-rename",
        label: "native.hkRename",
        description: "native.hkRenameDesc",
        group: HotkeyGroup::Files,
        default_bindings: &["f2"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-copy",
        storage_id: "file-copy",
        label: "routesExt.copyAddress",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+c"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-copy-path",
        storage_id: "file-copy-path",
        label: "native.copyFilePath",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+shift+c"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-reveal",
        storage_id: "file-reveal",
        label: "downloads.actions.revealInFolder",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+enter"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-open-with",
        storage_id: "file-open-with",
        label: "shellExt.openWith",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+shift+o"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-details",
        storage_id: "file-details",
        label: "downloads.actions.details",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["alt+enter"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-pause",
        storage_id: "file-pause",
        label: "downloads.actions.pause",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+p"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-resume",
        storage_id: "file-resume",
        label: "downloads.actions.resume",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+r"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-retry",
        storage_id: "file-retry",
        label: "common.retry",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["f5"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-top",
        storage_id: "file-top",
        label: "native.moveTop",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["ctrl+shift+up"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-move",
        storage_id: "file-move",
        label: "native.moveTo",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["f6"],
        fixed: false,
    },
    HotkeyCommand {
        id: "file-menu",
        storage_id: "file-menu",
        label: "native.hkContextMenu",
        description: "",
        group: HotkeyGroup::Files,
        default_bindings: &["shift+f10", "menu"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-downloads",
        storage_id: "go-downloads",
        label: "nav.downloads",
        description: "native.hkGoDesc",
        group: HotkeyGroup::Navigation,
        default_bindings: &["ctrl+1"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-explore",
        storage_id: "go-grabber",
        label: "nav.explore",
        description: "native.hkGoDesc",
        group: HotkeyGroup::Navigation,
        default_bindings: &["ctrl+2"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-captchas",
        storage_id: "go-captchas",
        label: "nav.captchas",
        description: "native.hkGoDesc",
        group: HotkeyGroup::Navigation,
        default_bindings: &["ctrl+3"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-routes",
        storage_id: "go-routes",
        label: "nav.connections",
        description: "native.hkGoDesc",
        group: HotkeyGroup::Navigation,
        default_bindings: &["ctrl+4"],
        fixed: false,
    },
    HotkeyCommand {
        id: "go-history",
        storage_id: "go-history",
        label: "nav.history",
        description: "native.hkGoDesc",
        group: HotkeyGroup::Navigation,
        default_bindings: &["ctrl+5"],
        fixed: false,
    },
    HotkeyCommand {
        id: "zoom-in",
        storage_id: "zoom-in",
        label: "shellExt.zoomIn",
        description: "native.hkZoomInDesc",
        group: HotkeyGroup::View,
        default_bindings: &["ctrl+=", "ctrl++"],
        fixed: false,
    },
    HotkeyCommand {
        id: "zoom-out",
        storage_id: "zoom-out",
        label: "shellExt.zoomOut",
        description: "native.hkZoomOutDesc",
        group: HotkeyGroup::View,
        default_bindings: &["ctrl+-"],
        fixed: false,
    },
    HotkeyCommand {
        id: "zoom-reset",
        storage_id: "zoom-reset",
        label: "shellExt.resetZoom",
        description: "native.hkZoomResetDesc",
        group: HotkeyGroup::View,
        default_bindings: &["ctrl+0"],
        fixed: false,
    },
    HotkeyCommand {
        id: "toggle-logs",
        storage_id: "dev-logs",
        label: "shellExt.devLogsConsole",
        description: "native.hkLogsDesc",
        group: HotkeyGroup::View,
        default_bindings: &["ctrl+`"],
        fixed: false,
    },
    HotkeyCommand {
        id: "escape",
        storage_id: "escape",
        label: "native.hkEscape",
        description: "native.hkEscapeDesc",
        group: HotkeyGroup::View,
        default_bindings: &["escape"],
        fixed: true,
    },
];

/// Built-in contextual shortcuts active inside lists, Explore, and table headers.
pub const CONTEXTUAL_SHORTCUTS: &[ContextualShortcut] = &[
    ContextualShortcut {
        group: "native.hkListsGroup",
        label: "native.hkMoveFocus",
        description: "native.hkMoveFocusDesc",
        keys: &["up", "down", "home", "end", "pageup", "pagedown"],
    },
    ContextualShortcut {
        group: "native.hkListsGroup",
        label: "native.hkToggleRow",
        description: "native.hkToggleRowDesc",
        keys: &["space"],
    },
    ContextualShortcut {
        group: "native.hkListsGroup",
        label: "native.hkFoldPackage",
        description: "native.hkFoldPackageDesc",
        keys: &["left", "right"],
    },
    ContextualShortcut {
        group: "native.hkListsGroup",
        label: "native.hkOpenRow",
        description: "native.hkOpenRowDesc",
        keys: &["enter"],
    },
    ContextualShortcut {
        group: "native.hkListsGroup",
        label: "native.hkMouse",
        description: "native.hkMouseDesc",
        keys: &["Click", "ctrl+Click", "shift+Click"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "native.hkAddress",
        description: "native.hkAddressDesc",
        keys: &["ctrl+l"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "shellExt.deselectAll",
        description: "native.hkDeselectDesc",
        keys: &["ctrl+d"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "native.hkCopyLinks",
        description: "native.hkCopyLinksDesc",
        keys: &["ctrl+c"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "native.hkContextMenu",
        description: "native.hkContextMenuDesc",
        keys: &["shift+f10"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "native.hkExpandAll",
        description: "native.hkExpandAllDesc",
        keys: &["*"],
    },
    ContextualShortcut {
        group: "native.hkTablesGroup",
        label: "native.hkResize",
        description: "native.hkResizeDesc",
        keys: &["left", "right"],
    },
];

/// Map from internal command `id` → user-overridden normalized bindings.
/// Only commands the user changed appear here. An empty `Vec` means "Not set".
pub type HotkeyMap = BTreeMap<String, Vec<String>>;

pub fn find_command(id: &str) -> Option<&'static HotkeyCommand> {
    COMMANDS.iter().find(|cmd| cmd.id == id || cmd.storage_id == id)
}

/// Commands that may still execute while focus is inside a text input,
/// provided the pressed key includes a modifier (or is Escape).
pub fn allowed_while_typing(command_id: &str, keystroke: &Keystroke) -> bool {
    if command_id == "escape" {
        return true;
    }
    let mods = keystroke.modifiers;
    let has_cmd_mod = mods.control || mods.platform || mods.alt;
    has_cmd_mod && matches!(command_id, "search" | "go-settings" | "toggle-logs" | "zoom-in" | "zoom-out" | "zoom-reset")
}

fn canonical_key(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    let low = trimmed.to_lowercase();
    let mapped = match low.as_str() {
        "control" | "ctrl" | "alt" | "option" | "shift" | "meta" | "cmd" | "win" | "super"
        | "platform" | "dead" | "capslock" | "numlock" | "scrolllock" | "unidentified" => return None,
        "esc" => "escape",
        "del" => "delete",
        "ins" => "insert",
        "return" => "enter",
        "spacebar" | "space" => "space",
        "plus" | "add" => "+",
        "equal" => "=",
        "minus" | "subtract" | "_" => "-",
        "grave" | "backquote" => "`",
        "arrowup" => "up",
        "arrowdown" => "down",
        "arrowleft" => "left",
        "arrowright" => "right",
        "pgup" => "pageup",
        "pgdn" => "pagedown",
        other => other,
    };
    Some(mapped.to_string())
}

/// Normalizes any spelling of a binding into canonical `"ctrl+shift+p"` form.
pub fn normalize_binding(binding: &str) -> Option<String> {
    if binding == " " {
        return Some("space".to_string());
    }
    let trailing_space = binding.ends_with("+ ");
    let raw = binding.trim();
    if raw.is_empty() {
        return None;
    }
    let mut ctrl = false;
    let mut alt = false;
    let mut shift = false;
    let mut meta = false;
    let mut key: Option<String> = None;

    // Preserve literal "+" at the end, e.g. "ctrl++" or "+".
    let trailing_plus = raw == "+" || raw.ends_with("++") || raw.ends_with("+ +");
    for part in raw.split('+') {
        let p = part.trim();
        if p.is_empty() {
            continue;
        }
        match p.to_lowercase().as_str() {
            "control" | "ctrl" => ctrl = true,
            "alt" | "option" => alt = true,
            "shift" => shift = true,
            "meta" | "cmd" | "win" | "super" | "platform" => meta = true,
            _ => key = canonical_key(p),
        }
    }
    if trailing_space && key.is_none() {
        key = Some("space".to_string());
    } else if trailing_plus && key.is_none() {
        key = Some("+".to_string());
    }
    let key = key?;
    let mut out = Vec::with_capacity(5);
    if ctrl {
        out.push("ctrl");
    }
    if alt {
        out.push("alt");
    }
    if shift {
        out.push("shift");
    }
    if meta {
        out.push("meta");
    }
    out.push(&key);
    Some(out.join("+"))
}

/// Converts a GPUI `Keystroke` to a canonical binding string, or `None` for bare modifiers.
pub fn binding_from_keystroke(keystroke: &Keystroke) -> Option<String> {
    let raw_key = if keystroke.key == " " { "space" } else { keystroke.key.as_str() };
    let key = canonical_key(raw_key)?;
    let mods = keystroke.modifiers;
    let ctrl = if cfg!(target_os = "macos") { mods.platform || mods.control } else { mods.control };
    let meta = if cfg!(target_os = "macos") { false } else { mods.platform };
    // On most layouts "+" and "_" are typed with Shift as part of the character itself.
    let shift = mods.shift && !matches!(key.as_str(), "+" | "=" | "-");
    let mut parts = Vec::with_capacity(5);
    if ctrl {
        parts.push("ctrl");
    }
    if mods.alt {
        parts.push("alt");
    }
    if shift {
        parts.push("shift");
    }
    if meta {
        parts.push("meta");
    }
    parts.push(&key);
    Some(parts.join("+"))
}

/// Rejects bindings that would break basic UI interaction if assigned without modifiers.
pub fn recording_rejection_reason(keystroke: &Keystroke) -> Option<&'static str> {
    let mods = keystroke.modifiers;
    let has_mod = mods.control || mods.alt || mods.platform;
    if has_mod {
        return None;
    }
    match keystroke.key.as_str() {
        "tab" => Some(t("native.hkTabNeedsModifier")),
        "enter" | "return" => Some(t("native.hkEnterNeedsModifier")),
        _ => None,
    }
}

fn format_part(part: &str) -> String {
    match part {
        "ctrl" => if cfg!(target_os = "macos") { "⌘" } else { "Ctrl" }.into(),
        "alt" => if cfg!(target_os = "macos") { "⌥" } else { "Alt" }.into(),
        "shift" => "Shift".into(),
        "meta" => if cfg!(target_os = "macos") { "⌘" } else { "Win" }.into(),
        "escape" => "Esc".into(),
        "delete" => "Delete".into(),
        "backspace" => "Backspace".into(),
        "space" => "Space".into(),
        "enter" => "Enter".into(),
        "tab" => "Tab".into(),
        "insert" => "Insert".into(),
        "home" => "Home".into(),
        "end" => "End".into(),
        "pageup" => "PgUp".into(),
        "pagedown" => "PgDn".into(),
        "up" => "↑".into(),
        "down" => "↓".into(),
        "left" => "←".into(),
        "right" => "→".into(),
        "-" => "−".into(),
        "=" => "=".into(),
        "+" => "+".into(),
        other if other.starts_with('f') && other.len() >= 2 && other[1..].chars().all(|c| c.is_ascii_digit()) => {
            other.to_ascii_uppercase()
        }
        other if other.chars().count() == 1 => other.to_uppercase(),
        other => {
            let mut chars = other.chars();
            match chars.next() {
                Some(first) => first.to_uppercase().collect::<String>() + chars.as_str(),
                None => String::new(),
            }
        }
    }
}

/// Human-readable form for keycap chips: `"ctrl+shift+p"` → `"Ctrl + Shift + P"`.
pub fn format_binding(binding: &str) -> String {
    format_with_separator(binding, " + ", false)
}

/// Compact form for menus: `"ctrl+shift+p"` → `"Ctrl+Shift+P"`, `"ctrl+="` → `"Ctrl++"`.
pub fn format_menu_binding(binding: &str) -> String {
    format_with_separator(binding, "+", true)
}

fn format_with_separator(binding: &str, sep: &str, menu_plus: bool) -> String {
    // Allow literal display tokens like "Click" or "ctrl+Click" used by contextual hints.
    if binding == "Click" || binding == "*" {
        return binding.to_string();
    }
    if let Some(rest) = binding.strip_suffix("+Click") {
        let mods: Vec<String> = rest.split('+').map(format_part).collect();
        return format!("{}{sep}Click", mods.join(sep));
    }
    let Some(norm) = normalize_binding(binding) else {
        return binding.to_string();
    };
    let trailing_plus = norm == "+" || norm.ends_with("++");
    let mut parts: Vec<String> = norm
        .split('+')
        .filter(|p| !p.is_empty())
        .map(|part| {
            if menu_plus && part == "=" {
                "+".to_string()
            } else {
                format_part(part)
            }
        })
        .collect();
    if trailing_plus {
        parts.push("+".to_string());
    }
    parts.join(sep)
}

/// Effective bindings for `cmd`, using user overrides when present.
pub fn bindings_for(cmd: &HotkeyCommand, map: &HotkeyMap) -> Vec<String> {
    if !cmd.fixed {
        if let Some(custom) = map.get(cmd.id) {
            return custom.clone();
        }
    }
    cmd.default_bindings.iter().filter_map(|b| normalize_binding(b)).collect()
}

pub fn is_customised(command_id: &str, map: &HotkeyMap) -> bool {
    let Some(cmd) = find_command(command_id) else {
        return false;
    };
    !cmd.fixed && map.contains_key(cmd.id)
}

/// First formatted shortcut of a command for menu display (`"Ctrl+Shift+P"`).
pub fn primary_menu_label(command_id: &str, map: &HotkeyMap) -> Option<String> {
    let cmd = find_command(command_id)?;
    let first = bindings_for(cmd, map).into_iter().next()?;
    Some(format_menu_binding(&first))
}

/// Resolves a normalized binding back to its command ID.
pub fn command_for_binding(binding: &str, map: &HotkeyMap) -> Option<&'static str> {
    let normalized = normalize_binding(binding)?;
    for cmd in COMMANDS {
        if bindings_for(cmd, map).iter().any(|b| b == &normalized) {
            return Some(cmd.id);
        }
    }
    None
}

/// Resolves a GPUI `Keystroke` against the active `HotkeyMap`.
pub fn command_for_keystroke(keystroke: &Keystroke, map: &HotkeyMap) -> Option<&'static str> {
    let binding = binding_from_keystroke(keystroke)?;
    command_for_binding(&binding, map)
}

/// Returns `binding → [command ids]` for any binding claimed by more than one command.
pub fn find_conflicts(map: &HotkeyMap) -> BTreeMap<String, Vec<&'static str>> {
    let mut owners: BTreeMap<String, Vec<&'static str>> = BTreeMap::new();
    for cmd in COMMANDS {
        for binding in bindings_for(cmd, map) {
            owners.entry(binding).or_default().push(cmd.id);
        }
    }
    owners.retain(|_, ids| ids.len() > 1);
    owners
}

/// Assigns `binding` to `command_id`, moving it away from any other non-fixed command
/// that currently holds it. Returns the updated map and the ID of any command that lost
/// the binding (for toast feedback).
pub fn assign_binding(map: &HotkeyMap, command_id: &str, binding: &str) -> (HotkeyMap, Option<&'static str>) {
    let Some(normalized) = normalize_binding(binding) else {
        return (map.clone(), None);
    };
    let Some(target) = find_command(command_id) else {
        return (map.clone(), None);
    };
    if target.fixed {
        return (map.clone(), None);
    }

    let mut next = map.clone();
    let mut stolen_from = None;
    for other in COMMANDS {
        if other.id == target.id || other.fixed {
            continue;
        }
        let current = bindings_for(other, &next);
        if current.iter().any(|b| b == &normalized) {
            let remaining: Vec<String> = current.into_iter().filter(|b| b != &normalized).collect();
            set_or_prune(&mut next, other, remaining);
            if stolen_from.is_none() {
                stolen_from = Some(other.id);
            }
        }
    }
    set_or_prune(&mut next, target, vec![normalized]);
    (next, stolen_from)
}

/// Clears all bindings for a non-fixed command (`Not set`).
pub fn clear_binding(map: &HotkeyMap, command_id: &str) -> HotkeyMap {
    let Some(cmd) = find_command(command_id) else {
        return map.clone();
    };
    if cmd.fixed {
        return map.clone();
    }
    let mut next = map.clone();
    next.insert(cmd.id.to_string(), Vec::new());
    next
}

/// Restores a single command to its default bindings.
pub fn reset_binding(map: &HotkeyMap, command_id: &str) -> HotkeyMap {
    let Some(cmd) = find_command(command_id) else {
        return map.clone();
    };
    let mut next = map.clone();
    next.remove(cmd.id);
    next
}

fn set_or_prune(map: &mut HotkeyMap, cmd: &HotkeyCommand, value: Vec<String>) {
    let defaults: Vec<String> = cmd.default_bindings.iter().filter_map(|b| normalize_binding(b)).collect();
    if value == defaults {
        map.remove(cmd.id);
    } else {
        map.insert(cmd.id.to_string(), value);
    }
}

/// Parses `general.hotkeys` JSON into an internal `HotkeyMap`.
/// Accepts both React `storage_id` and Rust `id`, and either a list or a single string.
pub fn parse_hotkey_map(raw: &str) -> HotkeyMap {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return HotkeyMap::new();
    }
    let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(trimmed) else {
        return HotkeyMap::new();
    };
    let mut map = HotkeyMap::new();
    for (key, value) in obj {
        let Some(cmd) = find_command(&key) else {
            continue;
        };
        if cmd.fixed {
            continue;
        }
        let mut parsed = Vec::new();
        match value {
            Value::Array(items) => {
                for item in items {
                    if let Some(s) = item.as_str().and_then(normalize_binding) {
                        if !parsed.contains(&s) {
                            parsed.push(s);
                        }
                    }
                }
            }
            Value::String(single) => {
                if let Some(s) = normalize_binding(&single) {
                    parsed.push(s);
                }
            }
            _ => continue,
        }
        set_or_prune(&mut map, cmd, parsed);
    }
    map
}

/// Serializes a `HotkeyMap` to `general.hotkeys` JSON (using canonical `storage_id`s).
/// Returns `""` when no overrides remain so the setting matches its schema default.
pub fn serialize_hotkey_map(map: &HotkeyMap) -> String {
    let mut out = Map::new();
    for cmd in COMMANDS {
        if cmd.fixed {
            continue;
        }
        if let Some(bindings) = map.get(cmd.id) {
            let defaults: Vec<String> = cmd.default_bindings.iter().filter_map(|b| normalize_binding(b)).collect();
            if *bindings != defaults {
                out.insert(
                    cmd.storage_id.to_string(),
                    Value::Array(bindings.iter().cloned().map(Value::String).collect()),
                );
            }
        }
    }
    if out.is_empty() {
        String::new()
    } else {
        Value::Object(out).to_string()
    }
}

/// Searches commands by label, description, group, or active/default key bindings.
pub fn search_commands(query: &str, map: &HotkeyMap) -> Vec<&'static HotkeyCommand> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Vec::new();
    }
    let tab = t("settings.tabs.shortcuts").to_lowercase();
    let matches_generic = tab.contains(&q) || "shortcuts".contains(&q) || "hotkeys".contains(&q) || "keybindings".contains(&q);
    COMMANDS
        .iter()
        .filter(|cmd| {
            if matches_generic {
                return true;
            }
            if cmd.name().to_lowercase().contains(&q)
                || cmd.about().to_lowercase().contains(&q)
                || cmd.group.heading().to_lowercase().contains(&q)
            {
                return true;
            }
            bindings_for(cmd, map)
                .iter()
                .any(|b| b.contains(&q) || format_binding(b).to_lowercase().contains(&q))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn normalizing_handles_aliases_order_and_literal_plus() {
        assert_eq!(normalize_binding("Ctrl+N").as_deref(), Some("ctrl+n"));
        assert_eq!(normalize_binding("shift+CTRL+p").as_deref(), Some("ctrl+shift+p"));
        assert_eq!(normalize_binding("Cmd+K").as_deref(), Some("meta+k"));
        assert_eq!(normalize_binding("Control + Alt + Delete").as_deref(), Some("ctrl+alt+delete"));
        assert_eq!(normalize_binding("Esc").as_deref(), Some("escape"));
        assert_eq!(normalize_binding("ctrl++").as_deref(), Some("ctrl++"));
        assert_eq!(normalize_binding("ctrl+=").as_deref(), Some("ctrl+="));
        assert_eq!(normalize_binding("ctrl+ ").as_deref(), Some("ctrl+space"));
        assert_eq!(normalize_binding("ctrl"), None);
        assert_eq!(normalize_binding(""), None);
    }

    #[test]
    fn defaults_are_unique_normalized_and_conflict_free() {
        let defaults = HotkeyMap::new();
        assert!(find_conflicts(&defaults).is_empty(), "shipped defaults must not clash");
        let mut ids = HashSet::new();
        let mut storage_ids = HashSet::new();
        for cmd in COMMANDS {
            assert!(ids.insert(cmd.id), "duplicate id {}", cmd.id);
            assert!(storage_ids.insert(cmd.storage_id), "duplicate storage_id {}", cmd.storage_id);
            assert!(!cmd.default_bindings.is_empty(), "{} has no default", cmd.id);
            for b in cmd.default_bindings {
                assert_eq!(normalize_binding(b).as_deref(), Some(*b), "{} default {b} not normalized", cmd.id);
            }
        }
    }

    #[test]
    fn rebinding_steals_non_fixed_and_detects_conflicts_with_fixed_or_reset() {
        let map = HotkeyMap::new();
        let (map, stolen) = assign_binding(&map, "pause-all", "ctrl+shift+z");
        assert_eq!(stolen, None);
        assert_eq!(command_for_binding("ctrl+shift+z", &map), Some("pause-all"));
        assert_eq!(command_for_binding("ctrl+shift+p", &map), None);

        // Assigning an existing non-fixed binding moves it cleanly.
        let (map, stolen) = assign_binding(&map, "resume-all", "ctrl+shift+z");
        assert_eq!(stolen, Some("pause-all"));
        assert_eq!(command_for_binding("ctrl+shift+z", &map), Some("resume-all"));
        assert!(bindings_for(find_command("pause-all").unwrap(), &map).is_empty());
        assert!(find_conflicts(&map).is_empty());

        // Resetting a command whose default is held elsewhere surfaces a visible conflict.
        let (map, _) = assign_binding(&HotkeyMap::new(), "pause-all", "ctrl+shift+r");
        let map = reset_binding(&map, "resume-all");
        let conflicts = find_conflicts(&map);
        assert_eq!(conflicts.get("ctrl+shift+r").map(Vec::as_slice), Some(&["pause-all", "resume-all"][..]));

        // Fixed commands cannot be rebound, and binding their key flags a conflict.
        let (unchanged, _) = assign_binding(&HotkeyMap::new(), "select-all", "ctrl+q");
        assert!(unchanged.is_empty());
        let (clashed, stolen) = assign_binding(&HotkeyMap::new(), "pause-all", "ctrl+a");
        assert_eq!(stolen, None);
        assert_eq!(find_conflicts(&clashed).get("ctrl+a").map(Vec::as_slice), Some(&["pause-all", "select-all"][..]));
    }

    #[test]
    fn assigning_back_to_default_prunes_override() {
        let (map, _) = assign_binding(&HotkeyMap::new(), "pause-all", "ctrl+k");
        assert!(is_customised("pause-all", &map));
        let (map, _) = assign_binding(&map, "pause-all", "ctrl+shift+p");
        assert!(!is_customised("pause-all", &map));
        assert_eq!(serialize_hotkey_map(&map), "");
    }

    #[test]
    fn roundtrip_and_cross_app_storage_ids() {
        // React app saves "focus-search", "add-from-clipboard", "settings", "delete-selected", "go-grabber".
        let raw = r#"{"focus-search":["Ctrl+K"],"go-grabber":"ctrl+9","delete-selected":[],"unknown":["ctrl+q"]}"#;
        let parsed = parse_hotkey_map(raw);
        assert_eq!(command_for_binding("ctrl+k", &parsed), Some("search"));
        assert_eq!(command_for_binding("ctrl+9", &parsed), Some("go-explore"));
        assert_eq!(command_for_binding("delete", &parsed), None);
        assert_eq!(command_for_binding("ctrl+q", &parsed), None);

        let serialized = serialize_hotkey_map(&parsed);
        assert!(serialized.contains("\"focus-search\":[\"ctrl+k\"]"), "{serialized}");
        assert!(serialized.contains("\"go-grabber\":[\"ctrl+9\"]"), "{serialized}");
        assert!(serialized.contains("\"delete-selected\":[]"), "{serialized}");
        assert_eq!(parse_hotkey_map(&serialized), parsed);
    }

    #[test]
    fn keystroke_matching_and_display_formatting() {
        let map = HotkeyMap::new();
        for (press, expected) in [
            ("ctrl-n", Some("add-url")),
            ("ctrl-o", Some("add-url")),
            ("ctrl-shift-p", Some("pause-all")),
            ("ctrl-=", Some("zoom-in")),
            ("ctrl-shift-+", Some("zoom-in")),
            ("ctrl-5", Some("go-history")),
            ("delete", Some("delete")),
            ("n", None),
            ("ctrl-alt-n", None),
        ] {
            let ks = Keystroke::parse(press).unwrap();
            assert_eq!(command_for_keystroke(&ks, &map), expected, "{press}");
        }
        let ctrl = if cfg!(target_os = "macos") { "⌘" } else { "Ctrl" };
        assert_eq!(format_binding("ctrl+shift+p"), format!("{ctrl} + Shift + P"));
        assert_eq!(format_menu_binding("ctrl+shift+p"), format!("{ctrl}+Shift+P"));
        assert_eq!(format_menu_binding("ctrl+="), format!("{ctrl}++"));
        assert_eq!(format_binding("ctrl+="), format!("{ctrl} + ="));
        assert_eq!(format_binding("ctrl+-"), format!("{ctrl} + −"));
    }
}
