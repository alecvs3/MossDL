//! The clipboard. A driven window must neither see nor replace what this person copied, so it uses a file instead.

use gpui_kit::*;

/// The file a driven window uses. `None` in a driven window without one means: no clipboard at all.
#[cfg(feature = "driver")]
fn stand_in() -> Option<Option<std::path::PathBuf>> {
    std::env::var_os("GPUI_KIT_DRIVER").map(|_| std::env::var_os("MOSSDL_DRIVER_CLIPBOARD").map(Into::into))
}

pub fn copied_text(cx: &App) -> Option<String> {
    #[cfg(feature = "driver")]
    if let Some(file) = stand_in() {
        return std::fs::read_to_string(file?).ok();
    }
    cx.read_from_clipboard().and_then(|item| item.text())
}

pub fn copy_text(text: String, cx: &mut App) {
    #[cfg(feature = "driver")]
    if let Some(file) = stand_in() {
        if let Some(Err(error)) = file.map(|file| std::fs::write(file, &text)) {
            eprintln!("[mossdl-ui] clipboard file not written: {error}");
        }
        return;
    }
    cx.write_to_clipboard(ClipboardItem::new_string(text));
}
