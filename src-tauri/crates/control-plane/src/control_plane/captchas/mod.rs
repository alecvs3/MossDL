//! Captchas while the Python engine sleeps: the solvers' settings, and what an earlier engine left waiting for the
//! user. An engine that runs owns them, because the downloads that wait for the answers live in it.

mod desk;
mod settings;

pub(super) use desk::waiting;

use super::router::{RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use serde_json::Value;

pub(super) const CALLS: &[&str] = &[
    "captcha_get_config", "captcha_set_config", "captcha_check_balance", "flaresolverr_check_health", "flaresolverr_configure",
    "captcha_list_pending", "captcha_get_active_ui", "captcha_get_challenge", "captcha_solve", "captcha_skip", "captcha_handoff_open",
];
/// These keep nothing in the engine.
const ALWAYS: &[&str] = &["captcha_check_balance", "flaresolverr_check_health"];

impl RustControlPlane {
    pub(super) fn try_handle_captchas(&self, store: &RustTaskStore, method: &str, params: &Value, python_running: bool) -> Result<RouteDecision, String> {
        let forward = |reason| Ok(RouteDecision::ForwardToPython { reason });
        if python_running && !ALWAYS.contains(&method) {
            return forward("engine_owns_open_captchas");
        }
        if matches!(method, "captcha_get_config" | "captcha_set_config" | "captcha_check_balance") && !self.secrets.available() {
            return forward("keychain_needs_python");
        }
        let answer = match method {
            "captcha_get_config" => settings::config(store, &self.secrets)?,
            "captcha_set_config" => settings::set_config(store, &self.secrets, if params["config"].is_object() { &params["config"] } else { params })?,
            "captcha_check_balance" => match self.direct.way_for(store, None)? {
                Ok(way) => settings::balance(way, &self.secrets, params["solver_id"].as_str().unwrap_or("twocaptcha"))?,
                Err(reason) => return forward(reason),
            },
            "flaresolverr_check_health" => settings::flaresolverr_health(store)?,
            "flaresolverr_configure" => settings::flaresolverr_configure(store, params["endpoint"].as_str())?,
            _ => return self.captcha_desk(store, method, params),
        };
        Ok(RouteDecision::Handled(answer))
    }
}
