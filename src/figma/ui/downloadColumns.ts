// Column sets for the app's tables. Sizes follow TanStack Table's model:
// `size` is the starting width, `minSize`/`maxSize` bound every resize, and a
// dragged column clamps at its minimum instead of disappearing.
import type { ColumnDef } from "../../lib/columnLayout";

export const DOWNLOAD_COLUMNS_KEY = "nexload.columns.downloads.v3";

export const DOWNLOAD_COLUMNS: ColumnDef[] = [
  // Affordance columns are locked: never resized, moved or hidden.
  { id: "select", title: "", size: 36, minSize: 36, maxSize: 36, locked: true, description: "Select" },
  { id: "name", title: "File", titleKey: "downloads.columns.name", minSize: 160, flex: true, sortKey: "name" },
  { id: "status", title: "Status", titleKey: "downloads.columns.status", size: 132, minSize: 112, maxSize: 480 },
  { id: "host", dropOrder: 4, title: "Host", titleKey: "downloads.columns.host", size: 140, minSize: 100, maxSize: 560, description: "Site the download comes from" },
  { id: "speed", dropOrder: 6, title: "Speed", titleKey: "downloads.columns.speed", size: 118, minSize: 88, maxSize: 360, sortKey: "speed" },
  { id: "eta", dropOrder: 5, title: "ETA", titleKey: "downloads.columns.eta", size: 78, minSize: 60, maxSize: 280, align: "right" },
  { id: "pct", title: "Progress", titleKey: "downloads.columns.progress", size: 124, minSize: 104, maxSize: 400, description: "How much is downloaded" },
  { id: "size", title: "Size", titleKey: "downloads.columns.size", size: 148, minSize: 136, maxSize: 400, align: "right", sortKey: "size" },
  { id: "type", dropOrder: 3, title: "Type", titleKey: "downloads.columns.type", size: 74, minSize: 56, maxSize: 240, align: "center", hiddenByDefault: true },
  { id: "added", dropOrder: 1, title: "Added", titleKey: "downloads.columns.added", size: 116, minSize: 76, maxSize: 360, hiddenByDefault: true, description: "When the download was added" },
  { id: "folder", dropOrder: 2, title: "Saved to", size: 220, minSize: 110, maxSize: 720, hiddenByDefault: true, description: "Destination folder" },
  { id: "actions", title: "", size: 78, minSize: 78, maxSize: 78, align: "right", locked: true, pinEnd: true, description: "Row actions" },
];

export const EXPLORE_COLUMNS_KEY = "nexload.columns.explore.v3";

export const EXPLORE_COLUMNS: ColumnDef[] = [
  { id: "select", title: "", size: 30, minSize: 30, maxSize: 30, locked: true, description: "Select" },
  { id: "name", title: "Name", titleKey: "explore.columns.name", minSize: 280, flex: true, sortKey: "name" },
  { id: "kind", title: "Type", titleKey: "explore.columns.kind", size: 64, minSize: 54, maxSize: 120, sortKey: "kind", description: "File type" },
  { id: "size", title: "Size", titleKey: "explore.columns.size", size: 76, minSize: 62, maxSize: 160, align: "right", sortKey: "size" },
  { id: "host", dropOrder: 3, title: "Host", titleKey: "explore.columns.host", size: 124, minSize: 80, maxSize: 320, sortKey: "host", description: "Where the file is hosted" },
  { id: "match", dropOrder: 4, title: "Match", size: 82, minSize: 68, maxSize: 160, sortKey: "match", description: "How likely this is the download you want" },
  { id: "added", dropOrder: 2, title: "Added", titleKey: "explore.columns.added", size: 82, minSize: 66, maxSize: 140, align: "right", sortKey: "added", hiddenByDefault: true, description: "When it was found" },
  { id: "url", dropOrder: 1, title: "Address", size: 240, minSize: 120, maxSize: 700, hiddenByDefault: true, description: "Full link" },
  { id: "actions", title: "", size: 56, minSize: 56, maxSize: 56, align: "right", locked: true, pinEnd: true, description: "Row actions" },
];

export const LOCATION_COLUMNS_KEY = "nexload.columns.vpn-locations.v2";

export const LOCATION_COLUMNS: ColumnDef[] = [
  { id: "status", title: "", size: 30, minSize: 30, maxSize: 30, locked: true, description: "Pick this server" },
  { id: "name", title: "Location", minSize: 150, flex: true, sortKey: "name" },
  { id: "endpoint", title: "Server", size: 180, minSize: 110, maxSize: 400, sortKey: "endpoint", hiddenByDefault: true, description: "WireGuard server address (also shown in the side panel)" },
  { id: "ip", title: "Exit IP", size: 124, minSize: 90, maxSize: 220, description: "Public address seen through this route" },
  { id: "latency", title: "Latency", size: 76, minSize: 60, maxSize: 140, align: "right", sortKey: "latency" },
  { id: "checked", title: "Checked", size: 88, minSize: 64, maxSize: 160, align: "right", hiddenByDefault: true },
  { id: "actions", title: "", size: 36, minSize: 36, maxSize: 36, align: "right", locked: true, pinEnd: true, description: "Row actions" },
];

export const PROXY_COLUMNS_KEY = "nexload.columns.proxies.v1";

export const PROXY_COLUMNS: ColumnDef[] = [
  { id: "select", title: "", size: 30, minSize: 30, maxSize: 30, locked: true, description: "Select" },
  { id: "status", title: "", size: 22, minSize: 22, maxSize: 22, locked: true, description: "Last check result" },
  { id: "address", title: "Proxy", minSize: 170, flex: true, sortKey: "address" },
  { id: "type", title: "Type", size: 64, minSize: 52, maxSize: 110, sortKey: "type" },
  { id: "latency", title: "Latency", size: 76, minSize: 60, maxSize: 140, align: "right", sortKey: "latency" },
  { id: "ip", title: "Exit IP", size: 130, minSize: 90, maxSize: 220 },
  { id: "checked", title: "Checked", size: 88, minSize: 64, maxSize: 160, align: "right" },
  { id: "enabled", title: "On", titleKey: "routes.columns.enabled", size: 64, minSize: 56, maxSize: 100, align: "center", description: "Use this proxy" },
  { id: "actions", title: "", size: 34, minSize: 34, maxSize: 34, align: "right", locked: true, pinEnd: true, description: "Row actions" },
];

export const HISTORY_COLUMNS_KEY = "nexload.columns.history.v3";

export const HISTORY_COLUMNS: ColumnDef[] = [
  { id: "expand", title: "", size: 24, minSize: 24, maxSize: 24, locked: true, description: "Show what happened" },
  { id: "name", title: "File", titleKey: "history.columns.name", minSize: 200, flex: true },
  { id: "activity", dropOrder: 4, title: "Activity", size: 104, minSize: 80, maxSize: 200, description: "Captchas and shortlink steps" },
  { id: "size", title: "Size", titleKey: "history.columns.size", size: 80, minSize: 60, maxSize: 180, align: "right" },
  { id: "took", dropOrder: 3, title: "Took", titleKey: "history.columns.took", size: 76, minSize: 58, maxSize: 160, align: "right" },
  { id: "status", title: "Status", titleKey: "history.columns.status", size: 116, minSize: 104, maxSize: 240 },
  { id: "host", dropOrder: 2, title: "Host", titleKey: "history.columns.host", size: 130, minSize: 70, maxSize: 260 },
  { id: "folder", dropOrder: 1, title: "Saved to", size: 200, minSize: 110, maxSize: 600, hiddenByDefault: true },
  { id: "finished", title: "Finished", titleKey: "history.columns.finished", size: 96, minSize: 72, maxSize: 200, align: "right" },
  { id: "actions", title: "", size: 52, minSize: 52, maxSize: 52, align: "right", locked: true, pinEnd: true, description: "Row actions" },
];
