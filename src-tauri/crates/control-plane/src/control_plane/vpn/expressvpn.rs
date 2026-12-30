//! ExpressVPN's own command-line program. Its service locks up when asked twice at once, so every call waits its turn.

use super::program::{on_path, NoRun, Programs, Said};
use serde_json::{json, Map, Value};
use std::io::Write as _;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

pub(super) const NAME: &str = "expressvpnctl";
const SETUP: &str = "https://www.expressvpn.com/setup";
static ONE_AT_A_TIME: Mutex<()> = Mutex::new(());

pub(crate) fn turn() -> MutexGuard<'static, ()> {
    ONE_AT_A_TIME.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn ask(programs: &Programs, args: &[&str], seconds: u64) -> Result<Said, String> {
    let limit = seconds.max(4).to_string();
    let all: Vec<&str> = ["-t", &limit].into_iter().chain(args.iter().copied()).collect();
    let _turn = turn();
    programs.run(NAME, &all, Duration::from_secs(seconds + 5)).map_err(|why| match why {
        NoRun::NotInstalled => "ExpressVPN desktop app is not installed.".into(),
        NoRun::TooLong => "ExpressVPN did not answer in time.".into(),
        NoRun::Failed(why) => why,
    })
}

fn detail(said: &Said) -> String {
    [&said.err, &said.out].into_iter().find(|text| !text.is_empty()).cloned().unwrap_or_else(|| format!("exit {}", said.code))
}

/// Run it and fail with ExpressVPN's own words when it says no.
fn told(programs: &Programs, what: &str, args: &[&str], seconds: u64) -> Result<(), String> {
    let said = ask(programs, args, seconds)?;
    if said.code == 0 { Ok(()) } else { Err(format!("ExpressVPN {what} failed: {}", detail(&said))) }
}

pub(super) fn parse_status(text: &str) -> Map<String, Value> {
    let low = text.to_lowercase();
    let lines: Vec<&str> = text.lines().map(str::trim).filter(|line| !line.is_empty()).collect();
    let first = lines.first().copied().unwrap_or_default();
    let silent = ["timed out", "cannot connect", "localsocket", "daemon is not", "daemon inactive"].iter().any(|word| low.contains(word));
    let logged_in = !silent && !low.contains("not logged in") && !first.is_empty();
    let place = first.get(..13).filter(|start| logged_in && start.eq_ignore_ascii_case("connected to ")).map(|_| first[13..].trim());
    let mut region = place.unwrap_or_default().to_owned();
    let (mut protocol, mut lock, mut split) = ("", "", "");
    for (name, value) in lines.iter().skip(1).filter_map(|line| line.split_once(':')) {
        match name.to_lowercase().as_str() {
            "location" if region.is_empty() => region = value.trim().into(),
            "protocol in use" => protocol = value.trim(),
            "network lock" => lock = value.trim(),
            "split tunnel" => split = value.trim(),
            _ => {}
        }
    }
    let Value::Object(parsed) = json!({
        "service_running": !silent, "logged_in": logged_in, "connected": place.is_some(), "region": region, "protocol": protocol,
        "network_lock": lock, "split_tunnel": split, "raw": text,
    }) else { unreachable!("an object was written") };
    parsed
}

fn base(installed: bool) -> Value {
    let (system, tool) = match std::env::consts::OS {
        "windows" => ("windows", on_path("winget").map(|_| ("winget", "Install ExpressVPN (winget)"))),
        "macos" => ("mac", on_path("brew").map(|_| ("brew", "Install ExpressVPN (Homebrew)"))),
        _ => ("linux", None),
    };
    json!({
        "installed": installed, "service_running": false, "logged_in": false, "connected": false, "regions": [], "regions_loading": false,
        "install_url": format!("https://www.expressvpn.com/latest#{system}"), "setup_url": SETUP,
        "can_auto_install": tool.is_some(), "install_method": tool.map(|t| t.0), "install_label": tool.map(|t| t.1),
    })
}

/// `regions`: with the list of locations. `brief`: only what a route check needs; each further question starts the program again.
pub(crate) fn status(programs: &Programs, regions: bool, brief: bool) -> Value {
    let Some(path) = programs.find(NAME) else { return base(false) };
    let mut answer = base(true);
    answer["cli_path"] = json!(path);
    let failed = |mut answer: Value, why: String| {
        answer["error"] = json!(why);
        answer
    };
    let said = match ask(programs, &["status"], 8) {
        Ok(said) if said.code == 0 => said,
        Ok(said) => {
            let why = [said.err, said.out].into_iter().find(|text| !text.is_empty());
            return failed(answer, why.unwrap_or_else(|| "ExpressVPN background service is not responding.".into()));
        }
        Err(why) => return failed(answer, why),
    };
    let parsed = parse_status(&said.out);
    let logged_in = parsed["logged_in"] == true;
    let get = |what: &str, seconds| ask(programs, &["get", what], seconds).map(|said| said.out.trim().to_owned());
    let more = || -> Result<Value, String> {
        let known = |ip: String| if ip.eq_ignore_ascii_case("unknown") { String::new() } else { ip };
        let (mut smart, mut inside, mut home, mut places) = Default::default();
        if logged_in {
            if !brief {
                smart = get("smart", 6)?;
                inside = known(get("vpnip", 6)?);
            }
            home = known(get("pubip", 6)?);
            if regions {
                places = get("regions", 8)?;
            }
        }
        let places: Vec<&str> = places.lines().map(str::trim).filter(|place| !place.is_empty() && !place.eq_ignore_ascii_case("smart")).collect();
        Ok(json!({ "smart_location": smart, "vpn_ip": inside, "pub_ip": home, "regions_loading": logged_in && regions && places.is_empty(), "regions": places }))
    };
    match more() {
        Ok(Value::Object(more)) => {
            let answer_fields = answer.as_object_mut().expect("an object was written");
            answer_fields.extend(more);
            answer_fields.extend(parsed);
            answer
        }
        Ok(_) => answer,
        Err(why) => failed(answer, why),
    }
}

/// Whether and where it is connected, with one start of the program.
pub(super) fn state(programs: &Programs) -> Value {
    if programs.find(NAME).is_none() {
        return json!({ "installed": false, "logged_in": false, "connected": false, "region": "" });
    }
    let said = match ask(programs, &["status"], 8) {
        Ok(said) => said,
        Err(why) => return json!({ "installed": true, "logged_in": false, "connected": false, "region": "", "error": why }),
    };
    let parsed = parse_status(if said.code == 0 { &said.out } else { "" });
    let mut answer = json!({ "installed": true, "logged_in": parsed["logged_in"], "connected": parsed["connected"], "region": parsed["region"] });
    if said.code != 0 {
        answer["error"] = json!(detail(&said));
    }
    answer
}

/// Deletes the file with the activation code, whatever happens.
struct CodeFile(std::path::PathBuf);

impl Drop for CodeFile {
    fn drop(&mut self) {
        if let Err(why) = std::fs::remove_file(&self.0) {
            eprintln!("[VPN_CODE_FILE] the file with the activation code is still there: {why}");
        }
    }
}

pub(super) fn log_in(programs: &Programs, code: &str) -> Result<Value, String> {
    let code: String = code.split_whitespace().collect();
    if code.is_empty() {
        return Err("ExpressVPN activation code is required".into());
    }
    // The program takes the code only from a file, which keeps it out of the list of running programs.
    let path = std::env::temp_dir().join(format!("mossdl-{}.txt", crate::control_plane::wave4_rpc::new_uuid_v4()?));
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&path).map_err(|e| format!("ExpressVPN login failed: {e}"))?;
    let kept = CodeFile(path);
    writeln!(file, "{code}").map_err(|e| format!("ExpressVPN login failed: {e}"))?;
    drop(file);
    told(programs, "login", &["login", &kept.0.to_string_lossy()], 30)?;
    drop(kept);
    ask(programs, &["background", "enable"], 8)?;
    Ok(status(programs, true, false))
}

pub(super) fn log_out(programs: &Programs) -> Result<Value, String> {
    told(programs, "logout", &["logout"], 15)?;
    Ok(status(programs, true, false))
}

pub(super) fn connect(programs: &Programs, region: Option<&str>) -> Result<Value, String> {
    let target = region.map(str::trim).filter(|region| !region.is_empty()).unwrap_or("smart");
    ask(programs, &["background", "enable"], 8)?; // so that its window need not be open
    told(programs, "connect", &["connect", target], 30).map_err(|why| {
        if why.to_lowercase().contains("access is denied") {
            "ExpressVPN requires elevated permissions on this machine. Switch regions in the ExpressVPN app or run background mode.".into()
        } else {
            why
        }
    })?;
    let started = Instant::now();
    while !ask(programs, &["get", "connectionstate"], 6)?.out.trim().eq_ignore_ascii_case("connected") && started.elapsed() < Duration::from_secs(20) {
        std::thread::sleep(programs.pause);
    }
    Ok(status(programs, true, false))
}

pub(super) fn disconnect(programs: &Programs) -> Result<Value, String> {
    told(programs, "disconnect", &["disconnect"], 15)?;
    Ok(status(programs, true, false))
}

/// "USA - New York" and "usa-new-york" are one place.
pub(crate) fn slug(name: &str) -> String {
    let mut out = String::new();
    for letter in name.to_lowercase().chars() {
        if letter.is_ascii_alphanumeric() {
            out.push(letter);
        } else if !out.is_empty() && !out.ends_with('-') {
            out.push('-');
        }
    }
    out.trim_end_matches('-').to_owned()
}

/// The place a saved route stands for, as `slug` writes it.
pub(crate) fn place_of(route: &str) -> &str {
    let rest = route.strip_prefix("sys-expressvpn-").unwrap_or(route);
    rest.strip_prefix("expressvpn-").unwrap_or(rest)
}

pub(crate) fn is_smart(place: &str) -> bool {
    place == "smart" || place.starts_with("smart-")
}

/// Connect a saved route: the region this started, or None when it was connected already, and the state.
pub(super) fn connect_saved(programs: &Programs, route: &str) -> Result<(Option<String>, Value), String> {
    let place = place_of(route);
    let smart = is_smart(place);
    let now = status(programs, !smart, false);
    if now["logged_in"] != true {
        return Err(now["error"].as_str().unwrap_or("Install ExpressVPN and sign in before connecting.").to_owned());
    }
    let target = if smart {
        "smart".to_owned()
    } else {
        now["regions"].as_array().into_iter().flatten().filter_map(Value::as_str).find(|region| slug(region) == place).map(String::from)
            .ok_or_else(|| format!("ExpressVPN location '{place}' is unavailable. Refresh the location list."))?
    };
    if now["connected"] == true {
        let at = slug(now["region"].as_str().unwrap_or_default());
        if at == slug(&target) || smart && at.starts_with("smart-") {
            return Ok((None, now));
        }
    }
    let after = connect(programs, Some(&target))?;
    if after["connected"] != true {
        return Err(after["error"].as_str().unwrap_or("ExpressVPN did not confirm the connection.").to_owned());
    }
    Ok((after["region"].as_str().map(String::from), after))
}

pub(super) fn install() -> Result<Value, String> {
    let (tool, args): (&str, &[&str]) = match std::env::consts::OS {
        "windows" => ("winget", &["install", "--id", "ExpressVPN.ExpressVPN", "--exact", "--source", "winget", "--accept-package-agreements", "--accept-source-agreements"]),
        "macos" => ("brew", &["install", "--cask", "expressvpn"]),
        _ => ("", &[]),
    };
    let program = Some(tool).filter(|tool| !tool.is_empty() && !cfg!(test)).and_then(on_path)
        .ok_or("Automatic install is unavailable on this system; use the direct download link.")?;
    super::program::start(&program, args)?;
    Ok(json!({ "started": true, "method": tool }))
}
