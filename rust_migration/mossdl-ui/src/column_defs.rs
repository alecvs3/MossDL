//! Canonical column definitions for every table in MossDL.
//!
//! Adding a new table to the Explorer column system requires only adding a
//! `TableId` variant and a `const &[ColumnDef]` slice here.

use serde::{Deserialize, Serialize};

use crate::column_layout::ColumnDef;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TableId {
    Downloads,
    Explore,
    History,
    CaptchasHistory,
    RoutesLocations,
    RoutesProxies,
}

impl TableId {
    pub const fn slug(self) -> &'static str {
        match self {
            Self::Downloads => "downloads",
            Self::Explore => "explore",
            Self::History => "history",
            Self::CaptchasHistory => "captchas-history",
            Self::RoutesLocations => "routes",
            Self::RoutesProxies => "proxies",
        }
    }

    pub const fn defs(self) -> &'static [ColumnDef] {
        match self {
            Self::Downloads => DOWNLOAD_COLUMNS,
            Self::Explore => EXPLORE_COLUMNS,
            Self::History => HISTORY_COLUMNS,
            Self::CaptchasHistory => CAPTCHA_HISTORY_COLUMNS,
            Self::RoutesLocations => LOCATION_COLUMNS,
            Self::RoutesProxies => PROXY_COLUMNS,
        }
    }
}

pub const DOWNLOAD_COLUMNS: &[ColumnDef] = &[
    ColumnDef::locked("select", 44.0).description("exploreExt.rowSelect"),
    ColumnDef::flex("name", "downloads.columns.name", 148.0).sortable().description("native.colName"),
    ColumnDef::fixed("status", "downloads.columns.status", 126.0, 108.0, 360.0).sortable().description("native.colStatus"),
    ColumnDef::fixed("host", "downloads.columns.host", 132.0, 92.0, 420.0).drop_order(4).sortable().description("native.colHost"),
    ColumnDef::fixed("speed", "downloads.columns.speed", 104.0, 78.0, 280.0).drop_order(6).sortable().description("native.colSpeed"),
    ColumnDef::fixed("eta", "downloads.columns.eta", 70.0, 54.0, 200.0).right().drop_order(5).sortable().description("native.colEta"),
    ColumnDef::fixed("progress", "downloads.columns.progress", 114.0, 92.0, 340.0).sortable().description("native.colProgress"),
    ColumnDef::fixed("size", "downloads.columns.size", 156.0, 134.0, 360.0).right().sortable().description("native.colSize"),
    ColumnDef::fixed("type", "downloads.columns.type", 74.0, 56.0, 180.0).center().drop_order(3).hidden_by_default().description("native.colType"),
    ColumnDef::fixed("added", "downloads.columns.added", 104.0, 72.0, 260.0).right().drop_order(1).hidden_by_default().description("native.colAdded"),
    ColumnDef::fixed("folder", "native.savedTo", 180.0, 100.0, 540.0).drop_order(2).hidden_by_default().description("native.colFolder"),
    ColumnDef::locked("actions", 76.0).pin_end().description("native.colActions"),
];

pub const EXPLORE_COLUMNS: &[ColumnDef] = &[
    ColumnDef::locked("select", 40.0).description("exploreExt.rowSelect"),
    ColumnDef::flex("name", "explore.columns.name", 180.0).sortable().description("native.colItemName"),
    ColumnDef::fixed("kind", "explore.columns.kind", 64.0, 52.0, 140.0).drop_order(4).sortable().description("exploreExt.filterGroupFileType"),
    ColumnDef::fixed("size", "explore.columns.size", 76.0, 60.0, 180.0).right().sortable().description("native.colFileSize"),
    ColumnDef::fixed("host", "explore.columns.host", 124.0, 80.0, 320.0).drop_order(3).sortable().description("native.colWhere"),
    ColumnDef::fixed("match", "native.match", 96.0, 68.0, 180.0).drop_order(5).sortable().description("native.colMatch"),
    ColumnDef::fixed("added", "downloads.columns.added", 84.0, 64.0, 160.0).right().drop_order(2).hidden_by_default().description("native.colFound"),
    ColumnDef::fixed("url", "routesExt.address", 210.0, 110.0, 600.0).drop_order(1).hidden_by_default().description("native.colUrl"),
    ColumnDef::locked("actions", 78.0).pin_end().description("native.colActions"),
];

pub const HISTORY_COLUMNS: &[ColumnDef] = &[
    ColumnDef::locked("expand", 28.0).description("native.colTimeline"),
    ColumnDef::flex("name", "history.columns.name", 160.0).sortable().description("native.colFile"),
    ColumnDef::fixed("activity", "native.activity", 104.0, 76.0, 220.0).drop_order(4).description("native.colSteps"),
    ColumnDef::fixed("size", "history.columns.size", 80.0, 60.0, 180.0).right().sortable().description("native.colFileSize"),
    ColumnDef::fixed("took", "history.columns.took", 82.0, 74.0, 160.0).right().drop_order(3).sortable().description("native.colTook"),
    ColumnDef::fixed("status", "history.columns.status", 112.0, 88.0, 240.0).sortable().description("native.colFinal"),
    ColumnDef::fixed("host", "history.columns.host", 126.0, 74.0, 260.0).drop_order(2).sortable().description("native.colSource"),
    ColumnDef::fixed("folder", "native.savedTo", 180.0, 100.0, 520.0).drop_order(1).hidden_by_default().description("native.colFolder"),
    ColumnDef::fixed("finished", "history.columns.finished", 96.0, 70.0, 200.0).right().sortable().description("native.colFinished"),
    ColumnDef::locked("actions", 54.0).pin_end().description("native.colActions"),
];

pub const CAPTCHA_HISTORY_COLUMNS: &[ColumnDef] = &[
    ColumnDef::flex("type", "routesExt.colCaptcha", 160.0).sortable().description("native.colCaptcha"),
    ColumnDef::fixed("site", "routesExt.colSite", 150.0, 90.0, 300.0).drop_order(4).sortable().description("native.colSite"),
    ColumnDef::fixed("outcome", "routesExt.colOutcome", 88.0, 70.0, 160.0).sortable().description("native.colResult"),
    ColumnDef::fixed("solver", "routesExt.colSolvedBy", 120.0, 72.0, 240.0).drop_order(3).sortable().description("native.colSolver"),
    ColumnDef::fixed("took", "routesExt.colTook", 64.0, 48.0, 140.0).right().drop_order(2).sortable().description("native.colSolveTime"),
    ColumnDef::fixed("task", "shellExt.addUrlDownload", 160.0, 86.0, 360.0).drop_order(1).hidden_by_default().description("native.colTask"),
    ColumnDef::fixed("when", "routesExt.colWhen", 82.0, 60.0, 160.0).right().sortable().description("native.colWhen"),
];

pub const LOCATION_COLUMNS: &[ColumnDef] = &[
    ColumnDef::locked("pick", 30.0).description("native.colPickServer"),
    ColumnDef::flex("name", "routesExt.location", 136.0).sortable().description("native.colRegion"),
    ColumnDef::fixed("endpoint", "routesExt.server", 168.0, 104.0, 380.0).drop_order(2).hidden_by_default().sortable().description("native.colEndpoint"),
    ColumnDef::fixed("ip", "routesExt.exitIp", 116.0, 84.0, 220.0).drop_order(3).sortable().description("native.colExitIp"),
    ColumnDef::fixed("latency", "routes.columns.latency", 76.0, 58.0, 150.0).right().sortable().description("native.colLatency"),
    ColumnDef::fixed("checked", "routesExt.checked", 84.0, 64.0, 160.0).right().drop_order(1).hidden_by_default().description("native.colChecked"),
    ColumnDef::locked("actions", 44.0).pin_end().description("native.colActions"),
];

pub const PROXY_COLUMNS: &[ColumnDef] = &[
    ColumnDef::locked("select", 30.0).description("exploreExt.rowSelect"),
    ColumnDef::locked("status", 22.0).description("native.colHealth"),
    ColumnDef::flex("address", "settingsExt.sectionProxy", 150.0).sortable().description("settingsExt.proxyAddress"),
    ColumnDef::fixed("type", "routes.columns.protocol", 68.0, 52.0, 130.0).drop_order(3).sortable().description("routes.columns.protocol"),
    ColumnDef::fixed("latency", "routes.columns.latency", 78.0, 58.0, 150.0).right().sortable().description("native.colLatency"),
    ColumnDef::fixed("ip", "routesExt.exitIp", 124.0, 86.0, 240.0).drop_order(2).sortable().description("native.colEgress"),
    ColumnDef::fixed("checked", "routesExt.checked", 88.0, 62.0, 160.0).right().drop_order(1).sortable().description("native.colChecked"),
    ColumnDef::fixed("enabled", "common.on", 58.0, 50.0, 100.0).center().sortable().description("native.colUseProxy"),
    ColumnDef::locked("actions", 36.0).pin_end().description("native.colActions"),
];
