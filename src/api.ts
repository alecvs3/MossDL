import { invoke } from "@tauri-apps/api/core";
import type { ProviderTreeItem } from "./treePicker";
import { getActiveInteractionId, noteLiveWireIpc } from "./lib/livewire/tracker";
import { withActionKey } from "./lib/actionKey";

export type { ProviderTreeItem } from "./treePicker";

export type TaskState = "queued" | "pending_probe" | "resolving" | "preflight" | "needs_user" | "downloading" | "verifying" | "postprocessing" | "paused" | "retrying" | "completed" | "failed" | "canceled";
export type FileCategory = "video" | "audio" | "music" | "pictures" | "documents" | "archives" | "applications" | "code_data" | "subtitles" | "other" | string;
export type AppPage = "downloads" | "explore" | "collections" | "history" | "settings" | "captchas" | "routes";
export type SettingsTab = "general" | "media" | "network" | "appearance" | "notifications" | "captcha" | "routes" | "accounts" | "shortcuts";

export type MediaMode = "video_audio" | "audio_only" | "video_only";
export type MediaMaxResolution = "best" | "2160" | "1440" | "1080" | "720" | "480" | "360";
export type MediaContainer = "auto" | "mp4" | "mkv" | "webm";
export type MediaAudioFormat = "best" | "mp3" | "m4a" | "flac" | "opus";
export type MediaAudioBitrate = "320" | "192" | "128";
export type MediaSubtitlesMode = "off" | "embed" | "sidecar";
export type MediaPlaylistMode = "single" | "all";

export type MediaOptions = {
  mediaMode?: MediaMode;
  mediaMaxResolution?: MediaMaxResolution;
  mediaContainer?: MediaContainer;
  mediaAudioFormat?: MediaAudioFormat;
  mediaAudioBitrate?: MediaAudioBitrate;
  mediaSubtitles?: MediaSubtitlesMode;
  mediaSubtitleLang?: string;
  mediaEmbedMetadata?: boolean;
  mediaSkipSponsors?: boolean;
  mediaPlaylist?: MediaPlaylistMode;
  mediaFfmpegPath?: string;
  mediaCookiesBrowser?: string;
  /** Optional album/track metadata forwarded from tree selection for Spotify/Apple Music tagging. */
  trackMetadata?: Record<string, unknown>;
};

export type MediaCapabilities = {
  gallery_dl_available?: boolean;
  ytdlp_available: boolean;
  ytdlp_version: string | null;
  ytdlp_age_days?: number | null;
  ytdlp_stale?: boolean;
  ffmpeg_available: boolean;
  ffmpeg_path: string | null;
  ffmpeg_version: string | null;
  supports_dash_mux: boolean;
  supports_audio_convert: boolean;
  supports_embed: boolean;
};

export type YtdlpUpdateResult = {
  ok: boolean;
  previous_version: string | null;
  version: string | null;
  updated: boolean;
  restart_recommended: boolean;
};

export type MediaPlaylistEntry = {
  id: string;
  title: string;
  url: string;
  duration?: number | null;
  track_number?: number | null;
  artist?: string | null;
  album?: string | null;
  album_artist?: string | null;
  release_year?: number | string | null;
  genre?: string | null;
  thumbnail?: string | null;
  drm_protected?: boolean;
};

export type MediaInspection = {
  title: string;
  uploader: string;
  description?: string | null;
  duration: number | null;
  thumbnail: string | null;
  extractor: string | null;
  is_playlist: boolean;
  is_audio_collection?: boolean;
  playlist_count: number;
  entries?: MediaPlaylistEntry[];
  tree_items?: ProviderTreeItem[];
  available_heights: number[];
  has_subtitles: boolean;
  format_count: number;
};

export type MediaPreview = {
  url?: string;
  title?: string;
  author?: string;
  provider_name?: string;
  description?: string | null;
  duration?: number | null;
  thumbnail_data_url?: string | null;
};

export type Task = {
  id: string;
  /** Only on the answer of adding a link. */
  duplicate?: KnownDuplicate;
  /** Only on that answer: a stopped download from another host with the same name and size. */
  same_file?: { task_id: string; name: string; host: string };
  source_url: string;
  destination: string;
  display_name?: string;
  provider?: string;
  state: TaskState;
  size?: number;
  completed_bytes: number;
  error?: string;
  retry_count?: number;
  route_profile_id?: string;
  user_action?: string;
  user_challenge?: Record<string, unknown>;
  paused_reason?: string;
  /** Why the engine is holding a queued task back this tick (engine/service.py `_pump`). */
  queue_wait?: { code: string; label: string; until?: number } | null;
  selected_item_ids?: string[] | null;
  account_ref?: string | null;
  revision?: number;
  recovery_reason?: string | null;
  integrity?: Record<string, unknown>;
  category?: FileCategory | null;
  folder_path?: string | null;
  package_key?: string | null;
  package_part_number?: number | null;
  package_part_count?: number | null;
  package_leader_id?: string | null;
  browser_context?: Record<string, unknown>;
  speed_bytes_per_second?: number;
  average_speed_bytes_per_second?: number;
  eta_seconds?: number | null;
  backend?: string | null;
  attempt_count?: number;
  started_at?: number | null;
  finished_at?: number | null;
  telemetry_updated_at?: number | null;
  integrity_state?: string;
  stage?: string | null;
  stage_detail?: Record<string, unknown>;
  stage_entered_at?: number | null;
  stage_history?: Array<Record<string, unknown>>;
  /** Whether the server supports HTTP Range resume (false = Accept-Ranges: none). */
  accept_ranges?: boolean | null;
};

export type ParsedCurl = {
  url: string;
  method: string;
  headers: Record<string, string>;
  cookies?: string | null;
  referer?: string | null;
  user_agent?: string | null;
  proxy?: string | null;
  basic_auth?: { username: string; password: string } | null;
  output_filename?: string | null;
  insecure: boolean;
};

export type SelectionAggregate = {
  count: number;
  active_count: number;
  paused_count: number;
  completed_count: number;
  failed_count: number;
  queued_count: number;
  needs_user_count: number;
  total_bytes: number;
  downloaded_bytes: number;
  remaining_bytes: number;
  progress_percent: number;
  combined_speed_bps: number;
  longest_eta_seconds: number | null;
  non_resumable_active_count: number;
  non_resumable_at_risk_bytes: number;
};

export type DualOrderPlan = {
  live_order: string[];
  display_order: string[];
  drifted: boolean;
};

export type TransferTelemetry = {
  speed_bytes_per_second: number;
  average_speed_bytes_per_second: number;
  eta_seconds?: number | null;
  backend?: string | null;
  attempt_count: number;
  started_at?: number | null;
  telemetry_updated_at?: number | null;
  integrity_state: string;
};

export type QueueOption = { id: string; name?: string; paused?: boolean; enabled?: boolean };

export type NotificationSink = {
  id: string;
  kind: "webhook" | "desktop" | string;
  endpoint?: string;
  credential_ref?: string | null;
  enabled: boolean;
  event_types: string[];
};

export type BackendCapabilities = Record<string, Record<string, unknown>>;
export type CnlStatus = {
  enabled: boolean;
  running: boolean;
  state: "listening" | "port_in_use" | "error" | "stopped";
  host: string;
  port: number;
  ipv6: boolean;
  error?: string | null;
  received_batches: number;
  received_links: number;
};

export type BackendHealth = {
  ok: boolean;
  engine_paused?: boolean;
  active_tasks?: number;
  plugins?: unknown[];
  provider_health?: unknown[];
  cnl?: CnlStatus;
};

export type UiSettings = {
  general: Record<string, unknown>;
  media?: Record<string, unknown>;
  network: Record<string, unknown>;
  appearance: Record<string, unknown>;
  notifications: Record<string, unknown>;
  captcha: Record<string, unknown>;
  routes: Record<string, unknown>;
  accounts: Record<string, unknown>;
};

export type SettingsUpdateResult = {
  settings: UiSettings;
  changed: string[];
  revision: number;
};

export type UpdateCheck = { configured: boolean; available?: boolean; version?: string; current?: string; notes?: string | null };

/** Asks the release feed for a newer version (only builds released with an update key can). */
export async function checkForUpdate(): Promise<UpdateCheck> {
  return invoke<UpdateCheck>("update_check");
}

/** Downloads, verifies and installs the update; on Windows the installer takes over. */
export async function installUpdate(): Promise<void> {
  await invoke("update_install");
}

export async function windowAction(action: "minimize" | "toggle_maximize" | "close" | "destroy" | "start_dragging" | "show"): Promise<void> {
  try {
    await invoke("window_action", { action });
  } catch (error) {
    console.warn("[Window] Action failed", action, error);
    if ("__TAURI_INTERNALS__" in window) throw error;
  }
}

/** Ask Windows to paint Mica/Acrylic behind the window. Returns what applied ("none" if nothing did). */
export async function setWindowMaterial(material: "mica" | "acrylic" | "none"): Promise<string> {
  try {
    return await invoke<string>("set_window_material", { material });
  } catch {
    return "none";
  }
}

/** Sync Windows DWM immersive dark mode and native menu theme with the active app palette. */
export async function setWindowThemeDark(dark: boolean): Promise<void> {
  try {
    await invoke("set_window_theme_dark", { dark });
  } catch {
    // Non-Windows or non-Tauri preview environments ignore DWM theme sync.
  }
}

export type UiSnapshot = {
  revision: number;
  section_revisions?: Record<string, string | number>;
  unchanged_sections?: string[];
  tasks?: Task[];
  linkgrabber?: LinkGrabberEntry[];
  queues?: QueueOption[];
  accounts?: ProviderAccount[];
  routes?: RouteProfile[];
  providers?: ProviderMetadata[];
  captcha_pending?: CaptchaChallenge[];
  bandwidth?: BandwidthProfile[];
  notifications?: NotificationSink[];
  capabilities?: BackendCapabilities;
  health?: BackendHealth;
  settings?: UiSettings;
};

export type CaptureCandidate = {
  candidate_id?: string;
  url: string;
  method?: "GET" | "HEAD" | string;
  headers?: Record<string, string>;
  referrer?: string | null;
  mime?: string | null;
  filename?: string | null;
  size?: number | null;
  confidence?: number;
  source?: string;
  request_id?: string | null;
  canonical_source?: string | null;
  source_fingerprint?: string | null;
  page_url?: string | null;
  page_origin?: string | null;
  session_ref?: string | null;
  /** Engine file category, added when batches are listed. */
  file_kind?: FileCategory;
  /** Set when the request is clearly not a download (bot challenge, analytics, ads). */
  noise?: string | null;
};

export type CaptureBatch = {
  batch_id: string;
  request_id: string;
  protocol_version: string;
  extension_origin: string;
  page_origin: string;
  page_url?: string | null;
  session_ref?: string | null;
  candidates: CaptureCandidate[];
  state: "pending" | "duplicate" | "imported" | string;
  acknowledged: boolean;
  imported_task_ids: string[];
  created_at: number;
  updated_at: number;
};

/** On the answer of adding a link that is already in Downloads: the task is the one that has it. */
export type KnownDuplicate = { status: "waiting" | "retried" | "finished"; existing_task_id: string; path: string | null };

export type CaptureImportResult = {
  status: "imported" | "duplicate" | string;
  task?: Task;
  existing_task_id?: string | null;
  batch_id: string;
  candidate_id?: string | null;
  add_anyway_available?: boolean;
  add_anyway?: boolean;
};

export type CollectionNode = {
  node_id: string;
  parent_id?: string | null;
  depth: number;
  source_url: string;
  display_name: string;
  folder_path?: string;
  package_path?: string;
  status?: string;
  outcome?: string | null;
  size?: number | null;
  metadata?: Record<string, unknown>;
};

export type CollectionItem = CollectionNode & {
  stable_id: string;
  selected: boolean;
  error?: string | null;
};

export type CollectionPlan = {
  id: string;
  source_url: string;
  provider_id?: string | null;
  state: string;
  outcome?: string | null;
  graph_revision: number;
  has_more?: boolean;
  nodes: CollectionNode[];
  items: CollectionItem[];
  events: Array<Record<string, unknown>>;
};

export type CollectionEnqueueResult = {
  collection_id: string;
  queued: Task[];
  outcome?: string;
};

export type MediaPlan = {
  kind: "hls" | "dash" | string;
  manifest_url: string;
  url?: string;
  segments: Array<Record<string, unknown>>;
  variants: Array<Record<string, unknown>>;
  selected_variant?: Record<string, unknown> | null;
  encrypted: boolean;
  output_format?: string | null;
  total_duration?: number | null;
};

export type ProviderMetadata = {
  id: string;
  display_name: string;
  icon?: string | null;
  hosts: string[];
  enabled: boolean;
  capabilities?: string[];
  roles?: string[];
  category?: string | null;
};

export type TaskActionResult = {
  task?: Task;
  affected_ids: string[];
  skipped: Array<{ id: string; reason: string }>;
  revision?: number;
};

export type TaskConflict = {
  code: "revision_conflict" | string;
  message: string;
  current?: Task;
};

export type BulkTransferActionResult = {
  action: "pause" | "resume" | "stop";
  affected_ids: string[];
  skipped: Array<{ id: string; reason: string }>;
  affected_count: number;
  skipped_count: number;
};

export type TransferTreeItem = ProviderTreeItem;

export type RouteProfile = {
  id: string;
  kind: "direct" | "http_proxy" | "socks5" | "system_vpn" | "docker_socks5" | "wireguard" | string;
  endpoint?: string;
  region?: string;
  enabled?: boolean;
  credential_ref?: string | null;
  healthcheck_url?: string | null;
  /** WireGuard only: "core" runs the tunnel inside the app, "system" leaves it to the WireGuard app. */
  tunnel?: "core" | "system" | null;
  /** Account-based locations: the server's public key (the account's device key is in the secret store). */
  peer_public_key?: string | null;
};

export type LinkGrabberEntry = {
  id: string;
  url: string;
  normalized_url: string;
  source: string;
  source_context?: string | null;
  state: "pending" | "selected" | "ignored" | "resolved" | "failed" | "queued" | string;
  provider_id?: string | null;
  title?: string | null;
  error?: string | null;
  selected: boolean;
  created_at: number;
  updated_at: number;
  /** Engine file category for the link's target. */
  file_kind?: FileCategory;
};

export type ProviderAccount = {
  id: string;
  provider_id: string;
  label: string;
  credential_ref: string;
  account_type?: string;
  enabled: boolean;
  state: string;
  expires_at?: number | null;
  quota_bytes?: number | null;
  used_bytes: number;
  last_error?: string | null;
  health?: Record<string, unknown>;
};

export type BandwidthProfile = {
  id: string;
  name: string;
  scope: "global" | "queue" | "provider" | "account" | "task" | string;
  scope_key?: string | null;
  rate_bytes_per_second: number;
  windows: Array<{ start_minute: number; end_minute: number }>;
  enabled: boolean;
};

export type AdaptiveTransferStatus = {
  global_in_flight: number;
  controllers: Array<{
    key: string;
    concurrency: number;
    ceiling: number;
    in_flight: number;
    failures: number;
    cooldown_remaining: number;
    ewma_latency: number;
  }>;
};

let reqCounter = 0;

export async function devLog(
  level: string,
  tag: string,
  message: string,
  details?: Record<string, unknown>,
  error?: unknown
): Promise<void> {
  return emitLog(level, tag, message, details, error);
}

// --- Failure tracking for diagnostics ---
type EngineFailureRecord = {
  reqId: number;
  method: string;
  error: string;
  category: string;
  elapsed: number;
  timestamp: string;
};
const _engineFailureLog: EngineFailureRecord[] = [];
const MAX_FAILURE_LOG = 50;

function classifyEngineError(errStr: string): string {
  const lower = errStr.toLowerCase();
  if (lower.includes("pipe") || lower.includes("os error 232") || lower.includes("broken")) return "PIPE_BROKEN";
  if (lower.includes("exited unexpectedly") || lower.includes("process vanished")) return "ENGINE_CRASH";
  if (lower.includes("lock poisoned")) return "LOCK_POISONED";
  if (lower.includes("invalid json") || lower.includes("parse")) return "MALFORMED_RESPONSE";
  if (lower.includes("quota")) return "QUOTA_EXCEEDED";
  if (lower.includes("timeout") || lower.includes("timed out")) return "TIMEOUT";
  if (lower.includes("spawn") || lower.includes("could not start")) return "SPAWN_FAILURE";
  if (lower.includes("unavailable")) return "ENGINE_UNAVAILABLE";
  return "UNKNOWN";
}

/** Retrieve recent engine failures for external diagnostics. */
export function getEngineFailureLog(): readonly EngineFailureRecord[] {
  return _engineFailureLog;
}

const DEDUPABLE_READ_METHODS = new Set([
  "hosts_refusing",
  "archive_preview",
  "media_capabilities",
  "media_preview",
  "route_health",
  "capture_review_list",
  "cnl_get_status",
  "browser_sessions_list",
  "routes_list",
  "vpn_get_default",
  "camoufox_install_progress",
  "list_events",
  "ui_settings_get",
  "task_activity_counts",
  "captcha_history",
  "favicons_get",
]);
// Coalesce burst/StrictMode duplicate reads briefly; volatile polls stay in-flight only.
const COALESCABLE_READ_METHODS = new Set([
  "media_capabilities",
  "media_preview",
  "route_health",
  "cnl_get_status",
  "browser_sessions_list",
  "routes_list",
  "vpn_get_default",
  "camoufox_install_progress",
  "ui_settings_get",
  "task_activity_counts",
  "captcha_history",
  "favicons_get",
]);
const NON_MUTATING_PASSTHROUGH_METHODS = new Set([
  "log_event",
  "ack_event",
  "ui_snapshot",
  "logs_query",
  "livewire_save_bundle",
  "urls_extract",
]);
const READ_COALESCE_TTL_MS = 250;
const MAX_RECENT_READ_ENTRIES = 64;
const _inFlightReadRpc = new Map<string, Promise<unknown>>();
const _recentReadRpc = new Map<string, { expiresAt: number; promise: Promise<unknown> }>();

function stableSerialize(value: unknown, keyName?: string): unknown {
  if (Array.isArray(value)) {
    const items = value.map((item) => stableSerialize(item));
    if ((keyName === "hosts" || keyName === "ids") && items.every((item) => typeof item === "string")) {
      return [...new Set(items as string[])].sort();
    }
    return items;
  }
  if (value && typeof value === "object") {
    const sorted: Record<string, unknown> = {};
    for (const k of Object.keys(value as Record<string, unknown>).sort()) {
      sorted[k] = stableSerialize((value as Record<string, unknown>)[k], k);
    }
    return sorted;
  }
  return value;
}

function stableRpcKey(method: string, params: Record<string, unknown>): string | null {
  try {
    return `${method}|${JSON.stringify(stableSerialize(params))}`;
  } catch {
    return null;
  }
}

export async function engine<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  if (DEDUPABLE_READ_METHODS.has(method)) {
    const dedupeKey = stableRpcKey(method, params);
    if (dedupeKey) {
      const existing = _inFlightReadRpc.get(dedupeKey);
      if (existing) {
        return existing as Promise<T>;
      }
      if (COALESCABLE_READ_METHODS.has(method)) {
        const cached = _recentReadRpc.get(dedupeKey);
        if (cached && cached.expiresAt > Date.now()) {
          return cached.promise as Promise<T>;
        }
        if (cached) _recentReadRpc.delete(dedupeKey);
      }
      const promise = _engineDispatch<T>(method, params)
        .then((res) => {
          if (COALESCABLE_READ_METHODS.has(method)) {
            if (_recentReadRpc.size >= MAX_RECENT_READ_ENTRIES) {
              const now = Date.now();
              for (const [k, entry] of _recentReadRpc) {
                if (entry.expiresAt <= now) _recentReadRpc.delete(k);
              }
              if (_recentReadRpc.size >= MAX_RECENT_READ_ENTRIES) {
                const oldest = _recentReadRpc.keys().next().value;
                if (oldest !== undefined) _recentReadRpc.delete(oldest);
              }
            }
            _recentReadRpc.set(dedupeKey, {
              expiresAt: Date.now() + READ_COALESCE_TTL_MS,
              promise,
            });
          }
          return res;
        })
        .finally(() => {
          _inFlightReadRpc.delete(dedupeKey);
        });
      _inFlightReadRpc.set(dedupeKey, promise);
      return promise;
    }
  } else if (!NON_MUTATING_PASSTHROUGH_METHODS.has(method)) {
    _recentReadRpc.clear();
    return _engineDispatch<T>(method, params).finally(() => {
      _recentReadRpc.clear();
    });
  }
  return _engineDispatch<T>(method, params);
}

function estimateJsonBytes(value: unknown): number {
  try {
    const s = JSON.stringify(value);
    return s ? s.length : 0;
  } catch {
    return 0;
  }
}

async function _engineDispatch<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  const reqId = ++reqCounter;
  const corrReqId = `ui-${reqId}`;
  const sensitive = method.startsWith("secret_") || method === "retry_archive_job" || method === "list_archive_jobs";
  const loggedParams = sensitive ? {} : params;
  const interactionId = import.meta.env.DEV ? getActiveInteractionId() : undefined;
  const measureSize =
    import.meta.env.DEV &&
    !sensitive &&
    method !== "log_event" &&
    method !== "livewire_save_bundle" &&
    method !== "logs_query";
  const reqBytes = measureSize ? estimateJsonBytes(loggedParams) : 0;
  const start = performance.now();
  if (import.meta.env.DEV) {
    console.log(`%c[Engine Request #${reqId}] ${method}`, "color: #4da6f5; font-weight: bold;", loggedParams);
  }
  try {
    const result = await invoke<T>("engine_request", {
      method,
      params,
      reqId: corrReqId,
      ...(interactionId ? { interactionId } : {}),
    });
    const elapsedMs = performance.now() - start;
    if (import.meta.env.DEV) {
      const resBytes = measureSize ? estimateJsonBytes(result) : 0;
      noteLiveWireIpc(method, loggedParams, elapsedMs, true, interactionId, reqBytes, resBytes);
      console.log(`%c✓ [Engine #${reqId}] ${method} (${elapsedMs.toFixed(1)}ms)`, "color: #34d399;", sensitive ? "[redacted]" : result);
    }
    return result;
  } catch (err: unknown) {
    const elapsedMs = performance.now() - start;
    const elapsed = elapsedMs.toFixed(1);
    if (import.meta.env.DEV) {
      noteLiveWireIpc(method, loggedParams, elapsedMs, false, interactionId, reqBytes, 0);
    }
    const errorStr = sensitive ? "Sensitive request failed" : typeof err === "string"
      ? err
      : (err && typeof err === "object" && "message" in err
          ? String((err as Record<string, unknown>).message)
          : (err instanceof Error ? err.message : JSON.stringify(err)));

    const category = classifyEngineError(errorStr);
    const timestamp = new Date().toISOString();
    const record: EngineFailureRecord = {
      reqId,
      method,
      error: errorStr,
      category,
      elapsed: Number(elapsed),
      timestamp,
    };
    _engineFailureLog.push(record);
    if (_engineFailureLog.length > MAX_FAILURE_LOG) _engineFailureLog.shift();

    // Count recent failures of the same category (last 60s)
    const cutoff = Date.now() - 60_000;
    const recentSame = _engineFailureLog.filter(
      (r) => r.category === category && new Date(r.timestamp).getTime() > cutoff
    );

    console.error(
      `%c❌ [Engine Failure #${reqId}] ${method} (${elapsed}ms)\n` +
      `  Category:  ${category}\n` +
      `  Error:     ${errorStr}\n` +
      `  Timestamp: ${timestamp}\n` +
      `  Recent ${category} failures (60s): ${recentSame.length}`,
      "color: #f87171; font-weight: bold;",
    );
    console.error("  Params:", loggedParams);

    // Log stack trace for non-string errors
    if (!sensitive && err instanceof Error && err.stack) {
      console.error("  Stack:", err.stack);
    }

    // Warn if we're seeing repeated failures
    if (recentSame.length >= 3) {
      console.warn(
        `%c⚠️ [Engine] ${recentSame.length} ${category} failures in the last 60s — possible systemic issue`,
        "color: #fbbf24; font-weight: bold;",
      );
      console.warn("  Recent failure log:", recentSame);
    }

    const taskId = typeof params.task_id === "string"
      ? params.task_id
      : (typeof params.id === "string" ? params.id : undefined);
    void devLog("ERROR", `Engine::${method}`, errorStr, {
      req_id: corrReqId,
      ...(taskId ? { task_id: taskId } : {}),
      method,
      params: loggedParams,
      elapsed_ms: Number(elapsed),
      category,
      recent_same_category: recentSame.length,
    });

    throw err;
  }
}

/** Hides captures from Explore; the engine keeps them as "dismissed". */
export async function dismissCaptureBatches(batchIds: string[]): Promise<{ dismissed: string[] }> {
  return engine<{ dismissed: string[] }>("capture_dismiss", { batch_ids: batchIds });
}

export async function listCaptureBatches(limit = 100): Promise<CaptureBatch[]> {
  const result = await engine<{ batches: CaptureBatch[] }>("capture_review_list", { limit });
  return result.batches ?? [];
}

export async function importCaptureCandidate(params: {
  batchId: string;
  candidateId?: string;
  candidateIndex?: number;
  destination?: string;
  category?: FileCategory;
  queueId?: string;
  duplicateStrategy?: "skip" | "rename" | string;
  addAnyway?: boolean;
}): Promise<CaptureImportResult> {
  return withActionKey(params, (key) => engine<CaptureImportResult>("capture_import", {
    idempotency_key: key,
    batch_id: params.batchId,
    ...(params.candidateId ? { candidate_id: params.candidateId } : {}),
    ...(params.candidateIndex !== undefined ? { candidate_index: params.candidateIndex } : {}),
    ...(params.destination ? { destination: params.destination } : {}),
    ...(params.category ? { category: params.category } : {}),
    ...(params.queueId ? { queue_id: params.queueId } : {}),
    ...(params.duplicateStrategy ? { duplicate_strategy: params.duplicateStrategy } : {}),
    ...(params.addAnyway ? { add_anyway: true } : {}),
  }));
}

export async function browserImportCandidate(params: {
  url: string;
  destination?: string;
  displayName?: string | null;
  headers?: Record<string, string>;
  referrer?: string | null;
  pageContext?: Record<string, unknown>;
  category?: FileCategory;
  queueId?: string;
}): Promise<Task> {
  return engine<Task>("browser_import", {
    url: params.url,
    destination: params.destination,
    display_name: params.displayName,
    headers: params.headers ?? {},
    referrer: params.referrer,
    page_context: params.pageContext ?? {},
    category: params.category,
    queue_id: params.queueId ?? "default",
  });
}

export async function planMedia(url: string): Promise<MediaPlan> {
  return engine<MediaPlan>("media_plan", { url });
}

export async function assembleMedia(params: { plan: MediaPlan; output: string; taskId?: string }): Promise<Record<string, unknown>> {
  return engine<Record<string, unknown>>("media_assemble", {
    plan: params.plan,
    output: params.output,
    ...(params.taskId ? { task_id: params.taskId } : {}),
  });
}

export async function listTasks(): Promise<Task[]> {
  return engine<Task[]>("list_tasks");
}

/** Rename a download's display label; renames the file on disk too if the task is completed. */
export async function renameTask(id: string, displayName: string, revision?: number): Promise<Task> {
  return engine<Task>("set_task_options", {
    id,
    display_name: displayName,
    ...(revision !== undefined ? { expected_revision: revision } : {}),
  });
}

export async function listCollectionPlans(): Promise<CollectionPlan[]> {
  return engine<CollectionPlan[]>("list_collection_plans");
}

export async function getCollection(id: string): Promise<CollectionPlan> {
  return engine<CollectionPlan>("collection_graph_get", { id });
}

export async function selectCollectionItems(id: string, itemIds: string[], selected = true): Promise<CollectionPlan> {
  return engine<CollectionPlan>("collection_select", { id, item_ids: itemIds, selected });
}

export async function enqueueCollection(id: string, itemIds: string[], destination: string): Promise<CollectionEnqueueResult> {
  return engine<CollectionEnqueueResult>("collection_enqueue", { id, item_ids: itemIds, destination });
}

export async function cancelCollection(id: string): Promise<CollectionPlan> {
  return engine<CollectionPlan>("collection_cancel", { id });
}

export async function continueCollection(id: string): Promise<CollectionPlan> {
  return engine<CollectionPlan>("collection_next_page", { id });
}

export type DestinationCollisionResult = {
  exists: boolean;
  primary_exists: boolean;
  path: string;
  size?: number | null;
  existing_items: string[];
  suggested_name?: string | null;
};

export async function checkDestinationCollision(
  destination: string,
  filename: string,
  items?: string[]
): Promise<DestinationCollisionResult> {
  return engine<DestinationCollisionResult>("check_destination_collision", {
    destination,
    filename,
    items: items ?? [],
  });
}

export async function addTask(
  url: string,
  destination: string,
  selectedItemIds?: string[],
  duplicateStrategy?: "skip" | "overwrite" | "rename" | "prompt",
  displayName?: string,
  autoExtract?: boolean,
  archiveOptions?: {
    packageSubfolder?: boolean;
    deleteArchivesAfterExtract?: boolean;
    subfolderApplied?: boolean;
    captureBatchId?: string;
    mediaOptions?: MediaOptions;
    packageKey?: string;
    packageName?: string;
    packagePartNumber?: number;
    packagePartCount?: number;
    packageKind?: "archive" | "collection";
    collectionSubtype?: "album" | "playlist" | "series" | "gallery" | "folder" | "feed" | "collection";
    mirrorHost?: string;
    referrer?: string;
    pageUrl?: string;
    passwordHints?: string[];
    alternateUrls?: (string | { url: string; host?: string; found_on?: string; provider_id?: string })[];
    size?: number;
    acceptRanges?: boolean;
    /** The name is only a link's or button's text: one the plugin or server reports replaces it. */
    nameIsLinkText?: boolean;
    /** Used in place of a missing name, or one the host only generated. */
    releaseName?: string;
    /** A second copy, under its own name. */
    addAnyway?: boolean;
    /** Optional HTTP request headers (e.g. extracted by pure-Rust Paste-as-cURL). */
    requestHeaders?: Record<string, string>;
    /** Optional proxy URL (e.g. extracted by pure-Rust Paste-as-cURL). */
    proxyUrl?: string;
  }
): Promise<Task> {
  const params: Record<string, unknown> = {
    url,
    destination,
    ...(selectedItemIds ? { selected_item_ids: selectedItemIds } : {}),
    ...(duplicateStrategy ? { duplicate_strategy: duplicateStrategy } : {}),
    ...(displayName ? { display_name: displayName } : {}),
    ...(displayName && archiveOptions?.nameIsLinkText ? { name_source: "link" } : {}),
    ...(archiveOptions?.releaseName ? { release_name: archiveOptions.releaseName } : {}),
    ...(autoExtract !== undefined ? { auto_extract: autoExtract } : {}),
    ...(archiveOptions?.packageSubfolder !== undefined ? { package_subfolder: archiveOptions.packageSubfolder } : {}),
    ...(archiveOptions?.deleteArchivesAfterExtract !== undefined
      ? { delete_archives_after_extract: archiveOptions.deleteArchivesAfterExtract }
      : {}),
    ...(archiveOptions?.subfolderApplied !== undefined ? { subfolder_applied: archiveOptions.subfolderApplied } : {}),
    ...(archiveOptions?.captureBatchId ? { capture_batch_id: archiveOptions.captureBatchId } : {}),
    ...(archiveOptions?.mediaOptions ? { media_options: archiveOptions.mediaOptions } : {}),
    ...(archiveOptions?.packageKey ? { package_key: archiveOptions.packageKey } : {}),
    ...(archiveOptions?.packageName ? { package_name: archiveOptions.packageName } : {}),
    ...(archiveOptions?.packagePartNumber !== undefined ? { package_part_number: archiveOptions.packagePartNumber } : {}),
    ...(archiveOptions?.packagePartCount !== undefined ? { package_part_count: archiveOptions.packagePartCount } : {}),
    ...(archiveOptions?.packageKind ? { package_kind: archiveOptions.packageKind } : {}),
    ...(archiveOptions?.collectionSubtype ? { collection_subtype: archiveOptions.collectionSubtype } : {}),
    ...(archiveOptions?.mirrorHost ? { mirror_host: archiveOptions.mirrorHost } : {}),
    ...(archiveOptions?.referrer ? { referrer: archiveOptions.referrer } : {}),
    ...(archiveOptions?.pageUrl ? { browser_context: { page_url: archiveOptions.pageUrl } } : {}),
    ...(archiveOptions?.passwordHints?.length ? { password_hints: archiveOptions.passwordHints } : {}),
    ...(archiveOptions?.alternateUrls?.length
      ? {
          alternate_urls: archiveOptions.alternateUrls.map((alt) =>
            typeof alt === "string" ? { url: alt } : { ...alt }
          ),
        }
      : {}),
    ...(archiveOptions?.size && archiveOptions.size > 0 ? { size: Math.round(archiveOptions.size) } : {}),
    ...(archiveOptions?.acceptRanges !== undefined ? { known_accept_ranges: archiveOptions.acceptRanges } : {}),
    ...(archiveOptions?.addAnyway ? { add_anyway: true } : {}),
    ...(archiveOptions?.requestHeaders && Object.keys(archiveOptions.requestHeaders).length > 0
      ? { headers: archiveOptions.requestHeaders }
      : {}),
    ...(archiveOptions?.proxyUrl ? { proxy: archiveOptions.proxyUrl } : {}),
  };
  return withActionKey(params, (key) =>
    engine<Task>("add_task", Object.keys(params).every((name) => NATIVE_ADD_OPTIONS.has(name)) ? params : { ...params, idempotency_key: key }));
}

/** Pure-Rust DevTools Paste-as-cURL parser (handled natively by RustControlPlane without waking Python). */
export async function parseCurl(command: string): Promise<ParsedCurl> {
  return engine<ParsedCurl>("curl_parse", { command });
}

/** Pure-Rust Multi-Selection Aggregate Inspector summary (handled natively by RustControlPlane). */
export async function fetchSelectionAggregate(taskIds: string[]): Promise<SelectionAggregate> {
  return engine<SelectionAggregate>("tasks_aggregate_summary", { task_ids: taskIds });
}

/** Pure-Rust Dual-Order Live Sorting plan (handled natively by RustControlPlane). */
export async function fetchDualOrderPlan(
  sortKey: "name" | "size" | "speed" | "progress",
  sortDir: "asc" | "desc",
  pinnedOrder?: string[]
): Promise<DualOrderPlan> {
  return engine<DualOrderPlan>("tasks_sort_plan", {
    sort_key: sortKey,
    sort_dir: sortDir,
    ...(pinnedOrder ? { pinned_order: pinnedOrder } : {}),
  });
}

/** What Rust's direct_intake.rs adds by itself. Any other field, a key too, wakes Python; a repeated plain link is recognised without one. */
const NATIVE_ADD_OPTIONS = new Set([
  "url", "destination", "display_name", "duplicate_strategy", "auto_extract", "package_subfolder",
  "subfolder_applied", "delete_archives_after_extract", "route_profile_id",
]);

/** Downloads that are a further copy of another one in the list; the engine keeps the one furthest along. */
export async function duplicateTasks(): Promise<string[]> {
  return (await engine<{ ids: string[] }>("duplicate_tasks")).ids;
}

/** Finished files stay on disk. */
export async function removeDuplicateTasks(ids: string[]): Promise<{ removed: string[] }> {
  return engine<{ removed: string[] }>("remove_duplicate_tasks", { ids });
}

/** `id` leaves the list; its link becomes another host of the stopped download `into`. */
export async function useAsOtherHost(id: string, into: string): Promise<Task> {
  return engine<Task>("use_as_other_host", { id, into });
}

export async function getMediaCapabilities(ffmpegPath?: string): Promise<MediaCapabilities> {
  return engine<MediaCapabilities>("media_capabilities", ffmpegPath ? { ffmpeg_path: ffmpegPath } : {});
}

export async function updateYtdlp(): Promise<YtdlpUpdateResult> {
  return engine<YtdlpUpdateResult>("media_update_ytdlp", {});
}

export async function getMediaPreview(url: string): Promise<MediaPreview> {
  return engine<MediaPreview>("media_preview", { url });
}

export async function inspectMedia(url: string, mediaOptions?: MediaOptions): Promise<MediaInspection> {
  const { job_id } = await engine<{ job_id: string }>("media_inspect_start", {
    url,
    ...(mediaOptions ? { media_options: mediaOptions } : {}),
  });
  const deadline = Date.now() + 15_000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 150));
    const poll = await engine<{ status: "running" | "done" | "error"; result?: MediaInspection | null; error?: string | null }>(
      "media_inspect_poll",
      { job_id }
    );
    if (poll.status === "done" && poll.result) return poll.result;
    if (poll.status === "error") throw new Error(poll.error || "Could not inspect media formats for this URL");
  }
  throw new Error("Media inspection timed out");
}

export async function enqueueArchiveExtract(
  path: string,
  taskId: string,
  outputDirectory?: string,
): Promise<ArchiveJob> {
  return engine<ArchiveJob>("archive_extract_job", {
    path,
    task_id: taskId,
    ...(outputDirectory ? { output_directory: outputDirectory } : {}),
  });
}

export async function startTask(task: Pick<Task, "id" | "revision">): Promise<Task> {
  return engine<Task>("download_task", { id: task.id });
}

export type TaskAction = "pause" | "resume" | "stop" | "restart";

export async function pauseTask(task: Pick<Task, "id" | "revision">): Promise<Task> {
  return engine<Task>("pause_task", { id: task.id, expected_revision: task.revision });
}

export async function resumeTask(task: Pick<Task, "id" | "revision">): Promise<Task> {
  return engine<Task>("resume_task", { id: task.id, expected_revision: task.revision });
}

export async function stopTask(task: Pick<Task, "id" | "revision">): Promise<Task> {
  return engine<Task>("cancel_task", { id: task.id, expected_revision: task.revision });
}

export async function restartTask(task: Pick<Task, "id"> & Partial<Pick<Task, "revision">>): Promise<Task> {
  return engine<Task>("retry_task", { id: task.id, expected_revision: task.revision });
}

/** Continue a download its host stopped from another host that has the file: one of its `user_challenge.other_hosts`. */
export async function switchTaskHost(id: string, host: string): Promise<Task> {
  return engine<Task>("switch_task_host", { id, host });
}

/** What a host wants right now; `until` is Unix seconds, or null when no end is known. */
export type RefusingHost = { why: "captcha" | "browser" | "sign_in" | "cooldown"; until: number | null };

export async function hostsRefusing(hosts: string[]): Promise<Record<string, RefusingHost>> {
  return engine("hosts_refusing", { hosts });
}

export async function deleteTask(id: string, deleteFiles: boolean = false): Promise<{ deleted?: string; affected_ids: string[]; skipped: Array<{ id: string; reason: string }>; revision?: number }> {
  return engine<{ deleted?: string; affected_ids: string[]; skipped: Array<{ id: string; reason: string }>; revision?: number }>("delete_task", { id, delete_files: deleteFiles });
}

export async function deleteTasks(ids: string[], deleteFiles: boolean = false): Promise<{ deleted?: string; affected_ids: string[]; skipped: Array<{ id: string; reason: string }>; revision?: number }> {
  return engine<{ deleted?: string; affected_ids: string[]; skipped: Array<{ id: string; reason: string }>; revision?: number }>("delete_task", { ids, delete_files: deleteFiles });
}

export async function setTaskOptions(task: Pick<Task, "id" | "revision">, options: Record<string, unknown>): Promise<Task> {
  return engine<Task>("set_task_options", { id: task.id, expected_revision: task.revision, ...options });
}

export async function retryFailedTasks(): Promise<Task[]> {
  return engine<Task[]>("retry_failed");
}

export async function pickDirectory(title?: string): Promise<string | null> {
  return invoke<string | null>("pick_directory", title ? { title } : {});
}

export async function setTrayLabels(labels: Record<string, string>): Promise<void> {
  if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
  try {
    await invoke("tray_set_labels", { labels });
  } catch (error) {
    console.warn("[Tray] Failed to update tray labels", error);
  }
}

export async function getDownloadDirectory(): Promise<string | null> {
  const result = await engine<{ path?: string }>("get_download_directory");
  return result.path || null;
}

/** Checks a folder without creating it or changing the saved one. */
export async function validateDownloadDirectory(directory: string): Promise<{ valid: boolean; error?: string }> {
  return engine<{ valid: boolean; error?: string }>("validate_download_directory", { directory });
}

export async function putSecret(name: string | undefined, value: string, kind = "opaque"): Promise<{ credential_ref: string }> {
  return engine<{ credential_ref: string }>("secret_put", { name, value, kind });
}

export { formatBytes, formatSpeed, formatPercent, formatDuration } from "./lib/format";

export type CaptchaType = "image_text" | "positional_click" | "recaptcha_v2" | "recaptcha_v3" | "hcaptcha" | "turnstile" | "browser_session";

export type CaptchaChallenge = {
  id: string;
  task_id?: string | null;
  provider_id: string;
  captcha_type: CaptchaType | string;
  params: Record<string, any>;
  timeout_seconds: number;
  created_at: number;
  expires_at: number;
  time_remaining: number;
  status: string;
  solution?: Record<string, any> | null;
  solver_used?: string | null;
  error?: string | null;
  loopback_url?: string | null;
  is_active_in_ui?: boolean;
  /** The engine-owned lifecycle; commands name its generation. */
  lifecycle?: ChallengeLifecycle;
};

export type ChallengeLifecycle = {
  state: "detected" | "parked" | "routing" | "solving" | "manual_required" | "verifying" | "resolved" | "rejected" | "expired" | "skipped" | "cancelled";
  generation: number;
  reason: string;
  expires_at: number;
  next_action: "wait" | "answer" | "none";
};

const REFUSED: Record<string, string> = {
  stale: "That captcha was replaced by a newer attempt; answer the current one",
  duplicate: "An answer is already being checked with the site",
  closed: "That captcha is already finished",
  unknown_challenge: "That captcha no longer exists",
};

/** A command the engine refused for this attempt, as a readable error. */
function refusedCommand<T extends { outcome?: string }>(result: T): T {
  if (result && result.outcome && REFUSED[result.outcome]) throw new Error(REFUSED[result.outcome]);
  return result;
}

export type CaptchaSolverConfig = {
  id: string;
  name: string;
  priority: number;
  enabled: boolean;
  has_key?: boolean;
  masked_key?: string;
  api_key?: string;
  speech_service?: string;
};

export type CaptchaConfig = {
  solvers: CaptchaSolverConfig[];
  sound_enabled: boolean;
  auto_skip_timeout: boolean;
};

// Unified solveCaptcha with overloads
export async function solveCaptcha(challengeId: string, solverId?: string): Promise<any>;
export async function solveCaptcha(challengeId: string, solution: Record<string, any>, generation?: number): Promise<{ success: boolean; challenge_id: string }>;
export async function solveCaptcha(challengeId: string, arg2?: any, generation?: number): Promise<any> {
  if (typeof arg2 === "string") {
    // UI call with explicit solverId
    return engine("captcha_solve", { challenge_id: challengeId, solver_id: arg2 });
  }
  if (arg2 && typeof arg2 === "object") {
    // Called with a solution object (legacy App.tsx path)
    return refusedCommand(await engine<{ outcome?: string }>("captcha_solve", { challenge_id: challengeId, solution: arg2, generation }));
  }
  // Default: trigger automated solver (clearcote)
  return engine("captcha_solve", { challenge_id: challengeId, solver_id: "clearcote" });
}

export async function solveMultipartCaptcha(groupId: string, host: string, pageUrl: string): Promise<Record<string, unknown>> {
  try {
    return await invoke<Record<string, unknown>>("solve_multipart_captcha", { groupId, host, pageUrl });
  } catch {
    return await engine<Record<string, unknown>>("solve_multipart_captcha", { group_id: groupId, host, page_url: pageUrl });
  }
}

/** Opens the challenge's own page in the browser with a single-use handoff ticket;
 *  the extension brings the answer back. Refusals come back as readable errors. */
/** Finished downloads as the engine recorded them; kept after they leave the Downloads list. */
export async function getHistory(limit = 2000): Promise<Task[]> {
  return engine<Task[]>("history_list", { limit });
}

/** Clears History (all, or the given downloads); the downloads themselves are untouched. */
export async function clearHistory(taskIds?: string[]): Promise<{ removed: number }> {
  return engine<{ removed: number }>("history_clear", taskIds ? { task_ids: taskIds } : {});
}

export async function openCaptchaInBrowser(challengeId: string, generation?: number): Promise<void> {
  const result = await engine<{ outcome: string; url?: string; detail?: string }>("captcha_handoff_open", { challenge_id: challengeId, generation });
  if (result.outcome !== "opened" || !result.url) {
    throw new Error(result.outcome === "unavailable" ? `Can't open this one in the browser: ${result.detail}` : REFUSED[result.detail ?? ""] ?? `Refused: ${result.detail}`);
  }
  await openPath(result.url);
}

export async function skipCaptcha(challengeId: string, scope: "single" | "host" = "single", generation?: number): Promise<{ success: boolean; challenge_id: string; scope: string }> {
  return refusedCommand(await engine<{ success: boolean; challenge_id: string; scope: string; outcome?: string }>("captcha_skip", { challenge_id: challengeId, scope, generation }));
}

export async function getActiveCaptcha(): Promise<CaptchaChallenge | null> {
  return engine<CaptchaChallenge | null>("captcha_get_active_ui");
}

export async function getCaptchaConfig(): Promise<CaptchaConfig> {
  return engine<CaptchaConfig>("captcha_get_config");
}

export async function saveCaptchaConfig(config: Partial<Omit<CaptchaConfig, "solvers">> & {
  solvers?: Array<Partial<CaptchaSolverConfig> & Pick<CaptchaSolverConfig, "id">>;
}): Promise<CaptchaConfig> {
  return engine<CaptchaConfig>("captcha_set_config", { config });
}

export async function checkCaptchaBalance(solverId: string): Promise<{ solver_id: string; balance: number }> {
  return engine<{ solver_id: string; balance: number }>("captcha_check_balance", { solver_id: solverId });
}

export type CaptchaOutcome = "solved" | "failed" | "stalled" | "skipped" | "pending";
export type CaptchaVendor = "cloudflare" | "google" | "hcaptcha" | "image";

export type CaptchaHistoryEntry = {
  id: string;
  task_id?: string | null;
  task_name?: string | null;
  provider_id?: string | null;
  host?: string | null;
  captcha_type: string;
  type_label: string;
  vendor: CaptchaVendor;
  status: string;
  outcome: CaptchaOutcome;
  solver_id?: string | null;
  solver_label?: string | null;
  error?: string | null;
  created_at?: number | null;
  resolved_at?: number | null;
  duration_seconds?: number | null;
  retry_count: number;
  page_url?: string | null;
  group_id?: string | null;
};

export type ShortlinkHistoryHop = {
  hop: number;
  host: string;
  provider?: string | null;
  state?: string | null;
  error?: string | null;
  at?: number | null;
};

export type ShortlinkHistoryChain = {
  task_id: string;
  task_name?: string | null;
  task_state?: string | null;
  updated_at: number;
  failed: boolean;
  hops: ShortlinkHistoryHop[];
};

export type TimelineTone = "success" | "error" | "warning" | "neutral";

export type TaskTimelineEvent = {
  at: number;
  kind: "stage" | "captcha" | "shortlink" | "provider" | "state" | "log";
  title: string;
  tone: TimelineTone;
  detail?: string | null;
  duration_seconds?: number | null;
  stalled?: boolean;
  stage?: string;
  captcha?: CaptchaHistoryEntry;
  hop?: { hop: number; host?: string | null; state?: string | null; provider?: string | null };
};

export type TaskTimeline = {
  task_id: string;
  state: string;
  error?: string | null;
  started_at?: number | null;
  finished_at?: number | null;
  duration_seconds?: number | null;
  captchas: { total: number; solved: number; failed: number };
  shortlink_hops: number;
  stalled_at?: string | null;
  events: TaskTimelineEvent[];
};

export type TaskActivityCounts = Record<string, { captchas: number; captchas_failed: number; hops: number }>;

export async function getCaptchaHistory(limit = 200): Promise<CaptchaHistoryEntry[]> {
  return engine<CaptchaHistoryEntry[]>("captcha_history", { limit });
}

export async function getShortlinkHistory(limit = 30): Promise<ShortlinkHistoryChain[]> {
  return engine<ShortlinkHistoryChain[]>("shortlink_history", { limit });
}

export async function getTaskTimeline(id: string): Promise<TaskTimeline> {
  return engine<TaskTimeline>("task_timeline", { id });
}

export async function getTaskActivityCounts(ids: string[]): Promise<TaskActivityCounts> {
  return engine<TaskActivityCounts>("task_activity_counts", { ids });
}

export type MediaFormatOption = {
  format_id: string;
  ext: string;
  url: string;
  height?: number | null;
  resolution: string;
  fps?: number | null;
  filesize?: number | null;
  vcodec?: string;
  acodec?: string;
  is_video: boolean;
  is_audio: boolean;
  protocol: string;
};

export type MediaExtractionResult = {
  source_url: string;
  title: string;
  duration?: number | null;
  thumbnail?: string | null;
  selected_url: string;
  formats: MediaFormatOption[];
  resolved_item?: Record<string, unknown> | null;
};

export async function extractMedia(url: string): Promise<MediaExtractionResult> {
  return engine<MediaExtractionResult>("media_extract", { url });
}

export type FlareSolverrStatus = {
  available: boolean;
  endpoint: string;
  health?: Record<string, unknown> | null;
};

export async function checkFlareSolverrHealth(): Promise<FlareSolverrStatus> {
  return engine<FlareSolverrStatus>("flaresolverr_check_health");
}

export async function configureFlareSolverr(endpoint: string): Promise<{ configured: boolean; endpoint: string; available: boolean }> {
  return engine<{ configured: boolean; endpoint: string; available: boolean }>("flaresolverr_configure", { endpoint });
}

export type ClearcoteStatus = {
  verification?: "discovered" | "verified" | "failed";
  installed: boolean;
  executable?: string | null;
  version?: string | null;
  size_mb: number;
  can_run: boolean;
  supported?: boolean;
  unsupported_reason?: string;
};

export type CamoufoxStatus = ClearcoteStatus;

export async function checkClearcoteStatus(sandboxDir?: string | null): Promise<ClearcoteStatus> {
  return engine<ClearcoteStatus>("clearcote_status", sandboxDir ? { sandbox_dir: sandboxDir } : {});
}

export async function checkCamoufoxStatus(sandboxDir?: string | null): Promise<CamoufoxStatus> {
  return engine<CamoufoxStatus>("camoufox_status", sandboxDir ? { sandbox_dir: sandboxDir } : {});
}

export type ClearcoteInstall = {
  running: boolean;
  percent: number;
  message: string;
  error: string | null;
  status: ClearcoteStatus | null;
};

export type CamoufoxInstall = ClearcoteInstall;

/** Starts the Clearcote download in the engine (or returns the one already running). */
export async function startClearcoteInstall(): Promise<ClearcoteInstall> {
  return engine<ClearcoteInstall>("clearcote_install_start");
}

/** The running install's real progress, as the engine measures it. */
export async function getClearcoteInstall(): Promise<ClearcoteInstall> {
  return engine<ClearcoteInstall>("clearcote_install_progress");
}

export async function uninstallClearcote(): Promise<{ uninstalled: boolean }> {
  return engine<{ uninstalled: boolean }>("clearcote_uninstall");
}

/** Starts the slim Camoufox download in the engine (or returns the one already running). */
export async function startCamoufoxInstall(): Promise<CamoufoxInstall> {
  return engine<CamoufoxInstall>("camoufox_install_start");
}

/** The running Camoufox install's real progress, as the engine measures it. */
export async function getCamoufoxInstall(): Promise<CamoufoxInstall> {
  return engine<CamoufoxInstall>("camoufox_install_progress");
}

export async function uninstallCamoufox(): Promise<{ uninstalled: boolean }> {
  return engine<{ uninstalled: boolean }>("camoufox_uninstall");
}

export type StealthBrowserItemProgress = {
  running: boolean;
  installed: boolean;
  percent: number;
  message: string;
  error: string | null;
  status: ClearcoteStatus | null;
};

export type StealthBrowsersInstall = {
  running: boolean;
  overall_percent: number;
  sandbox_active?: boolean;
  sandbox_dir?: string | null;
  sandbox_cleaned?: boolean;
  items: {
    node: StealthBrowserItemProgress;
    clearcote: StealthBrowserItemProgress;
    camoufox: StealthBrowserItemProgress;
  };
};

export type StealthSandboxStatus = {
  active: boolean;
  sandbox_dir: string | null;
  cleaned?: boolean;
  removed_dir?: string | null;
};

/** Starts bounded-concurrency parallel install of Node driver + Clearcote + Slim Camoufox. */
export async function startStealthBrowsersInstall(
  targets?: Array<"node" | "clearcote" | "camoufox">,
  sandboxDir?: string | null,
): Promise<StealthBrowsersInstall> {
  const params: Record<string, unknown> = {};
  if (targets) params.targets = targets;
  if (sandboxDir) params.sandbox_dir = sandboxDir;
  return engine<StealthBrowsersInstall>("stealth_browsers_install_start", params);
}

/** Polls live per-component progress of the coordinated stealth-browser installer. */
export async function getStealthBrowsersInstall(): Promise<StealthBrowsersInstall> {
  return engine<StealthBrowsersInstall>("stealth_browsers_install_progress");
}

/** Dev-only: enters an isolated temporary solver sandbox pretending zero prerequisites exist. */
export async function enterStealthSandbox(): Promise<StealthSandboxStatus> {
  return engine<StealthSandboxStatus>("stealth_sandbox_enter");
}

/** Dev-only: deletes the temporary solver sandbox and restores normal solver discovery. */
export async function exitStealthSandbox(sandboxDir?: string | null): Promise<StealthSandboxStatus> {
  return engine<StealthSandboxStatus>("stealth_sandbox_exit", sandboxDir ? { sandbox_dir: sandboxDir } : {});
}

/** Reports whether the engine is currently running inside a fresh-install solver sandbox. */
export async function getStealthSandboxStatus(): Promise<StealthSandboxStatus> {
  return engine<StealthSandboxStatus>("stealth_sandbox_status");
}

export async function configureAudioSolver(params: { speech_service?: string; wit_api_key?: string; google_api_key?: string; enabled?: boolean }): Promise<{ configured: boolean; speech_service?: string; enabled?: boolean }> {
  return engine<{ configured: boolean; speech_service?: string; enabled?: boolean }>("audio_solver_configure", params);
}

export async function listLinkGrabber(state?: string): Promise<LinkGrabberEntry[]> {
  return engine<LinkGrabberEntry[]>("list_linkgrabber", state ? { state } : {});
}

export async function addLinkGrabber(text: string, source = "manual"): Promise<LinkGrabberEntry[]> {
  return engine<LinkGrabberEntry[]>("linkgrabber_add", { text, source });
}

export async function updateLinkGrabber(id: string, changes: Partial<Pick<LinkGrabberEntry, "state" | "selected" | "title" | "error">>): Promise<LinkGrabberEntry> {
  return engine<LinkGrabberEntry>("linkgrabber_update", { id, ...changes });
}

export async function deleteLinkGrabber(id: string): Promise<{ deleted: string }> {
  return engine<{ deleted: string }>("linkgrabber_delete", { id });
}

export async function deleteLinkGrabberMany(ids: string[]): Promise<{ deleted: number }> {
  return engine<{ deleted: number }>("linkgrabber_bulk_delete", { ids });
}

export async function retryLinkGrabber(ids: string[] = []): Promise<{ retried: number }> {
  return engine<{ retried: number }>("linkgrabber_retry", ids.length ? { ids } : {});
}

export async function clearLinkGrabber(state?: string): Promise<{ cleared: boolean }> {
  return engine<{ cleared: boolean }>("linkgrabber_clear", state ? { state } : {});
}

export async function enqueueLinkGrabber(ids: string[], destination?: string): Promise<Task[]> {
  return engine<Task[]>("linkgrabber_enqueue", { ids, destination });
}

export async function setClipboardWatcher(enabled: boolean): Promise<{ enabled: boolean }> {
  return engine<{ enabled: boolean }>("clipboard_set_enabled", { enabled });
}

export async function setClipboardAutostart(enabled: boolean, consent: boolean): Promise<{ enabled: boolean; consent: boolean; supported: boolean }> {
  return engine<{ enabled: boolean; consent: boolean; supported: boolean }>("clipboard_set_autostart", { enabled, consent });
}

export async function setAppAutostart(enabled: boolean): Promise<{ enabled: boolean; supported: boolean }> {
  return engine<{ enabled: boolean; supported: boolean }>("app_set_autostart", { enabled });
}

export async function getClipboardAutostart(): Promise<{ enabled: boolean; consent: boolean; supported: boolean }> {
  return engine<{ enabled: boolean; consent: boolean; supported: boolean }>("clipboard_get_autostart");
}

export async function bulkUpdateLinks(ids: string[], changes: Record<string, unknown>): Promise<{ updated: number; ids: string[] }> {
  return engine<{ updated: number; ids: string[] }>("linkgrabber_bulk_update", { ids, ...changes });
}

export async function inspectLink(id: string, resolve = false): Promise<Record<string, unknown>> {
  return engine<Record<string, unknown>>(resolve ? "linkgrabber_resolve" : "linkgrabber_inspect", { id });
}

export type IntakeKind = "hoster" | "folder" | "file" | "page" | "shortlink" | "unsupported" | "unknown";

export type IntakePageElement = MatrixElement & { provider_id?: string | null; unsupported?: boolean };

export type IntakeAnalysis = {
  url: string;
  kind: IntakeKind;
  provider_id?: string | null;
  provider_name?: string | null;
  media_kind?: "audio" | "video";
  message?: string;
  redirected_from?: string;
  via_shortlink?: { url: string; hops: number };
  file?: { name?: string | null; size?: number | null; mime?: string | null };
  page?: {
    url: string;
    title: string;
    favicon?: string | null;
    total_elements: number;
    ads_stripped?: number;
    used_headless?: boolean;
    has_countdown_timer?: boolean;
    elements: IntakePageElement[];
    save_as: string;
    error?: string;
  };
};

/** Work out what a pasted link is: a file, a file-host link, a folder, or a web page. */
export async function analyzeLink(url: string): Promise<IntakeAnalysis> {
  return engine<IntakeAnalysis>("intake_analyze", { url });
}

export async function inspectUrl(url: string): Promise<Record<string, unknown>> {
  return engine<Record<string, unknown>>("inspect_url", { url });
}

export async function enumerateProvider(url: string): Promise<TransferTreeItem[]> {
  return engine<TransferTreeItem[]>("enumerate", { url });
}

export async function listAccounts(providerId?: string): Promise<ProviderAccount[]> {
  return engine<ProviderAccount[]>("list_accounts", providerId ? { provider_id: providerId } : {});
}

export async function createAccount(params: {
  provider_id: string;
  label: string;
  account_type?: string;
  secret_value: string;
  quota_bytes?: number;
  verify?: boolean;
}): Promise<ProviderAccount> {
  return engine<ProviderAccount>("account_create", params);
}

export async function saveAccount(account: Partial<ProviderAccount> & { id: string; provider_id: string; credential_ref: string }): Promise<ProviderAccount> {
  return engine<ProviderAccount>("save_account", account as Record<string, unknown>);
}

export async function deleteAccount(accountId: string): Promise<{ deleted: string | null }> {
  return engine<{ deleted: string | null }>("account_delete", { account_id: accountId });
}

export async function selectAccount(providerId: string, accountId?: string): Promise<ProviderAccount | null> {
  return engine<ProviderAccount | null>("account_select", { provider_id: providerId, account_id: accountId });
}

export async function accountQuota(accountId: string, providerId?: string): Promise<Record<string, unknown>> {
  return engine<Record<string, unknown>>("account_quota", { account_id: accountId, provider_id: providerId });
}

export async function refreshAccount(accountId: string, providerId?: string): Promise<ProviderAccount> {
  return engine<ProviderAccount>("refresh_account", { account_id: accountId, provider_id: providerId });
}

export async function getGoogleOAuthUrl(clientId?: string): Promise<{ auth_url: string; client_id: string; scope: string }> {
  return engine<{ auth_url: string; client_id: string; scope: string }>("google_oauth_get_auth_url", clientId ? { client_id: clientId } : {});
}

export type ShortlinkHop = {
  hop_number: number;
  input_url: string;
  output_url: string;
  strategy: string;
  delay_seconds?: number;
  captcha_encountered?: boolean;
  status: string;
  error?: string | null;
};

export async function resolveShortlinkChain(
  url: string,
  taskId?: string,
  method?: "GET" | "POST",
  formData?: Record<string, string> | null,
  explore = false,
  exploreProgressId?: string,
  sourceUrl?: string,
): Promise<ShortlinkResolutionResult> {
  return engine<ShortlinkResolutionResult>("shortlink_resolve", {
    url,
    ...(sourceUrl ? { source_url: sourceUrl } : {}),
    ...(exploreProgressId ? { explore_progress_id: exploreProgressId } : {}),
    task_id: taskId,
    method: method || "GET",
    form_data: formData || null,
    ...(explore ? { explore } : {}),
  });
}


export async function importWireguardConfig(confText: string): Promise<{
  interface: Record<string, string>;
  peer: Record<string, string>;
  endpoint: string;
  address?: string;
  dns?: string;
}> {
  return engine<any>("route_import_wireguard", { conf_text: confText });
}

/** Saves a WireGuard location from its .conf; the engine keeps the keys in
 *  the secret store and runs the tunnel inside the transfer core. */
export async function saveWireguardRoute(id: string, confText: string, region: string): Promise<RouteProfile> {
  return engine<RouteProfile>("route_save_wireguard", { id, conf_text: confText, region });
}

export interface ProviderSignInPayload {
  account_number?: string;
  account_id?: string;
  totp?: string;
  access_token?: string;
  username?: string;
  password?: string;
  conf_text?: string;
}

/** Native VPN provider sign-in (Mullvad, WARP, IVPN, NordVPN, PIA). */
export async function providerAccountSignIn(
  provider: string,
  payload: string | ProviderSignInPayload = {},
): Promise<{ locations: number; device_name?: string | null }> {
  const body = typeof payload === "string" ? { account_number: payload } : payload;
  return engine("provider_account_login", { provider, ...body });
}

export async function providerAccountRefresh(provider: string): Promise<{ locations: number }> {
  return engine("provider_account_refresh", { provider });
}

/** Removes the account's locations and frees its device slot. */
export async function providerAccountSignOut(provider: string): Promise<{ removed: number }> {
  return engine("provider_account_logout", { provider });
}

export interface TailscaleExitNode {
  id: string;
  name: string;
  dns_name: string;
  ip: string;
  online: boolean;
  active: boolean;
  country: string;
  city: string;
  is_mullvad: boolean;
}

export interface TailscaleStatus {
  installed: boolean;
  running: boolean;
  backend_state?: string;
  error?: string;
  active_exit_node?: { id: string | null; online: boolean; ips: string[] } | null;
  exit_nodes: TailscaleExitNode[];
}

export async function getTailscaleStatus(): Promise<TailscaleStatus> {
  return engine<TailscaleStatus>("tailscale_status", {});
}

export async function setTailscaleExitNode(node: string | null, allowLan: boolean = true): Promise<TailscaleStatus> {
  return engine<TailscaleStatus>("tailscale_set_exit_node", { node: node ?? "", allow_lan: allowLan });
}

export interface TorInstance {
  port: number;
  label: string;
  endpoint: string;
  running: boolean;
}

export async function detectTorInstances(): Promise<{ instances: TorInstance[] }> {
  return engine<{ instances: TorInstance[] }>("tor_detect", {});
}

export async function rotateTorCircuit(profileId: string): Promise<{
  rotated: boolean;
  profile_id: string;
  health: { profile_id: string; healthy: boolean; checked_at: number; public_ip?: string | null; error?: string | null };
}> {
  return engine("tor_rotate_circuit", { profile_id: profileId });
}

export interface ExpressVpnStatus {
  installed: boolean;
  service_running?: boolean;
  cli_path?: string;
  logged_in: boolean;
  connected: boolean;
  region?: string;
  protocol?: string;
  network_lock?: string;
  split_tunnel?: string;
  smart_location?: string;
  vpn_ip?: string;
  pub_ip?: string;
  regions: string[];
  regions_loading?: boolean;
  can_auto_install?: boolean;
  install_method?: string | null;
  install_label?: string | null;
  install_url: string;
  setup_url: string;
  error?: string;
}

export async function getExpressVpnStatus(): Promise<ExpressVpnStatus> {
  return engine<ExpressVpnStatus>("expressvpn_status", {});
}

export async function expressVpnLogin(activationCode: string): Promise<ExpressVpnStatus> {
  return engine<ExpressVpnStatus>("expressvpn_login", { activation_code: activationCode });
}

export async function expressVpnLogout(): Promise<ExpressVpnStatus> {
  return engine<ExpressVpnStatus>("expressvpn_logout", {});
}

export async function expressVpnInstall(): Promise<{ started: boolean; method: string }> {
  return engine<{ started: boolean; method: string }>("expressvpn_install", {});
}

export async function expressVpnConnect(region?: string): Promise<ExpressVpnStatus> {
  return engine<ExpressVpnStatus>("expressvpn_connect", region ? { region } : {});
}

export async function expressVpnDisconnect(): Promise<ExpressVpnStatus> {
  return engine<ExpressVpnStatus>("expressvpn_disconnect", {});
}

export async function getDefaultVpn(): Promise<{ default_route_id: string }> {
  return engine<{ default_route_id: string }>("vpn_get_default", {});
}

export async function setDefaultVpn(profileId: string): Promise<{ default_route_id: string }> {
  return engine<{ default_route_id: string }>("vpn_set_default", { profile_id: profileId });
}

export interface AdblockStatus {
  lists: { name: string; bytes: number | null; updated_at: number | null }[];
  builtin_only: boolean;
  cache_bytes: number | null;
}

export async function getAdblockStatus(): Promise<AdblockStatus> {
  return engine<AdblockStatus>("adblock_status", {});
}

/** Fetches the filter lists now; each list reports ok or why it failed. */
export async function updateFilterLists(): Promise<Record<string, { ok: boolean; bytes?: number; error?: string }>> {
  return engine("adblock_update", {});
}

export interface TunnelStatus { socks: string; endpoint: string; handshake_age: number | null; tx_bytes: number | null; rx_bytes: number | null }

/** Tunnels running in the core, by route id. */
export async function getTunnelStatus(): Promise<Record<string, TunnelStatus>> {
  return engine<Record<string, TunnelStatus>>("tunnel_status", {});
}

export interface VpnConnectResult {
  active_route_id: string;
  previous_route_id?: string;
  already_connected?: boolean;
  connected: boolean;
  health: { profile_id: string; healthy: boolean; checked_at: number; public_ip?: string | null; error?: string | null };
  tunnel?: TunnelStatus | null;
}

export async function vpnConnect(profileId: string): Promise<VpnConnectResult> {
  return engine<VpnConnectResult>("vpn_connect", { profile_id: profileId });
}

export async function vpnDisconnect(): Promise<{ active_route_id: string; connected: boolean; previous_route_id: string }> {
  return engine("vpn_disconnect", {});
}

export async function vpnStatus(): Promise<{
  active_route_id: string;
  route_state: { profile_id: string; proxy: boolean; error?: string | null };
  tunnels: Record<string, TunnelStatus>;
}> {
  return engine("vpn_status", {});
}

export async function listRouteProfiles(): Promise<RouteProfile[]> {
  return engine<RouteProfile[]>("routes_list");
}

export async function saveRouteProfile(profile: {
  id: string;
  kind: string;
  endpoint?: string | null;
  region?: string | null;
  healthcheck_url?: string | null;
  enabled?: boolean;
  credential_ref?: string | null;
}): Promise<RouteProfile> {
  return engine<RouteProfile>("route_save", profile);
}

/** Links in pasted or typed text, by the engine's parser (adds https:// to scheme-less links). */
export async function extractLinks(text: string): Promise<string[]> {
  return (await engine<{ urls: string[] }>("urls_extract", { text })).urls;
}

export interface FaviconsResponse {
  icons: Record<string, string | null>;
  pending: string[];
}

/** Cached site icons as data URLs plus any hosts still fetching in the background. */
export async function getFaviconsBatch(hosts: string[]): Promise<FaviconsResponse> {
  const normalized = [...new Set(hosts.map((h) => h.trim().toLowerCase()).filter(Boolean))].sort();
  if (!normalized.length) return { icons: {}, pending: [] };
  const res = await engine<{ icons: Record<string, string | null>; pending?: string[] }>("favicons_get", {
    hosts: normalized,
  });
  return {
    icons: res.icons ?? {},
    pending: Array.isArray(res.pending) ? res.pending : [],
  };
}

/** Cached site icons as data URLs, fetched once per host by the engine. */
export async function getFavicons(hosts: string[]): Promise<Record<string, string | null>> {
  return (await getFaviconsBatch(hosts)).icons;
}

export interface RotateRouteResult {
  route: RouteProfile | null;
  previous_ip?: string | null;
  new_ip?: string | null;
  ip_changed?: boolean;
  strategy?: string;
  retried_task_id?: string;
  health?: { profile_id: string; healthy: boolean; checked_at: number; public_ip?: string | null; error?: string | null };
}

/** Definitive IP-verified rotation to a different server/exit IP. */
export async function nextHealthyRoute(current?: string | null, taskId?: string | null): Promise<RotateRouteResult> {
  const payload: Record<string, string> = {};
  if (current) payload.current = current;
  if (taskId) payload.task_id = taskId;
  return engine<RotateRouteResult>("route_next_healthy", payload);
}

export async function deleteRouteProfile(profileId: string): Promise<{ deleted: string }> {
  return engine<{ deleted: string }>("route_delete", { profile_id: profileId });
}

export async function checkRouteHealth(profileId: string): Promise<{
  profile_id: string;
  healthy: boolean;
  checked_at: number;
  public_ip?: string | null;
  error?: string | null;
}> {
  return engine<any>("route_health", { profile_id: profileId });
}

export async function listQuotaLocks(taskId?: string): Promise<Array<{
  task_id: string;
  provider_id: string;
  source_url: string;
  route_profile_id: string;
  outcome: string;
  reason?: string;
}>> {
  return engine<any>("provider_list_quota_locks", taskId ? { task_id: taskId } : {});
}

export async function detectSystemVpns(force: boolean = false): Promise<{
  adapters: Array<{ name: string; description: string; status: string }>;
}> {
  return engine<any>("vpn_detect_adapters", force ? { force: true } : {});
}

export interface PublicProxyItem {
  ip: string;
  port: string;
  protocols: string[];
  country: string;
  city?: string;
  responseTime: number;
  anonymityLevel: string;
  upTime: number;
}

export async function fetchPublicProxies(limit: number = 50, protocol?: string): Promise<PublicProxyItem[]> {
  return engine<PublicProxyItem[]>("routes_fetch_public_proxies", { limit, protocol });
}

export async function testProxyDownload(endpoint: string, kind: string = "http_proxy", credentialRef?: string | null): Promise<{
  ok: boolean;
  latency_ms: number;
  egress_ip?: string;
  status_code?: number;
  bytes_received?: number;
  error?: string;
}> {
  return engine<any>("routes_test_proxy_download", { endpoint, kind, ...(credentialRef ? { credential_ref: credentialRef } : {}) });
}

export async function listBandwidthProfiles(): Promise<BandwidthProfile[]> {
  return engine<BandwidthProfile[]>("list_bandwidth_profiles");
}

export async function setBandwidthRate(rateBytesPerSecond: number): Promise<{ rate_bytes_per_second: number }> {
  return engine<{ rate_bytes_per_second: number }>("set_bandwidth_rate", { rate_bytes_per_second: rateBytesPerSecond });
}

export async function getBandwidthAdmission(params: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
  return engine<Record<string, unknown>>("bandwidth_admission", params);
}

export async function getAdaptiveTransferStatus(): Promise<AdaptiveTransferStatus> {
  return engine<AdaptiveTransferStatus>("adaptive_transfer_status");
}

export async function bulkTransferAction(action: "pause" | "resume" | "stop"): Promise<BulkTransferActionResult> {
  // Stop keeps what has arrived, for all downloads as for one (see performTaskAction).
  const method = action === "resume" ? "tasks_resume_all" : "tasks_pause_all";
  return engine<BulkTransferActionResult>(method);
}

export async function getUiSnapshot(
  sections?: string[],
  knownRevisions?: Record<string, string | number>
): Promise<UiSnapshot> {
  const params: Record<string, unknown> = {};
  if (sections?.length) params.sections = sections;
  if (knownRevisions && Object.keys(knownRevisions).length > 0) {
    params.known_revisions = knownRevisions;
  }
  return engine<UiSnapshot>("ui_snapshot", params);
}

export async function getUiSettings(): Promise<UiSettings> {
  return engine<UiSettings>("ui_settings_get");
}

export async function updateUiSettings(changes: Partial<UiSettings>): Promise<SettingsUpdateResult> {
  return engine<SettingsUpdateResult>("ui_settings_update", { settings: changes });
}

export async function listNotifications(): Promise<NotificationSink[]> {
  return engine<NotificationSink[]>("list_notification_sinks");
}

export async function saveNotification(sink: NotificationSink): Promise<NotificationSink> {
  return engine<NotificationSink>("save_notification_sink", sink as unknown as Record<string, unknown>);
}

export async function deleteNotification(id: string): Promise<{ deleted: string }> {
  return engine<{ deleted: string }>("delete_notification_sink", { id });
}

export async function clearCompletedTasks(): Promise<{ deleted: number; affected_ids: string[] }> {
  return engine<{ deleted: number; affected_ids: string[] }>("clear_completed_tasks");
}

export async function setPluginEnabled(pluginId: string, enabled: boolean): Promise<{ plugin_id: string; enabled?: boolean }> {
  return engine<{ plugin_id: string; enabled?: boolean }>("set_plugin_state", { plugin_id: pluginId, enabled });
}

export async function openPath(path: string): Promise<void> {
  await invoke("open_path", { path });
}

export async function openWith(path: string): Promise<void> {
  await invoke("open_with", { path });
}

export async function revealInFolder(path: string): Promise<void> {
  await invoke("reveal_in_folder", { path });
}

export type EventEnvelope = {
  id: number;
  event_id: string;
  event_type: string;
  published_at?: number | null;
  task_id?: string | null;
  resource_id?: string | null;
  created_at?: number;
  payload: Record<string, unknown>;
};

export type ArchiveJob = {
  recovery_reason?: string | null;
  id: string;
  task_id: string;
  input_path: string;
  output_directory: string;
  format?: string | null;
  state: "queued" | "running" | "completed" | "failed" | "canceled" | string;
  progress_bytes: number;
  error?: string | null;
  operation: "extract" | "join_verify" | string;
  created_at: number;
  updated_at: number;
  revision?: number;
};

export async function getEventsSince(afterId: number = 0, limit: number = 100): Promise<EventEnvelope[]> {
  return engine<EventEnvelope[]>("list_events", { after_id: afterId, limit });
}

export async function acknowledgeEvent(id: number | number[]): Promise<{ acknowledged: number | number[] }> {
  if (Array.isArray(id)) {
    return engine<{ acknowledged: number[] }>("ack_event", { event_ids: id });
  }
  return engine<{ acknowledged: number }>("ack_event", { id });
}

export async function listArchiveJobs(taskId?: string): Promise<ArchiveJob[]> {
  return engine<ArchiveJob[]>("list_archive_jobs", taskId ? { task_id: taskId } : {});
}

/** Run a failed, canceled or blocked extraction again, optionally into another folder. */
export async function retryArchiveJob(
  jobId: string,
  outputDirectory?: string,
  password?: { ref: string; revision: number; rememberForOrigin?: boolean },
): Promise<ArchiveJob> {
  return engine<ArchiveJob>("retry_archive_job", {
    job_id: jobId,
    ...(password ? {
      password_ref: password.ref,
      expected_revision: password.revision,
      ...(password.rememberForOrigin ? { remember_for_origin: true } : {}),
    } : {}),
    ...(outputDirectory ? { output_directory: outputDirectory } : {}),
  });
}

export interface InnerArchive {
  path: string;
  name: string;
  parts: number;
  missing: number[];
  size: number;
  files: number | null;
  unpacked_size: number | null;
  encrypted: boolean;
  entries: { path: string; size: number }[];
  error?: string;
}

export interface ArchivePreview {
  entries?: { path: string; size: number }[];
  files?: number;
  unpacked_size?: number;
  encrypted?: boolean;
  /** False when the reading stopped before the end of the list. */
  complete?: boolean;
  /** A reason code; `previewProblem` has the sentence. */
  error?: string;
  parts: number;
  read_bytes: number;
}

/** What an archive holds, read from its link without downloading it. Parts go in order. */
export async function previewArchiveLinks(links: { url: string; referrer?: string }[]): Promise<ArchivePreview> {
  return engine<ArchivePreview>("archive_preview", { links });
}

export async function previewArchiveTasks(taskIds: string[]): Promise<ArchivePreview> {
  return engine<ArchivePreview>("archive_preview", { task_ids: taskIds });
}

/** Archives that a finished extraction left packed, with the files each one holds. */
export async function listInnerArchives(taskId: string): Promise<{ archives: InnerArchive[]; deletes_archives: boolean }> {
  return engine<{ archives: InnerArchive[]; deletes_archives: boolean }>("archive_inner_list", { task_id: taskId });
}

export async function extractInnerArchive(taskId: string, path: string): Promise<ArchiveJob> {
  return engine<ArchiveJob>("archive_inner_extract", { task_id: taskId, path });
}

export interface RemoteExtractResult {
  extracted: number;
  skipped: number;
  bytes_fetched: number;
  total_archive_bytes: number;
  requests: number;
}

export async function extractRemoteZipSelected(
  url: string,
  targetDir: string,
  selectedPaths: string[],
  taskId?: string,
): Promise<RemoteExtractResult> {
  return engine<RemoteExtractResult>("archive_extract_remote_zip", {
    url,
    target_dir: targetDir,
    selected_paths: selectedPaths,
    ...(taskId ? { task_id: taskId } : {}),
  });
}

export interface MultipartCheckResult {
  packages: {
    key: string;
    base_name: string;
    format_type: string;
    present_parts: number[];
    missing_parts: number[];
    duplicate_parts: number[];
    complete: boolean;
  }[];
  has_missing_parts: boolean;
  par2_index: string[];
  par2_recovery: string[];
  checksums: string[];
}

export async function checkMultipartLinks(items: string[]): Promise<MultipartCheckResult> {
  return engine<MultipartCheckResult>("archive_check_multipart", { items });
}

export interface SidecarVerifyResult {
  sidecar: string;
  ok: boolean;
  passed: string[];
  failed: { file: string; algorithm: string; expected: string; actual: string }[];
  missing: string[];
  needs_repair: boolean;
}

export async function verifyArchiveSidecar(sidecarPath: string, baseDir?: string): Promise<SidecarVerifyResult> {
  return engine<SidecarVerifyResult>("archive_verify_sidecar", {
    sidecar_path: sidecarPath,
    ...(baseDir ? { base_dir: baseDir } : {}),
  });
}

export interface ArchivePasswordSuggestions {
  source_origin: string | null;
  persistent: boolean;
  saved_for_origin: boolean;
  hints: string[];
}

export async function getArchivePasswordSuggestions(jobId: string): Promise<ArchivePasswordSuggestions> {
  return engine<ArchivePasswordSuggestions>("archive_password_suggestions", { job_id: jobId });
}

export interface SitePasswordOrigins {
  persistent: boolean;
  origins: { origin: string; updated_at: number }[];
}

export async function listSitePasswordOrigins(): Promise<SitePasswordOrigins> {
  return engine<SitePasswordOrigins>("list_site_password_origins", {});
}

export async function forgetSitePassword(origin: string): Promise<{ forgotten: boolean; origin: string }> {
  return engine<{ forgotten: boolean; origin: string }>("forget_site_password", { origin });
}

export type PythonEnvironmentStatus = {
  installed: boolean;
  version: string | null;
  sidecar_available: boolean;
  can_run: boolean;
};

export async function checkPythonEnvironment(): Promise<PythonEnvironmentStatus> {
  return invoke<PythonEnvironmentStatus>("check_python_environment");
}

export async function installPythonWinget(): Promise<string> {
  return invoke<string>("install_python_winget");
}

export type MatrixElement = {
  id: string;
  tag: "a" | "button" | "form";
  text: string;
  target_url: string;
  host: string;
  provider_id?: string | null;
  score: number;
  category: "high_utility" | "candidate" | "secondary";
  is_shortlink: boolean;
  method?: "GET" | "POST";
  form_data?: Record<string, string> | null;
  filename_hint?: string;
  size_hint?: string;
  selected?: boolean;
  favicon?: string;
  page_title?: string;
  is_multipart?: boolean;
  multipart_base?: string;
  multipart_part?: number;
  multipart_total?: number;
  multipart_format?: string;
  package_name?: string;
  /** What the target file is (engine file category), separate from `category`'s usefulness tier. */
  file_kind?: FileCategory;
  /** Rust explore_ranker structural grouping & semantic role metadata. */
  payload_role?: string;
  logical_group_id?: string;
  mirror_host?: string;
  is_best?: boolean;
  dom_region?: string;
  /** Nearest preceding heading or container label extracted from the DOM. */
  section_heading?: string;
  /** DOM identity hints so follow_download clicks the exact button the user chose. */
  element_id?: string;
  element_classes?: string[];
  is_chrome?: boolean;
  /** Engine-qualified followability (true if this element can be followed further). */
  followable?: boolean;
  /** Human-readable reason when `followable` is false. */
  unfollowable_reason?: string | null;
  /** Optional media format ID when extracted via yt-dlp. */
  format_id?: string | null;
  /** Optional media extractor identifier (e.g., "youtube", "Reddit"). */
  media_extractor?: string | null;
  /** Canonical source URL (preferred over expiring CDN URLs when queuing). */
  source_url?: string | null;
  /** Provider-scoped item identifier (used as `selected_item_ids` when queuing one item from a folder). */
  item_id?: string | null;
  /** Nested folder path segments for structured collections (albums, galleries, S3, feeds). */
  group_path?: string[];
  /** Semantic collection subtype when grouped into a collection folder. */
  collection_subtype?: "album" | "playlist" | "series" | "gallery" | "folder" | "feed" | "collection" | "";
  /** Optional duration in seconds for media items. */
  duration?: number | null;
  /** Optional 1-based track/episode index preserving album order. */
  track_number?: number | null;
  /** Optional short badge pill (e.g., "FLAC", "1080p"). */
  quality_badge?: string | null;
  /** Optional media options / track metadata forwarded to add_task. */
  media_options?: MediaOptions | null;
  /** Chance (0-1) that this is the file the request asked for. Separate from `score`. */
  chance?: number;
  /** Codes for why, most useful first (`exploreExt.why.*`). */
  chance_reasons?: string[];
  /** Page the file was found on, when a search opened more than one. */
  found_on?: string;
  /** A site plugin listed this file. */
  supported_site?: boolean;
  /** Other places offering the same file, in the order to try them. Archive sets list a host and its part count instead of an address. */
  mirrors?: { host: string; url?: string; found_on?: string; parts?: number }[];
};

/** What a search for a described file did. */
export type ExplorePick = {
  request: string;
  pages: string[];
  stopped: "sure" | "no_more_pages" | "page_limit" | "time_limit" | "cancelled";
  files: number;
  /** Chance that none of the files is the one asked for. */
  none: number;
  /** Ids of download buttons worth trying. The search never presses one. */
  buttons?: string[];
  gates: { url: string; page_url: string; chance: number; gate_type?: string | null; reason?: string | null }[];
};

export type ExploreAuthPayload = {
  username?: string;
  password?: string;
  cookies?: string;
  save_for_domain?: boolean;
  use_saved?: boolean;
};

export type CrawlPageMatrixResponse = {
  url: string;
  verification_url?: string;
  title: string;
  favicon?: string;
  total_elements: number;
  ads_stripped: number;
  used_headless: boolean;
  has_countdown_timer: boolean;
  elements: MatrixElement[];
  /** Which orchestrator tier satisfied the crawl (plugin, media, static, clearcote, flaresolverr). */
  tier_used?: string;
  /** Bot-protection signals detected during static probing. */
  bot_signals?: string[];
  /** True when the page landed on a CAPTCHA or login gate. */
  gated?: boolean;
  gate_type?: string | null;
  /** True when the crawled target has no further followable/downloadable items. */
  terminal?: boolean;
  terminal_reason?: string | null;
  password_hints?: string[];
  /** Present only when a request was given and rated. */
  pick?: ExplorePick;
  /** Why a request was given but ordinary results are shown. */
  pick_unavailable?: string;
};

export async function crawlPageMatrix(
  url: string,
  forceHeadless: boolean = false,
  auth?: ExploreAuthPayload,
  sourceUrl?: string,
  exploreProgressId?: string,
  request?: string,
): Promise<CrawlPageMatrixResponse> {
  return engine<CrawlPageMatrixResponse>("crawl_page_matrix", {
    url,
    ...(exploreProgressId ? { explore_progress_id: exploreProgressId } : {}),
    force_headless: forceHeadless,
    ...(sourceUrl ? { source_url: sourceUrl } : {}),
    ...(auth ? { auth } : {}),
    ...(request ? { request } : {}),
  });
}

/** Stops a running search; what it found so far is still returned by the original call. */
export async function cancelExploreSearch(exploreProgressId: string): Promise<{ cancelled: boolean }> {
  return engine("explore_search_cancel", { explore_progress_id: exploreProgressId });
}

/** What a plugin says a link holds, read without starting a download. */
export interface FileDetails {
  name: string;
  size: number | null;
  /** 1 for a file; more for a folder, whose name this then is. */
  files: number;
  /** File category; "" for a folder. */
  kind: string;
  /** By page address: the link's score there, now that its host confirmed a file named after that page. */
  scores?: Record<string, number>;
  /** True when the host confirmed the file is gone (HTTP 404/410). */
  dead?: boolean;
  /** HTTP status returned for a dead link (e.g. 404 or 410). */
  status?: number | null;
  /** Short refusal detail for a dead link. */
  error?: string;
}

/** Answers with what is known now; the rest follows as ExploreFileDetails events. */
export async function exploreFileDetails(urls: string[], pages: Record<string, { title: string; urls: string[] }> = {}): Promise<{ known: Record<string, FileDetails>; pending: string[] }> {
  return engine("explore_file_details", { urls, pages });
}

export type ShortlinkResolutionResult = {
  final_url: string;
  hops: ShortlinkHop[];
  /** Button-following only: the file found, its name, what was passed over and why. */
  direct_url?: string | null;
  filename?: string | null;
  rejected?: { text: string; url: string; reason: string; page: string }[];
  captcha?: boolean;
  gated?: boolean;
  outcome?: string | null;
  error?: string | null;
  /** Set when the button leads to more than one file: the parts of one archive (`is_multipart`), or separate links. */
  parts?: MatrixElement[];
};

export type FollowButtonHint = {
  link_key?: string;
  href?: string;
  text?: string;
  element_id?: string;
  tag?: string;
  classes?: string[];
};

/** Clicks through from a page or button, in the browser with ads blocked, to the file it leads to. */
export async function followDownload(
  url: string,
  auth?: ExploreAuthPayload,
  buttonHint?: FollowButtonHint,
  exploreProgressId?: string,
  sourceUrl?: string,
  disableAdblock?: boolean,
): Promise<ShortlinkResolutionResult> {
  return engine<ShortlinkResolutionResult>("follow_download", {
    url,
    ...(sourceUrl ? { source_url: sourceUrl } : {}),
    ...(exploreProgressId ? { explore_progress_id: exploreProgressId } : {}),
    ...(auth ? { auth } : {}),
    ...(buttonHint ? { button_hint: buttonHint } : {}),
    ...(disableAdblock ? { disable_adblock: true } : {}),
  });
}

/** A site's page the engine shows as pictures; the user's own clicks lead through it. */
export type PageWindowView = {
  session: string;
  state: "opening" | "open" | "found" | "closed" | "failed";
  version: number;
  host?: string;
  /** Why the last press did nothing. */
  notice?: "changed" | "advert_closed" | null;
  reason?: string;
  can_go_back?: boolean;
  /** Set when the presses led to a file or to a link a plugin downloads. */
  found?: { url: string; page: string } | null;
  /** The newest picture, when it is newer than the one asked with. */
  image?: string | null;
};

export async function openPageWindow(url: string, sourceUrl?: string): Promise<{ session: string }> {
  return engine<{ session: string }>("page_window_open", { url, ...(sourceUrl ? { source_url: sourceUrl } : {}) });
}

export async function lookAtPageWindow(session: string, known: number): Promise<PageWindowView> {
  return engine<PageWindowView>("page_window_look", { session, known });
}

/** `x` and `y` are shares of the picture numbered `version`. */
export async function actOnPageWindow(
  session: string,
  action: "press" | "scroll" | "back" | "close",
  details: { version?: number; x?: number; y?: number; by?: number } = {},
): Promise<{ done: boolean }> {
  return engine<{ done: boolean }>("page_window_do", { session, action, ...details });
}

export const resolveShortlink = resolveShortlinkChain;

// ─── Telemetry & Dev Logs IPC / RPC ──────────────────────────────────────────

export {
  emitLog,
  type LogLevel,
  type LogErrorDetails,
  type LogEvent,
  type LogQueryOptions,
  type LogQueryResponse,
  type LogExportResponse,
} from "./lib/telemetry";

import { emitLog, type LogQueryOptions, type LogQueryResponse, type LogExportResponse } from "./lib/telemetry";

export async function logsQuery(options?: LogQueryOptions): Promise<LogQueryResponse> {
  return engine<LogQueryResponse>("logs_query", options || {});
}

export async function logsClear(): Promise<{ cleared: boolean }> {
  return engine<{ cleared: boolean }>("logs_clear", {});
}

export async function logsExport(targetPath?: string): Promise<LogExportResponse> {
  return engine<LogExportResponse>("logs_export", targetPath ? { target_path: targetPath } : {});
}

export async function openDevLogsWindow(): Promise<void> {
  return invoke("open_dev_logs_window");
}

export async function closeDevLogsWindow(): Promise<void> {
  return invoke("close_dev_logs_window");
}

export async function toggleDevLogsWindow(): Promise<boolean> {
  return invoke<boolean>("toggle_dev_logs_window");
}

export async function isDevLogsWindowOpen(): Promise<boolean> {
  return invoke<boolean>("is_dev_logs_window_open");
}

export async function getCnlStatus(): Promise<CnlStatus> {
  return engine<CnlStatus>("cnl_get_status", {});
}

export async function retryCnlBind(): Promise<CnlStatus> {
  return engine<CnlStatus>("cnl_retry_bind", {});
}

export type BrowserBridgeStatus = {
  installed: boolean;
  local_files_installed?: boolean;
  host_path?: string | null;
  host_exists?: boolean;
  bridge_active?: boolean;
  registration_root?: string;
  native_host_name?: string;
  protocol_version?: string;
  browsers: Record<string, boolean>;
  allowed_origins?: string[];
  allowed_extensions?: string[];
  issues?: string[];
};

export type BrowserSessionRecord = {
  domain: string;
  cookie_count: number;
  updated_at?: number;
};

export async function getBrowserBridgeStatus(): Promise<BrowserBridgeStatus | null> {
  if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) {
    return null;
  }
  return invoke<BrowserBridgeStatus>("browser_status");
}

export async function repairBrowserBridge(extraExtensionIds?: string[]): Promise<BrowserBridgeStatus | null> {
  if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) {
    return null;
  }
  await invoke("browser_install", extraExtensionIds?.length ? { extraExtensionIds } : {});
  return invoke<BrowserBridgeStatus>("browser_status");
}

export async function listBrowserSessions(): Promise<BrowserSessionRecord[]> {
  const res = await engine<{ sessions?: BrowserSessionRecord[] }>("browser_sessions_list", {});
  return Array.isArray(res?.sessions) ? res.sessions : [];
}

export async function clearBrowserSession(domain: string): Promise<{ cleared: boolean; domain: string }> {
  return engine<{ cleared: boolean; domain: string }>("browser_session_clear", { domain });
}

export type TutorialDemoSession = {
  running: boolean;
  port?: number;
  base_url?: string;
  demo_dir?: string;
  explore_url?: string;
  video_url?: string;
  multipart_urls?: string[];
  cleaned?: boolean;
  purged_records?: number;
};

export async function tutorialDemoStart(): Promise<TutorialDemoSession> {
  return engine<TutorialDemoSession>("tutorial_demo_start", {});
}

export async function tutorialDemoStatus(): Promise<TutorialDemoSession> {
  return engine<TutorialDemoSession>("tutorial_demo_status", {});
}

export async function tutorialDemoStop(): Promise<TutorialDemoSession> {
  return engine<TutorialDemoSession>("tutorial_demo_stop", {});
}

// ---------------------------------------------------------------------------
// Missing-file cleanup, Quiet Mode, Settings Export/Import, Grabbers, Bundles
// ---------------------------------------------------------------------------

export type MissingTasksResult = { missing_ids: string[]; checked: number };
export type DeleteMissingResult = {
  affected_ids: string[];
  skipped: Array<{ id: string; reason: string }>;
  deleted_count: number;
};

export async function findMissingTasks(): Promise<MissingTasksResult> {
  return engine<MissingTasksResult>("find_missing_tasks", {});
}

export async function deleteMissingTasks(ids?: string[]): Promise<DeleteMissingResult> {
  return engine<DeleteMissingResult>("delete_missing_tasks", ids ? { ids } : {});
}

export async function isQuietModeActive(): Promise<boolean> {
  return invoke<boolean>("is_quiet_mode_active");
}

export type SettingDiffEntry = {
  section: string;
  key: string;
  current_value: unknown;
  incoming_value: unknown;
  default_checked: boolean;
  warning: string | null;
};

export type SettingsExportResult = {
  bundle: { format: string; version: number; settings: Record<string, Record<string, unknown>> };
  text: string;
};

export async function settingsExport(): Promise<SettingsExportResult> {
  return engine<SettingsExportResult>("settings_export", {});
}

export async function settingsImportPreview(rawTextOrBundle: string | Record<string, unknown>): Promise<{
  diffs: SettingDiffEntry[];
  unknown_sections: string[];
}> {
  const payload = typeof rawTextOrBundle === "string" ? { text: rawTextOrBundle } : { bundle: rawTextOrBundle };
  return engine("settings_import_preview", payload);
}

export async function settingsImportApply(
  rawTextOrBundle: string | Record<string, unknown>,
  selected?: Array<{ section: string; key: string }>,
): Promise<{ settings: Record<string, unknown>; changed: unknown; revision: number; applied_count: number }> {
  const payload: Record<string, unknown> =
    typeof rawTextOrBundle === "string" ? { text: rawTextOrBundle } : { bundle: rawTextOrBundle };
  if (selected) payload.selected = selected;
  return engine("settings_import_apply", payload);
}

export async function importLinksFromText(
  text: string,
  existingUrls?: string[],
): Promise<
  | { kind: "ef2"; entries: Array<{ url: string; filename: string | null; referer: string | null; user_agent: string | null }> }
  | { kind: "shortcut" | "text"; urls: string[] }
> {
  return engine("import_links_from_text", existingUrls ? { text, existing_urls: existingUrls } : { text });
}

export type GrabbedAsset = {
  name: string;
  relative_path: string;
  url: string;
  size: number | null;
  sha256: string | null;
};

export async function expandGrabberUrl(url: string): Promise<{
  source: "github_release" | "huggingface";
  assets: GrabbedAsset[];
  skipped?: number;
}> {
  return engine("grabber_expand_url", { url });
}

export async function exportUnfinishedBundle(
  taskId: string,
  bundlePath: string,
  partPath?: string,
  journalPath?: string,
): Promise<{ bundle_path: string }> {
  return engine("export_unfinished_bundle", {
    task_id: taskId,
    bundle_path: bundlePath,
    ...(partPath ? { part_path: partPath } : {}),
    ...(journalPath ? { journal_path: journalPath } : {}),
  });
}

export async function importUnfinishedBundle(
  bundlePath: string,
  filename: string,
  destination?: string,
): Promise<{ part_path: string; journal_path: string; metadata: Record<string, unknown> }> {
  return engine("import_unfinished_bundle", {
    bundle_path: bundlePath,
    filename,
    ...(destination ? { destination } : {}),
  });
}

export type Aria2ServerStatus = {
  running: boolean;
  host: string;
  port: number;
  allow_origin_all: boolean;
  error?: string | null;
};

export async function aria2Status(): Promise<Aria2ServerStatus> {
  return engine<Aria2ServerStatus>("aria2_status", {});
}

export async function aria2Start(options: {
  secret: string;
  host?: string;
  port?: number;
  allow_origin_all?: boolean;
}): Promise<Aria2ServerStatus> {
  return engine<Aria2ServerStatus>("aria2_start", options);
}

export async function aria2Stop(): Promise<Aria2ServerStatus> {
  return engine<Aria2ServerStatus>("aria2_stop", {});
}

export async function debridUnlock(
  url: string,
  providerId?: string,
): Promise<{ unlocked: boolean; provider_id: string; filename: string | null; size: number | null; host: string | null; masked_url: string }> {
  return engine("debrid_unlock", providerId ? { url, provider_id: providerId } : { url });
}

export type LinkProbeOutcome = {
  url: string;
  final_url: string;
  status: number | null;
  alive: boolean;
  size_bytes: number | null;
  accept_ranges: boolean;
  filename: string | null;
  content_type: string;
  is_trap_exe: boolean;
  latency_ms: number;
  error: string | null;
};

export async function probeExploreLinks(
  urls: string[],
  options?: { max_concurrency?: number; timeout_ms?: number },
): Promise<{ outcomes: LinkProbeOutcome[] }> {
  return engine("probe_links", { urls, ...(options ?? {}) });
}
