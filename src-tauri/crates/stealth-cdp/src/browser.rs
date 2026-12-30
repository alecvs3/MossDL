//! Clearcote Chromium process launcher & isolated BrowserContext manager.

use std::path::PathBuf;
use std::process::Stdio;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::{Child, Command};

use crate::page::StealthPage;
use crate::transport::CdpTransport;

/// Verified fingerprint-safe Clearcote launch arguments (0 fingerprint diffs vs stock).
/// Never includes `--disable-gpu`, `--single-process`, `--enable-automation`, or
/// `chrome-headless-shell`.
pub const CLEARCOTE_SAFE_ARGS: &[&str] = &[
    "--headless=new",
    "--no-startup-window",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-default-apps",
    "--disable-component-extensions-with-background-pages",
    "--metrics-recording-only",
    "--no-first-run",
    "--no-default-browser-check",
    "--disk-cache-size=1",
    "--media-cache-size=1",
    "--disable-gpu-shader-disk-cache",
    "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,InterestFeedContentSuggestions,SpareRendererForSitePerProcess,BackForwardCache",
    "--window-size=1280,720",
    // Solves share one browser: a tab behind another must run at full speed. Playwright passes the same three.
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
];

#[derive(Debug, Clone)]
pub struct LaunchOptions {
    pub executable_path: PathBuf,
    pub extra_args: Vec<String>,
    pub startup_timeout: Duration,
}

impl LaunchOptions {
    pub fn new(executable_path: impl Into<PathBuf>) -> Self {
        Self {
            executable_path: executable_path.into(),
            extra_args: Vec::new(),
            startup_timeout: Duration::from_secs(15),
        }
    }
}

pub struct StealthBrowser {
    child: Child,
    user_data_dir: PathBuf,
    transport: CdpTransport,
    closed: bool,
    /// Ends the browser with this program, however that ends.
    #[cfg(windows)]
    _job: Option<crate::job::Job>,
}

impl StealthBrowser {
    pub async fn launch(opts: LaunchOptions) -> Result<Self, String> {
        let user_data_dir = create_ephemeral_profile_dir()?;
        let result = Self::launch_in(opts, user_data_dir.clone()).await;
        if result.is_err() {
            let _ = std::fs::remove_dir_all(&user_data_dir);
        }
        result
    }

    async fn launch_in(opts: LaunchOptions, user_data_dir: PathBuf) -> Result<Self, String> {

        let mut cmd = Command::new(&opts.executable_path);
        cmd.arg("--remote-debugging-port=0")
            .arg(format!("--user-data-dir={}", user_data_dir.display()))
            .args(CLEARCOTE_SAFE_ARGS)
            .args(&opts.extra_args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to spawn Clearcote ({}): {e}", opts.executable_path.display()))?;

        #[cfg(windows)]
        let job = child.raw_handle().and_then(crate::job::Job::holding);

        let stderr = child
            .stderr
            .take()
            .ok_or_else(|| "Clearcote stderr pipe unavailable".to_owned())?;

        let ws_url = tokio::time::timeout(opts.startup_timeout, read_ws_endpoint(stderr))
            .await
            .map_err(|_| "Timed out waiting for Clearcote DevTools WebSocket endpoint".to_owned())??;

        let transport = CdpTransport::connect(&ws_url).await?;

        Ok(Self {
            child,
            user_data_dir,
            transport,
            closed: false,
            #[cfg(windows)]
            _job: job,
        })
    }

    pub fn is_alive(&self) -> bool {
        !self.transport.is_closed()
    }

    pub fn pid(&self) -> Option<u32> {
        self.child.id()
    }

    pub fn transport(&self) -> &CdpTransport {
        &self.transport
    }

    /// Create an isolated BrowserContext (private cookie jar + optional proxy).
    pub async fn new_context(&self, proxy_server: Option<&str>) -> Result<StealthContext, String> {
        let mut params = json!({ "disposeOnDetach": true });
        if let Some(proxy) = proxy_server {
            params["proxyServer"] = Value::String(proxy.to_owned());
        }
        let res = self
            .transport
            .send("Target.createBrowserContext", params, None)
            .await?;
        let context_id = res
            .get("browserContextId")
            .and_then(|v| v.as_str())
            .ok_or_else(|| "Target.createBrowserContext missing browserContextId".to_owned())?
            .to_owned();

        Ok(StealthContext {
            context_id,
            transport: self.transport.clone(),
        })
    }

    pub async fn close(mut self) -> Result<(), String> {
        self.closed = true;
        let _ = self.transport.send("Browser.close", json!({}), None).await;
        let _ = tokio::time::timeout(Duration::from_secs(3), self.child.wait()).await;
        let _ = self.child.kill().await;
        // Its helper processes let go of their files a moment later.
        for _ in 0..10 {
            match std::fs::remove_dir_all(&self.user_data_dir) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => tokio::time::sleep(Duration::from_millis(100)).await,
                _ => return Ok(()),
            }
        }
        Err(format!("profile left behind for the next sweep: {}", self.user_data_dir.display()))
    }
}

impl Drop for StealthBrowser {
    fn drop(&mut self) {
        if !self.closed {
            let _ = self.child.start_kill();
            let _ = std::fs::remove_dir_all(&self.user_data_dir);
        }
    }
}

pub struct StealthContext {
    context_id: String,
    transport: CdpTransport,
}

impl StealthContext {
    pub fn id(&self) -> &str {
        &self.context_id
    }

    pub async fn new_page(&self, width: u32, height: u32) -> Result<StealthPage, String> {
        let target = self
            .transport
            .send(
                "Target.createTarget",
                json!({
                    "url": "about:blank",
                    "browserContextId": self.context_id,
                    "width": width,
                    "height": height,
                }),
                None,
            )
            .await?;
        let target_id = target
            .get("targetId")
            .and_then(|v| v.as_str())
            .ok_or_else(|| "Target.createTarget missing targetId".to_owned())?
            .to_owned();

        let attach = self
            .transport
            .send(
                "Target.attachToTarget",
                json!({
                    "targetId": target_id,
                    "flatten": true,
                }),
                None,
            )
            .await?;
        let session_id = attach
            .get("sessionId")
            .and_then(|v| v.as_str())
            .ok_or_else(|| "Target.attachToTarget missing sessionId".to_owned())?
            .to_owned();

        // Enable only Page (for load events/frames) — NEVER Runtime.enable or Console.enable!
        self.transport
            .send("Page.enable", json!({}), Some(&session_id))
            .await?;
        // Checks wait for a page that has the focus, and only one tab can really have it.
        self.transport
            .send("Emulation.setFocusEmulationEnabled", json!({ "enabled": true }), Some(&session_id))
            .await?;

        Ok(StealthPage::new(target_id, session_id, self.transport.clone()))
    }

    pub async fn close(self) -> Result<(), String> {
        self.transport
            .send(
                "Target.disposeBrowserContext",
                json!({ "browserContextId": self.context_id }),
                None,
            )
            .await?;
        Ok(())
    }

    /// Context-scoped cookies via `Storage.getCookies(browserContextId)`.
    pub async fn cookies(&self) -> Result<Vec<Value>, String> {
        let res = self
            .transport
            .send(
                "Storage.getCookies",
                json!({ "browserContextId": self.context_id }),
                None,
            )
            .await?;
        Ok(res
            .get("cookies")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default())
    }

    /// Context-scoped cookie injection via `Storage.setCookies(browserContextId)`.
    pub async fn set_cookies(&self, cookies: Vec<Value>) -> Result<(), String> {
        self.transport
            .send(
                "Storage.setCookies",
                json!({
                    "browserContextId": self.context_id,
                    "cookies": cookies,
                }),
                None,
            )
            .await?;
        Ok(())
    }

    /// Configure browser download capture (`behavior: "deny"`, `eventsEnabled: true`)
    /// scoped to this `BrowserContext`.
    pub async fn set_download_behavior_deny(&self) -> Result<(), String> {
        self.transport
            .send(
                "Browser.setDownloadBehavior",
                json!({
                    "behavior": "deny",
                    "browserContextId": self.context_id,
                    "eventsEnabled": true,
                }),
                None,
            )
            .await?;
        Ok(())
    }
}

async fn read_ws_endpoint(stderr: tokio::process::ChildStderr) -> Result<String, String> {
    let mut reader = BufReader::new(stderr).lines();
    while let Ok(Some(line)) = reader.next_line().await {
        if let Some(pos) = line.find("DevTools listening on ") {
            let url = line[pos + "DevTools listening on ".len()..].trim();
            if url.starts_with("ws://") {
                let url = url.to_owned();
                // A browser whose messages nobody reads stops once the pipe is full.
                tokio::spawn(async move { while let Ok(Some(_)) = reader.next_line().await {} });
                return Ok(url);
            }
        }
    }
    Err("Clearcote exited before publishing DevTools WebSocket URL".to_owned())
}

const PROFILE_PREFIX: &str = "mossdl-clearcote-";

/// Remove profiles that programs left behind when they ended. On Windows a running browser holds its lock file open,
/// so only one that is just starting has to be spared; elsewhere age alone decides.
pub fn sweep_old_profiles() -> usize {
    let spare = Duration::from_secs(if cfg!(windows) { 600 } else { 86_400 });
    let Ok(entries) = std::fs::read_dir(std::env::temp_dir()) else { return 0 };
    let own = format!("{PROFILE_PREFIX}{}-", std::process::id());
    entries
        .flatten()
        .filter(|e| e.file_name().to_str().is_some_and(|n| n.starts_with(PROFILE_PREFIX) && !n.starts_with(&own)))
        .filter(|e| e.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).is_some_and(|age| age > spare))
        .filter(|e| match std::fs::remove_file(e.path().join("lockfile")) {
            Ok(()) => true,
            Err(err) => err.kind() == std::io::ErrorKind::NotFound,
        })
        .filter(|e| std::fs::remove_dir_all(e.path()).is_ok())
        .count()
}

fn create_ephemeral_profile_dir() -> Result<PathBuf, String> {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!(
        "{PROFILE_PREFIX}{}-{}",
        std::process::id(),
        nanos
    ));
    std::fs::create_dir_all(&dir)
        .map_err(|e| format!("Failed to create temp Clearcote profile dir: {e}"))?;
    Ok(dir)
}

pub fn default_clearcote_path() -> Option<PathBuf> {
    crate::manager::find_clearcote_executable()
}
