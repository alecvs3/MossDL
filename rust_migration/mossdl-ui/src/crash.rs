//! When MossDL crashes: a report is written while the program dies, and a second one offers it.
//!
//! GPUI ends the program when drawing or a click panics, so the window itself cannot be saved. The
//! panic hook still runs. It writes the report and starts this program again with [`FLAG`], which
//! shows only `crash_view`. If even that fails, the next normal start offers the report.

use std::backtrace::Backtrace;
use std::panic::PanicHookInfo;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};

use crate::report::crash_report;

/// `--crash-report FILE`, then the arguments of the program that crashed.
pub const FLAG: &str = "--crash-report";
const NEW: &str = "crash-report.txt";
/// Offered already, but not yet in the log.
const SHOWN: &str = "crash-report.shown.txt";
const LAST: &str = "crash-report.last.txt";

static OFFERED: AtomicBool = AtomicBool::new(false);

fn message(info: &PanicHookInfo<'_>) -> String {
    let payload = info.payload();
    let text = payload.downcast_ref::<&str>().map(|text| text.to_string()).or_else(|| payload.downcast_ref::<String>().cloned());
    text.unwrap_or_else(|| "no message".into())
}

/// A crash window that crashes too must not open the next one.
fn is_crash_window(args: &[String]) -> bool {
    args.iter().any(|arg| arg == FLAG)
}

/// Call this on the window's thread, once, before anything is drawn. `args` are without the program's name.
pub fn watch(data_dir: &Path, args: Vec<String>) {
    if is_crash_window(&args) {
        return;
    }
    let folder = data_dir.join("logs");
    let window_thread = std::thread::current().id();
    let print = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        print(info);
        let thread = std::thread::current();
        let text = message(info);
        // The panic after this one's panic: the reason is already written down.
        let ends = text.contains("cannot unwind") || text.contains("in a destructor");
        let file = folder.join(NEW);
        if !(ends && file.exists()) {
            let place = info.location().map(ToString::to_string).unwrap_or_default();
            let report = crash_report(&text, &place, thread.name().unwrap_or("unnamed"), &Backtrace::force_capture().to_string());
            if let Err(error) = std::fs::create_dir_all(&folder).and_then(|()| std::fs::write(&file, report)) {
                eprintln!("[mossdl-ui] [CRASH] report not written: {error}");
                return;
            }
        }
        // Other threads catch their panics, and the program goes on.
        if (ends || thread.id() == window_thread) && !OFFERED.swap(true, Ordering::SeqCst) {
            if let Err(error) = offer(&file, &args) {
                eprintln!("[mossdl-ui] [CRASH] the next start offers the report: {error}");
            }
        }
    }));
}

/// For the live checks: panics while drawing when the file in `MOSSDL_DRIVER_PANIC` names this window.
#[inline]
pub(crate) fn crash_if_asked(_window: &str) {
    #[cfg(feature = "driver")]
    if std::env::var_os("MOSSDL_DRIVER_PANIC").and_then(|file| std::fs::read_to_string(file).ok()).is_some_and(|asked| asked.trim() == _window) {
        panic!("a check asked for this: https://host.test/f/1?token=abc password=hunter2");
    }
}

fn offer(file: &Path, args: &[String]) -> Result<(), String> {
    #[cfg(feature = "driver")]
    if std::env::var_os("GPUI_KIT_DRIVER").is_some() {
        // A checked program must not open a window in front of this person.
        return crate::opener::noted("crash-window", &file.to_string_lossy()).map(drop);
    }
    let program = std::env::current_exe().map_err(|e| e.to_string())?;
    Command::new(program).arg(FLAG).arg(file).args(args).spawn().map(drop).map_err(|e| e.to_string())
}

/// What the crash window was started with: the report, and how to start MossDL again.
pub struct Crashed {
    pub file: PathBuf,
    pub args: Vec<String>,
}

pub fn crashed(args: &[String]) -> Option<Crashed> {
    let at = args.iter().position(|arg| arg == FLAG)?;
    let file = PathBuf::from(args.get(at + 1)?);
    // Links given to the last start were taken over then, and the window should be seen now.
    let again = |arg: &&String| !arg.contains("://") && !arg.starts_with("magnet:") && *arg != "--hidden";
    Some(Crashed { file, args: args[at + 2..].iter().filter(again).cloned().collect() })
}

impl Crashed {
    /// The report, which from now on counts as offered.
    pub fn take(&self) -> Result<String, String> {
        let report = std::fs::read_to_string(&self.file).map_err(|e| format!("{}: {e}", self.file.display()))?;
        std::fs::rename(&self.file, self.file.with_file_name(SHOWN)).map_err(|e| e.to_string())?;
        Ok(report)
    }

    pub fn start_again(&self) -> Result<(), String> {
        let program = std::env::current_exe().map_err(|e| e.to_string())?;
        Command::new(program).args(&self.args).spawn().map(drop).map_err(|e| e.to_string())
    }
}

/// The report of the last run, if it crashed.
#[derive(Debug, PartialEq)]
pub struct LastCrash {
    pub report: String,
    /// The crash window has shown it.
    pub offered: bool,
}

/// Read once at the start; the file is kept under another name.
pub fn last_crash(data_dir: &Path) -> Option<LastCrash> {
    let folder = data_dir.join("logs");
    let mut found = None;
    for (name, offered) in [(SHOWN, true), (NEW, false)] {
        let file = folder.join(name);
        if !file.exists() {
            continue;
        }
        match std::fs::read_to_string(&file).and_then(|report| std::fs::rename(&file, folder.join(LAST)).map(|()| report)) {
            Ok(report) => found = Some(LastCrash { report, offered }),
            Err(error) => eprintln!("[mossdl-ui] [CRASH] {} not read: {error}", file.display()),
        }
    }
    found
}

/// A normal end: a panic that another thread survived is not a crash.
pub fn ended_well(data_dir: &Path) {
    let folder = data_dir.join("logs");
    let file = folder.join(NEW);
    if file.exists() {
        if let Err(error) = std::fs::rename(&file, folder.join(LAST)) {
            eprintln!("[mossdl-ui] [CRASH] {} not put away: {error}", file.display());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_report_is_offered_once() {
        let dir = std::env::temp_dir().join(format!("mossdl-crash-{}", std::process::id()));
        let file = dir.join("logs").join(NEW);
        std::fs::create_dir_all(dir.join("logs")).unwrap();
        assert_eq!(last_crash(&dir), None);
        std::fs::write(&file, "one").unwrap();
        assert_eq!(last_crash(&dir), Some(LastCrash { report: "one".into(), offered: false }));
        assert_eq!(last_crash(&dir), None);
        std::fs::write(&file, "two").unwrap();
        let args = ["mossdl", FLAG, &file.to_string_lossy(), "--data-dir", "D:/x", "--hidden", "https://h.test/a"].map(String::from);
        let shown = crashed(&args).unwrap();
        assert_eq!(shown.args, ["--data-dir", "D:/x"]);
        assert!(is_crash_window(&args[1..]) && !is_crash_window(&shown.args));
        assert_eq!(shown.take().unwrap(), "two");
        assert_eq!(last_crash(&dir), Some(LastCrash { report: "two".into(), offered: true }));
        std::fs::write(&file, "three").unwrap();
        ended_well(&dir);
        assert_eq!(last_crash(&dir), None);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
