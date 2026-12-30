//! Wave 7 Rust Explore runtime crate.
//!
//! Dependency-injected via `ExploreHostDeps` so `mossdl-control-plane` owns routes,
//! SQLite storage, secrets, events, and helper IPC without any circular crate graph.
//! Untrusted HTML parsing and contextual ranking are executed out-of-process through
//! `ExploreHostDeps::call_helper_rpc("explore_rank_page", ...)` for `panic = "abort"` safety.

pub mod crawl;
pub mod extractors;
pub mod file_details;
pub mod follower;
pub mod host_deps;
pub mod http;
pub mod page_window;
pub mod search;
pub mod session;
pub mod shortlink;
pub mod simple;

#[cfg(test)]
mod tests;

use std::sync::Arc;

use crate::file_details::FileDetailsService;
use crate::host_deps::ExploreHostDeps;
use crate::http::{ExploreHttpClient, LiveHttpClient};
use crate::page_window::PageWindowRegistry;
use crate::session::ExploreSessionState;
use crate::simple::FaviconService;

/// Top-level runtime holding all Wave 7 Explore services and shared in-memory state.
pub struct ExploreRuntime {
    pub deps: Arc<dyn ExploreHostDeps>,
    pub http: Arc<dyn ExploreHttpClient>,
    pub session: Arc<ExploreSessionState>,
    pub favicons: Arc<FaviconService>,
    pub page_windows: Arc<PageWindowRegistry>,
    pub file_details: Arc<FileDetailsService>,
}

impl ExploreRuntime {
    pub fn new(deps: Arc<dyn ExploreHostDeps>) -> Arc<Self> {
        let http: Arc<dyn ExploreHttpClient> = Arc::new(LiveHttpClient::new());
        Self::with_http(deps, http)
    }

    pub fn with_http(deps: Arc<dyn ExploreHostDeps>, http: Arc<dyn ExploreHttpClient>) -> Arc<Self> {
        let session = Arc::new(ExploreSessionState::default());
        let favicons = Arc::new(FaviconService::new(
            deps.data_dir().join("favicons"),
            Arc::clone(&deps),
            Arc::clone(&http),
        ));
        let page_windows = Arc::new(PageWindowRegistry::new(
            Arc::clone(&deps),
            Arc::clone(&session),
        ));
        let file_details = Arc::new(FileDetailsService::new(
            Arc::clone(&deps),
            Arc::clone(&http),
        ));
        Arc::new(Self {
            deps,
            http,
            session,
            favicons,
            page_windows,
            file_details,
        })
    }
}
