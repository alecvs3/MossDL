//! Runs a VPN app's own command-line program, out of sight and with a time limit.

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc::{channel, Receiver};
use std::time::{Duration, Instant};

pub(crate) struct Said {
    pub code: i32,
    pub out: String,
    pub err: String,
}

#[derive(Debug, PartialEq)]
pub(crate) enum NoRun {
    NotInstalled,
    TooLong,
    Failed(String),
}

/// Where the programs are. Tests use stand-ins from a folder and never reach the ones on this computer.
#[derive(Clone)]
pub(crate) struct Programs {
    stand_ins: Option<PathBuf>,
    /// Between two questions whether it is connected yet.
    pub pause: Duration,
}

impl Programs {
    pub fn system() -> Self {
        let stand_ins = cfg!(test).then(|| std::env::var_os("MOSSDL_TEST_VPN_PROGRAMS").map(PathBuf::from).unwrap_or_default());
        Self { stand_ins, pause: Duration::from_millis(1500) }
    }

    #[cfg(test)]
    pub fn in_folder(folder: &Path) -> Self {
        Self { stand_ins: Some(folder.to_owned()), pause: Duration::from_millis(10) }
    }

    pub fn find(&self, name: &str) -> Option<PathBuf> {
        if let Some(folder) = &self.stand_ins {
            let program = folder.join(if cfg!(windows) { format!("{name}.cmd") } else { name.to_owned() });
            return Some(program).filter(|path| path.is_file());
        }
        let on_path_first = name == super::tailscale::NAME;
        let known = || places(name).iter().map(PathBuf::from).find(|path| path.is_file());
        if on_path_first { on_path(name).or_else(known) } else { known().or_else(|| on_path(name)) }
    }

    pub fn run(&self, name: &str, args: &[&str], limit: Duration) -> Result<Said, NoRun> {
        run(&self.find(name).ok_or(NoRun::NotInstalled)?, args, limit)
    }
}

fn places(name: &str) -> &'static [&'static str] {
    match (std::env::consts::OS, name) {
        ("windows", "expressvpnctl") => &[
            r"C:\Program Files\ExpressVPN\expressvpnctl.exe",
            r"C:\Program Files (x86)\ExpressVPN\expressvpnctl.exe",
            r"C:\Program Files (x86)\ExpressVPN\services\expressvpnctl.exe",
            r"C:\Program Files\ExpressVPN\services\expressvpnctl.exe",
        ],
        ("macos", "expressvpnctl") => &["/Applications/ExpressVPN.app/Contents/MacOS/expressvpnctl"],
        (_, "expressvpnctl") => &["/opt/expressvpn/bin/expressvpnctl", "/usr/bin/expressvpnctl", "/usr/local/bin/expressvpnctl"],
        ("windows", "tailscale") => &[r"C:\Program Files\Tailscale\tailscale.exe", r"C:\Program Files (x86)\Tailscale\tailscale.exe"],
        ("macos", "tailscale") => &["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale"],
        (_, "tailscale") => &["/usr/bin/tailscale", "/usr/local/bin/tailscale"],
        _ => &[],
    }
}

pub(in crate::control_plane) fn on_path(name: &str) -> Option<PathBuf> {
    let file = if cfg!(windows) { format!("{name}.exe") } else { name.to_owned() };
    // winget is an alias that Windows does not let anyone open as a file, so its target is not looked at.
    std::env::split_paths(&std::env::var_os("PATH")?).map(|folder| folder.join(&file)).find(|path| path.symlink_metadata().is_ok_and(|m| !m.is_dir()))
}

fn command(program: &Path, args: &[&str]) -> Command {
    let mut command = Command::new(program);
    command.args(args).stdin(Stdio::null());
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000); // CREATE_NO_WINDOW
    mossdl_platform_shell::shell_open::sanitize_host_env(&mut command);
    command
}

/// Reads on a thread of its own, so that a full pipe never stops the program.
fn read_all(mut from: impl Read + Send + 'static) -> Receiver<String> {
    let (tell, told) = channel();
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        let read = from.read_to_end(&mut bytes);
        if let Err(why) = read {
            eprintln!("[VPN_PROGRAM] its answer was cut off: {why}");
        }
        let _ = tell.send(String::from_utf8_lossy(&bytes).trim().to_owned()); // nobody waits any more after the limit
    });
    told
}

pub(crate) fn run(program: &Path, args: &[&str], limit: Duration) -> Result<Said, NoRun> {
    let failed = |why: std::io::Error| NoRun::Failed(why.to_string());
    let ends = Instant::now() + limit;
    let mut child = command(program, args).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().map_err(failed)?;
    let (out, err) = (child.stdout.take().map(read_all), child.stderr.take().map(read_all));
    let status = loop {
        if let Some(status) = child.try_wait().map_err(failed)? {
            break status;
        }
        if Instant::now() >= ends {
            if let Err(why) = child.kill().and_then(|()| child.wait()) {
                eprintln!("[VPN_PROGRAM] it did not answer and could not be ended: {why}");
            }
            return Err(NoRun::TooLong);
        }
        std::thread::sleep(Duration::from_millis(15));
    };
    // A service it started may hold the pipe open, so this waits no longer than the limit either.
    let text = |pipe: Option<Receiver<String>>| {
        pipe.map_or(Ok(String::new()), |told| told.recv_timeout(ends.saturating_duration_since(Instant::now()).max(Duration::from_millis(200))))
            .map_err(|_| NoRun::TooLong)
    };
    Ok(Said { code: status.code().unwrap_or(-1), out: text(out)?, err: text(err)? })
}

/// Start a program and leave it to itself, such as an installer.
pub(super) fn start(program: &Path, args: &[&str]) -> Result<(), String> {
    let mut child = command(program, args).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(|why| why.to_string())?;
    std::thread::spawn(move || child.wait());
    Ok(())
}
