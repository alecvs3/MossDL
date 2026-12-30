//! The folder window of Windows. A checked build takes the answer from a file instead, because nothing can click there.

use std::path::PathBuf;

pub fn pick_directory(start: Option<PathBuf>) -> Option<PathBuf> {
    #[cfg(feature = "driver")]
    {
        // Without an answer it is as if the person closed the window: a real one would wait on their screen for ever.
        let Some(answer) = std::env::var_os("MOSSDL_DRIVER_FOLDER") else {
            eprintln!("[mossdl-ui] folder window not opened in a checked build (start: {start:?})");
            return None;
        };
        match std::fs::read_to_string(&answer) {
            Ok(folder) => Some(folder.trim().into()),
            Err(error) => {
                eprintln!("[mossdl-ui] no folder in {}: {error}", answer.display());
                None
            }
        }
    }
    #[cfg(not(feature = "driver"))]
    mossdl_platform_shell::dialogs::pick_directory(start)
}
