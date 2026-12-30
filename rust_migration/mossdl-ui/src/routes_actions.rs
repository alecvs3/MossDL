//! What the Connections page asks the engine to do. A route counts as in use or up only when the
//! engine's answer says so.

use std::time::Duration;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::clipboard::copy_text;
use crate::i18n::{fill, t};
use crate::live::NO_ENGINE;
use crate::routes_data::{check_route, Health, Route};
use crate::shell_view::MossdlAppView;

/// How long "Undo" stays after removing locations. The engine is only asked to delete afterwards.
pub const UNDO_TIME: Duration = Duration::from_secs(6);
/// Checks are network probes, so only a few run at once.
const CHECKS_AT_ONCE: usize = 4;

#[derive(Clone)]
pub enum RouteCommand {
    Use(String),
    /// Choose the connection for new downloads without connecting now.
    UseForNew(String),
    Disconnect,
    NextBest,
    Check(Vec<String>),
    SetDefault(Option<String>),
    SetEnabled(Vec<String>, bool),
    Remove(Vec<String>, String),
    NewTorCircuit(String),
    /// The text and what it is, for the message.
    Copy(String, &'static str),
    OpenUrl(String),
    ShowSetup(String),
    /// The region the next ExpressVPN connection uses.
    ExpressRegion(String),
}

pub struct Undo {
    pub label: String,
    pub ids: Vec<String>,
    /// Tells this removal's timer from an earlier one's.
    serial: usize,
}

/// A click that carries out `command`.
pub fn run(command: RouteCommand, cx: &Context<MossdlAppView>) -> impl Fn(&ClickEvent, &mut Window, &mut App) {
    let view = cx.weak_entity();
    move |_, _, cx| {
        // A click cannot outlive the view it is drawn in.
        let _ = view.update(cx, |this, cx| this.run_route_command(command.clone(), cx));
    }
}

impl MossdlAppView {
    /// Every route except those just removed.
    pub(crate) fn routes(&self) -> Vec<Route> {
        let undo = self.routes_ui.undo.as_ref();
        let removed = |id: &String| undo.is_some_and(|u| u.ids.contains(id)) || self.routes_ui.deleting.contains(id);
        let all = self.live.section("routes").as_array().into_iter().flatten();
        all.filter_map(Route::from_value).filter(|r| !removed(&r.id)).collect()
    }

    pub(crate) fn active_route_id(&self) -> String {
        match self.model.settings.get_str("routes", "activeLocation") {
            None | Some("" | "auto") => "direct".into(),
            Some(id) => id.into(),
        }
    }

    /// Write down which route the engine now uses, then read everything else again.
    fn engine_switched_to(&mut self, id: &str, cx: &mut Context<Self>) {
        if let Err(error) = self.model.set_setting("routes", "activeLocation", Value::String(id.into())) {
            self.push_toast(error);
        }
        self.refresh(cx);
    }

    pub(crate) fn run_route_command(&mut self, command: RouteCommand, cx: &mut Context<Self>) {
        self.routes_ui.menu = None;
        match command {
            RouteCommand::Use(id) => self.connect_route(id, cx),
            RouteCommand::Disconnect => self.disconnect_route(cx),
            RouteCommand::NextBest => self.next_best_route(cx),
            RouteCommand::Check(ids) => self.check_routes(ids, cx),
            RouteCommand::Remove(ids, label) => self.remove_routes(ids, label, cx),
            RouteCommand::Copy(text, said) => {
                copy_text(text, cx);
                self.push_toast(t(said).to_string());
            }
            RouteCommand::OpenUrl(url) => crate::opener::browse(&url, cx),
            RouteCommand::ExpressRegion(region) => {
                if let Some(form) = self.routes_ui.setup.as_mut() {
                    form.region = region;
                }
            }
            RouteCommand::ShowSetup(provider) => {
                self.routes_ui.provider = Some(provider);
                self.routes_ui.guide = true;
            }
            RouteCommand::UseForNew(id) => {
                let patch = json!({ "settings": { "routes": { "activeLocation": id } } });
                self.call("ui_settings_update", patch, cx, move |this, answer, cx| match answer {
                    Ok(_) => this.engine_switched_to(&id, cx),
                    Err(error) => this.push_toast(fill("routesExt.couldNotSave", &[("error", &error.to_string())])),
                });
            }
            RouteCommand::SetDefault(id) => {
                let name = id.as_ref().map(|id| self.route_name(id));
                let params = json!({ "profile_id": id.unwrap_or_default() });
                self.call("vpn_set_default", params, cx, move |this, answer, _| match answer {
                    Ok(answer) => {
                        this.routes_ui.default_vpn = answer["default_route_id"].as_str().unwrap_or_default().into();
                        this.push_toast(match name {
                            Some(name) => fill("native.defaultVpnSet", &[("name", &name)]),
                            None => t("native.defaultVpnCleared").into(),
                        });
                    }
                    Err(error) => this.push_toast(error),
                });
            }
            RouteCommand::SetEnabled(ids, enabled) => {
                let routes = self.routes().into_iter().filter(|r| ids.contains(&r.id));
                let changed: Vec<Value> = routes
                    .map(|mut route| {
                        route.raw["enabled"] = enabled.into();
                        route.raw
                    })
                    .collect();
                self.routes_job(cx, move |engine| {
                    changed.into_iter().try_for_each(|route| engine.request("route_save", route).map(|_| ()))
                });
            }
            RouteCommand::NewTorCircuit(id) => {
                self.mark_checking(&id);
                let params = json!({ "profile_id": id });
                self.call("tor_rotate_circuit", params, cx, move |this, answer, _| match answer {
                    Ok(answer) => {
                        let health = Health::from_engine(&answer["health"]);
                        this.push_toast(match &health.ip {
                            Some(ip) => fill("native.torNewCircuit", &[("ip", ip)]),
                            None => t("native.torRequested").into(),
                        });
                        this.routes_ui.health.insert(id, health);
                    }
                    Err(error) => {
                        this.push_toast(fill("native.torFailed", &[("error", &error.to_string())]));
                        this.check_failed(id, error);
                    }
                });
            }
        }
        cx.notify();
    }

    /// Work whose result shows in the next snapshot; a failure becomes a message.
    fn routes_job(
        &mut self,
        cx: &mut Context<Self>,
        job: impl FnOnce(&dyn crate::live::EngineApi) -> Result<(), String> + Send + 'static,
    ) {
        self.work(cx, job, |this, answer, cx| {
            if let Err(error) = answer {
                this.push_toast(error);
            }
            this.refresh(cx);
        });
    }

    fn route_name(&self, id: &str) -> String {
        self.routes().iter().find(|r| r.id == id).map_or_else(|| id.to_string(), Route::name)
    }

    fn mark_checking(&mut self, id: &str) {
        if self.live.connected() {
            self.routes_ui.health.entry(id.into()).or_default().checking = true;
        }
    }

    /// Without an engine nothing was checked, so nothing is recorded.
    fn check_failed(&mut self, id: String, error: String) {
        if self.live.connected() {
            self.routes_ui.health.insert(id, Health::failed(error));
        }
    }

    pub(crate) fn check_routes(&mut self, ids: Vec<String>, cx: &mut Context<Self>) {
        if !self.live.connected() {
            return self.push_toast(NO_ENGINE);
        }
        for id in ids {
            if !self.routes_ui.check_queue.contains(&id) {
                self.routes_ui.check_queue.push_back(id);
            }
        }
        self.run_checks(cx);
    }

    fn run_checks(&mut self, cx: &mut Context<Self>) {
        while self.routes_ui.checks_running < CHECKS_AT_ONCE {
            let Some(id) = self.routes_ui.check_queue.pop_front() else { return };
            // It can have been removed while it waited.
            let Some(route) = self.routes().into_iter().find(|r| r.id == id) else { continue };
            self.routes_ui.checks_running += 1;
            self.mark_checking(&id);
            self.work(cx, move |engine| check_route(engine, &route), move |this, answer, cx| {
                this.routes_ui.checks_running -= 1;
                this.routes_ui.health.insert(id, answer.unwrap_or_else(Health::failed));
                this.run_checks(cx);
            });
        }
    }

    fn connect_route(&mut self, id: String, cx: &mut Context<Self>) {
        if self.routes().iter().any(|r| r.id == id && r.is_direct()) {
            return self.disconnect_route(cx);
        }
        if self.routes_ui.switching {
            return;
        }
        self.routes_ui.switching = true;
        self.mark_checking(&id);
        let name = self.route_name(&id);
        self.call("vpn_connect", json!({ "profile_id": id }), cx, move |this, answer, cx| {
            this.routes_ui.switching = false;
            let answer = match answer {
                Ok(answer) => answer,
                Err(error) => {
                    this.push_toast(fill("native.connectFailed", &[("name", &name), ("error", &error.to_string())]));
                    return this.check_failed(id, error);
                }
            };
            let mut health = Health::from_engine(&answer["health"]);
            health.healthy = answer["connected"].as_bool().unwrap_or(false);
            health.tunnel = Some(answer["tunnel"].clone()).filter(Value::is_object);
            if health.healthy {
                health.error = None;
                let ip = health.ip.as_ref().map(|ip| format!(" · {ip}")).unwrap_or_default();
                let already = answer["already_connected"] == true;
                let said = fill(if already { "native.alreadyConnected" } else { "native.switchedTo" }, &[("name", &name)]);
                this.push_toast(format!("{said}{ip}"));
            } else {
                let error = health.error.get_or_insert_with(|| t("native.connectionFailed").into()).clone();
                // The engine keeps the choice even when its check fails, so do not say nothing changed.
                this.push_toast(fill("native.selectedCheckFailed", &[("name", &name), ("error", &error.to_string())]));
            }
            this.routes_ui.health.insert(id.clone(), health);
            // This result is fresh; opening the page must not check it a second time.
            this.routes_ui.checked_active = Some(id.clone());
            this.engine_switched_to(answer["active_route_id"].as_str().unwrap_or(&id), cx);
        });
    }

    fn disconnect_route(&mut self, cx: &mut Context<Self>) {
        if std::mem::replace(&mut self.routes_ui.switching, true) {
            return;
        }
        self.call("vpn_disconnect", json!({}), cx, |this, answer, cx| {
            this.routes_ui.switching = false;
            match answer {
                Ok(answer) => {
                    let active = answer["active_route_id"].as_str().unwrap_or("direct").to_string();
                    if let Some(previous) = answer["previous_route_id"].as_str().filter(|id| *id != active) {
                        this.routes_ui.health.remove(previous);
                    }
                    this.engine_switched_to(&active, cx);
                    this.routes_ui.checked_active = Some(active.clone());
                    this.check_routes(vec![active], cx);
                }
                Err(error) => this.push_toast(fill("native.disconnectFailed", &[("error", &error.to_string())])),
            }
        });
    }

    fn next_best_route(&mut self, cx: &mut Context<Self>) {
        if std::mem::replace(&mut self.routes_ui.finding_next, true) {
            return;
        }
        let params = json!({ "current": self.active_route_id() });
        self.call("route_next_healthy", params, cx, |this, answer, cx| {
            this.routes_ui.finding_next = false;
            let answer = match answer {
                Ok(answer) => answer,
                Err(error) => return this.push_toast(error),
            };
            let Some(route) = Route::from_value(&answer["route"]) else {
                return this.push_toast(t("routesExt.noOtherHealthyConnection"));
            };
            if answer["health"].is_object() {
                let mut health = Health::from_engine(&answer["health"]);
                health.ip = health.ip.or_else(|| answer["new_ip"].as_str().map(str::to_string));
                this.routes_ui.health.insert(route.id.clone(), health);
                this.routes_ui.checked_active = Some(route.id.clone());
            }
            this.push_toast(fill("routesExt.downloadsNowUse", &[("name", &route.name())]));
            // Show the location it picked, also when another provider has it.
            this.routes_ui.provider = route.provider_id().map(str::to_string).or(this.routes_ui.provider.take());
            this.routes_ui.picked = Some(route.id.clone());
            this.engine_switched_to(&route.id, cx);
        });
    }

    /// Hide the routes now and delete them once "Undo" is gone.
    fn remove_routes(&mut self, ids: Vec<String>, label: String, cx: &mut Context<Self>) {
        if !self.live.connected() {
            return self.push_toast(NO_ENGINE);
        }
        self.delete_removed_routes(cx);
        self.routes_ui.selection.selected_ids.retain(|id| !ids.contains(id));
        self.routes_ui.removals += 1;
        let serial = self.routes_ui.removals;
        let timer = cx.background_executor().timer(UNDO_TIME);
        cx.spawn(async move |this, cx| {
            timer.await;
            // The window can close first; then nothing is deleted.
            let _ = this.update(cx, |this, cx| {
                if this.routes_ui.undo.as_ref().is_some_and(|undo| undo.serial == serial) {
                    this.delete_removed_routes(cx);
                    cx.notify();
                }
            });
        })
        .detach();
        self.routes_ui.undo = Some(Undo { label, ids, serial });
    }

    fn delete_removed_routes(&mut self, cx: &mut Context<Self>) {
        let Some(Undo { label, ids, .. }) = self.routes_ui.undo.take() else { return };
        self.routes_ui.deleting.extend(ids.iter().cloned());
        let doomed = ids.clone();
        self.work(
            cx,
            move |engine| {
                let delete = |id: &String| engine.request("route_delete", json!({ "profile_id": id })).err();
                let failed: Vec<String> = doomed.iter().filter_map(delete).collect();
                // Read the list again before the rows may show, so deleted ones do not flash back.
                Ok((failed, engine.request("routes_list", json!({}))?))
            },
            move |this, answer: Result<(Vec<String>, Value), String>, cx| {
                this.routes_ui.deleting.retain(|id| !ids.contains(id));
                match answer {
                    Ok((failed, list)) => {
                        if list.is_array() {
                            this.live.sections.insert("routes".into(), list);
                        }
                        if let Some(error) = failed.first() {
                            this.push_toast(fill("native.removeFailed", &[("name", &label), ("error", &error.to_string())]));
                        }
                    }
                    Err(error) => this.push_toast(error),
                }
                this.refresh(cx);
            },
        );
    }
}
