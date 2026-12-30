//! Opens files and folders. A checked build notes what it would open instead, because a check must not start programs.

#[cfg(feature = "driver")]
use std::path::Path;

use gpui_kit::App;
use mossdl_platform_shell::shell_open;

/// Whether the call was noted in place of being done.
#[cfg_attr(not(feature = "driver"), allow(unused_variables))]
pub(crate) fn noted(what: &str, path: &str) -> Result<bool, String> {
    #[cfg(feature = "driver")]
    if let Some(log) = std::env::var_os("MOSSDL_DRIVER_OPENED") {
        use std::io::Write as _;
        // Fails like the real thing when nothing is there.
        if !path.starts_with("http") && !Path::new(path).exists() {
            return Err(crate::i18n::fill("native.pathMissing", &[("path", &path.to_string())]));
        }
        let mut log = std::fs::OpenOptions::new().create(true).append(true).open(log).map_err(|e| e.to_string())?;
        return writeln!(log, "{what} {path}").map(|()| true).map_err(|e| e.to_string());
    }
    Ok(false)
}

pub fn open(path: String) -> Result<(), String> {
    if noted("open", &path)? { Ok(()) } else { shell_open::open_path_blocking(path) }
}

/// A page in the person's own browser.
pub fn browse(url: &str, cx: &App) {
    match noted("browse", url) {
        Ok(true) => {}
        Ok(false) => cx.open_url(url),
        Err(error) => eprintln!("[mossdl-ui] {url} not opened: {error}"),
    }
}

pub fn open_with(path: String) -> Result<(), String> {
    if noted("open-with", &path)? { Ok(()) } else { shell_open::open_with_blocking(path) }
}

pub fn reveal(path: String) -> Result<(), String> {
    if noted("reveal", &path)? { Ok(()) } else { shell_open::reveal_in_folder_blocking(path) }
}
