//! Looking at a file on the web without downloading it, on the route its download would use.

use super::route::{resolve_route_unthrottled, ResolvedRoute, RouteCheck};
use super::{browser_hooks, link, may_go_direct, RustDirectTransferHost};
use crate::archive::preview::{Behind, NoFile};
use crate::archive::ranges::Way;
use crate::control_plane::plugin_intake::{find_link, plugin_of};
use crate::control_plane::store::RustTaskStore;
use mossdl_plugins::BrowserHooks;
use std::sync::Arc;
use std::time::Duration;

impl RustDirectTransferHost {
    /// The route, checked for leaks when it is a VPN. The inner error says why only the engine can use it.
    fn look_route(&self, store: &RustTaskStore, requested: Option<&str>) -> Result<Result<ResolvedRoute, &'static str>, String> {
        let settings = store.get_settings()?;
        let route = match resolve_route_unthrottled(store, &settings, requested, self.vpn())? {
            RouteCheck::Ready(route) => route,
            RouteCheck::Fallback(why) => return Ok(Err(why)),
            RouteCheck::Blocked(why) => return Err(why),
            RouteCheck::Held { reason, detail } => return Err(self.held(None, reason, &detail)),
        };
        if !may_go_direct(&settings) {
            self.verify_system_vpn_egress(&route)?;
        }
        Ok(Ok(route))
    }

    pub(crate) fn way_for(&self, store: &RustTaskStore, requested: Option<&str>) -> Result<Result<Way, &'static str>, String> {
        let route = match self.look_route(store, requested)? {
            Ok(route) => route,
            Err(why) => return Ok(Err(why)),
        };
        let watched = route.kind == "system_vpn" && route.vpn_off.is_none() && !may_go_direct(&store.get_settings()?);
        let (up, profile) = (Arc::clone(&self.vpn().up), route.profile_id);
        Ok(Ok(Way { proxy: route.proxy_url, open: Arc::new(move || !watched || up(&profile)) }))
    }

    /// The file a page leads to, found by its plugin.
    pub(crate) fn file_behind(&self, store: &RustTaskStore, url: &str, requested: Option<&str>, limit: Duration) -> Result<Behind, NoFile> {
        let engine = |why: &str| NoFile::Engine(why.to_owned());
        if let Some(why) = plugin_of(url).map(|id| store.plugin_needs_engine(&id)).transpose().map_err(NoFile::Failed)?.flatten() {
            return Err(engine(why));
        }
        let route = self.look_route(store, requested).map_err(NoFile::Failed)?.map_err(engine)?;
        let hooks = BrowserHooks { limit: Some(limit), ..browser_hooks(&route, &self.vpn().up, self.dev_log.get().cloned(), None) };
        let request = link::FindRequest { url: url.to_owned(), task_id: None, proxy: route.proxy_url, route_key: route.profile_id, hooks };
        match find_link(request) {
            Ok(found) => Ok(Behind { url: found.url, headers: found.headers }),
            Err(link::NoLink::Engine(why)) => Err(NoFile::Engine(why)),
            Err(link::NoLink::Failed(why) | link::NoLink::Stopped(why)) => Err(NoFile::Failed(why)),
        }
    }
}
