import { failureCode } from "../lib/failureReason.ts";
import { extractionFolders } from "../lib/extractionFolders.ts";
import type { LinkGrabberEntry, Task, TaskState, UiSettings } from "../api";
import type { DownloadStatus, DownloadWithHistory } from "./FigmaApp";
import { getMultiPartFolder } from "../lib/multipart.ts";
import { isActiveStage, isStoppedTransfer, stageProgressBytes } from "./types.ts";
import { bestTitle, extractUrlCandidates } from "../lib/titleScorer.ts";
import { formatBytes, formatDuration, formatShortTime } from "../lib/format.ts";
import { tr } from "../lib/i18nBridge.ts";
import { isSolving, needsUserLabel, SOLVER_STAGES } from "../lib/stopReason.ts";

const mb = (bytes?: number | null) => (bytes && bytes > 0 ? bytes / (1024 * 1024) : 0);

function extension(task: Task): string {
  const name = task.display_name || task.source_url;
  const value = name.split(/[?#]/, 1)[0].split("/").pop() || "FILE";
  return value.includes(".") ? value.split(".").pop()!.toUpperCase() : "FILE";
}

function displayTime(timestamp?: number | null): string {
  if (!timestamp) return "—";
  return formatShortTime(timestamp * 1000) || "—";
}

function etaLabel(seconds?: number | null): string {
  if (seconds === undefined || seconds === null || !Number.isFinite(seconds)) return "—";
  if (seconds <= 0) return formatDuration(0) === "--" ? "0s" : formatDuration(0);
  const formatted = formatDuration(seconds);
  return formatted === "--" ? "—" : formatted;
}

const STAGE_LABEL_KEYS: Record<string, [string, string]> = {
  resolving_metadata: ["downloads.status.gettingMetadata", "Getting metadata"],
  hoster_wait_timer: ["downloads.status.waitingTimer", "Waiting timer"],
  captcha_challenge_detected: ["downloads.status.captcha", "CAPTCHA detected"],
  captcha_solving: ["downloads.status.captcha", "Solving CAPTCHA"],
  captcha_verifying: ["downloads.status.verifying", "Verifying CAPTCHA"],
  direct_link_acquired: ["downloads.status.resolving", "Direct link ready"],
  downloading: ["downloads.status.downloading", "Downloading"],
  verifying_integrity: ["downloads.status.verifying", "Verifying"],
  unraring_pending: ["downloads.status.waiting", "Waiting for archive parts"],
  unraring_extracting: ["downloads.status.extracting", "Extracting"],
  archive_cleanup: ["downloads.status.extracting", "Cleaning up archives"],
  archive_failed: ["downloads.status.failed", "Extraction failed"],
  archive_needs_user: ["downloads.status.waiting", "Extraction needs input"],
  completed: ["downloads.status.completed", "Completed"],
  failed: ["downloads.status.failed", "Failed"],
};

function stageLabel(stage: string): string | undefined {
  const entry = STAGE_LABEL_KEYS[stage];
  return entry ? tr(entry[0], entry[1]) : undefined;
}

function progressSuffix(stage: string | null | undefined, detail: Record<string, unknown> | undefined): string {
  if (!stage) return "";
  const staged = stageProgressBytes({ stage, stageDetail: detail });
  if (!staged) return "";
  return ` (${Math.round((staged.progress / staged.expected) * 100)}%)`;
}

/** Solver micro-steps, surfaced as detail on a stable `captcha_solving` stage. */
const SOLVER_STEP_LABELS: Record<string, string> = {
  solver_retry: "retrying with verified session",
  solver_queued: "waiting for a solver",
  code_needed: "type the code on the Captchas page",
  click_needed: "click the place the site asks for",
  answer_checking: "checking your answer",
  browser_wait: "waiting for browser startup",
  browser_start: "starting browser",
  browser_reuse: "reusing browser",
  browser_fallback: "switching browsers",
  browser_context: "opening private session",
  browser_check: "checking page",
  navigating: "opening page",
  step_advance: "advancing to download",
  step2_clicked: "advancing to download",
  turnstile_detected: "widget found",
  turnstile_solved: "verifying token",
};

export function solverProgress(step: unknown, engine: unknown): string | undefined {
  const label = typeof step === "string" ? SOLVER_STEP_LABELS[step] : undefined;
  if (label) return `${typeof engine === "string" && engine ? engine : "Solving CAPTCHA"} — ${label}`;
}

function stageDetailLabel(stage: string, detail: Record<string, unknown> | undefined): string | undefined {
  if (stage === "hoster_wait_timer") {
    const countdown = typeof detail?.countdown_seconds === "number" ? detail.countdown_seconds : undefined;
    return countdown !== undefined ? `Waiting timer (${countdown}s)...` : "Waiting timer...";
  }
  if (stage === "captcha_solving") {
    const solver = typeof detail?.solver === "string" ? detail.solver : undefined;
    // The solver's internal step refines the label WITHOUT the stage changing.
    // These used to each rewrite the task's top-level stage, so one CAPTCHA
    // read as solving -> getting metadata -> solving -> waiting timer.
    const progress = solverProgress(detail?.solver_step, detail?.solver_engine);
    if (progress) return progress;
    return solver ? `Solving CAPTCHA (${solver})` : "Solving CAPTCHA";
  }
  if (stage === "captcha_challenge_detected" && detail?.manual_required) {
    return "CAPTCHA — action needed";
  }
  if (stage === "verifying_integrity") return `${tr("downloads.status.verifying", "Verifying")}${progressSuffix(stage, detail)}`;
  if (stage === "unraring_pending") {
    return detail?.parts === 1 ? tr("downloads.status.queued", "Queued for extraction") : tr("downloads.status.waiting", "Waiting for archive parts");
  }
  if (stage === "unraring_extracting") {
    if (detail?.repairing) return `${tr("downloads.status.repairing", "Repairing")}${progressSuffix(stage, detail)}`;
    // An extraction reports bytes written so far, not a ratio (see stageProgressBytes).
    const written = detail?.operation === "extract" && typeof detail.progress_bytes === "number" ? detail.progress_bytes : 0;
    const extracting = tr("downloads.status.extracting", "Extracting");
    return written > 0
      ? tr("downloads.status.extractingSoFar", "Extracting ({{bytes}} so far)", { bytes: formatBytes(written) })
      : `${extracting}${progressSuffix(stage, detail)}`;
  }
  if (stage === "archive_failed" || stage === "archive_needs_user") {
    const reason = typeof detail?.error === "string" ? detail.error : "";
    const base = stageLabel(stage) ?? stage;
    return reason ? `${base}: ${reason}` : base;
  }
  if (stage === "archive_cleanup") return tr("downloads.status.extracting", "Cleaning up archives");
  return undefined;
}

function stageDetailedStatus(task: Task, state: TaskState): string | undefined {
  const stage = task.stage;
  const detail = (task.stage_detail || {}) as Record<string, unknown>;
  if (stage) {
    const specific = stageDetailLabel(stage, detail);
    if (specific) return specific;
    const label = stageLabel(stage);
    if (label) return label;
  }
  // Legacy fallback for engines predating the canonical stage machine.
  if (state === "pending_probe") return tr("downloads.status.waitingPart1", "Waiting for Part 1");
  if (state === "resolving") {
    const solverStage = task.user_challenge?.solver_stage as string | undefined;
    const countdownSec = typeof task.user_challenge?.countdown_seconds === "number" ? task.user_challenge.countdown_seconds as number : undefined;
    if (solverStage === "turnstile_detected") return "Solving Turnstile";
    if (solverStage === "turnstile_solved") return "Turnstile Solved";
    if (countdownSec !== undefined) return `Waiting countdown (${countdownSec}s)...`;
    if (solverStage === "countdown") return "Waiting countdown...";
    if (solverStage === "step2_clicked" || solverStage === "step_advance") return "Advancing step...";
    if (solverStage === "primed" || task.user_challenge?.primed) return "Primed (Ready)";
    return "Getting metadata";
  }
  return undefined;
}

/**
 * Explicit scheduler-state projection. `postprocessing` is active archive
 * work (not a waiting position), and `verifying` continues the transfer, so
 * both project to "downloading"; stage-aware renderers keep speed/ETA hidden
 * unless the task is genuinely in `downloading`.
 */
const STATE_STATUS: Record<TaskState, DownloadStatus> = {
  queued: "queued",
  pending_probe: "queued",
  resolving: "queued",
  preflight: "queued",
  needs_user: "needs_user",
  downloading: "downloading",
  verifying: "downloading",
  postprocessing: "downloading",
  paused: "paused",
  retrying: "queued",
  completed: "completed",
  failed: "error",
  canceled: "cancelled",
};

function slotLabel(reason: unknown): string {
  switch (reason) {
    case "storage": return tr("downloads.status.storageSlot", "Waiting for storage host");
    case "host": return tr("downloads.status.hostSlot", "Waiting for host");
    case "provider": return tr("downloads.status.providerSlot", "Waiting for provider");
    case "rate": return tr("downloads.status.rateSlot", "Waiting for rate limit");
    default: return tr("downloads.status.transferSlot", "Waiting for slot");
  }
}

function taskCollectionMeta(task: Task): {
  packageKind: "archive" | "collection" | null;
  packageName: string | null;
  collectionSubtype: import("./types").CollectionSubtype | null;
} {
  const bc = (task.browser_context || {}) as Record<string, unknown>;
  const rawKind = typeof bc.package_kind === "string" ? bc.package_kind.toLowerCase() : "";
  const isCol = rawKind === "collection" || Boolean(task.package_key?.startsWith("collection:"));
  const packageKind = isCol ? "collection" : (rawKind === "archive" ? "archive" : null);
  const packageName = typeof bc.package_name === "string" && bc.package_name.trim() ? bc.package_name.trim() : null;
  const rawSub = typeof bc.collection_subtype === "string" ? bc.collection_subtype.toLowerCase() : "";
  const validSubs = new Set(["album", "playlist", "series", "gallery", "folder", "feed", "collection"]);
  const collectionSubtype = validSubs.has(rawSub)
    ? (rawSub as import("./types").CollectionSubtype)
    : (isCol ? "collection" : null);
  return { packageKind, packageName, collectionSubtype };
}

export function taskToFigmaDownload(
  task: Task,
  speedHistory: number[] = [],
  extractedDirectory?: string,
  speedBands?: import("./types").SpeedBandKind[]
): DownloadWithHistory {
  const state = task.state;
  const status = STATE_STATUS[state] ?? "queued";
  const stopped = isStoppedTransfer({ status, stage: task.stage ?? undefined, stageDetail: task.stage_detail ?? undefined, user_action: task.user_action, user_challenge: task.user_challenge });
  // A stopped task keeps the last stage it reached. Only a stopped extraction still
  // describes it; any other stage would make it look busy (or already finished).
  const staleStage = isActiveStage(task.stage) || ((status === "needs_user" || status === "paused") && (task.stage === "completed" || task.stage === "failed"));
  if (stopped && staleStage) {
    task = { ...task, stage: null, stage_detail: {}, stage_entered_at: null };
  }

  const activeSolver = !stopped && task.user_challenge?.solver_active && task.stage !== "hoster_wait_timer" && task.stage !== "direct_link_acquired"
    ? solverProgress(task.user_challenge.solver_stage, task.user_challenge.solver_engine) : undefined;
  const phase = state === "downloading" ? task.stage_detail?.transfer_phase : undefined;
  const waiting = phase === "waiting_slot" || (!phase && state === "downloading" && task.user_challenge?.waiting_storage_slot);
  // Until the solver reports its first step, the stage is still the one before the CAPTCHA.
  const solverStarting = isSolving({ status, stage: task.stage ?? undefined, user_action: task.user_action, user_challenge: task.user_challenge })
    && !SOLVER_STAGES.includes(task.stage ?? "") && task.stage !== "direct_link_acquired";
  const stageDerived = activeSolver || (solverStarting ? stageDetailLabel("captcha_solving", undefined) : waiting
    ? slotLabel(task.stage_detail?.wait_reason)
    : phase === "connecting" ? tr("downloads.status.connectingTransfer", "Connecting")
    : stageDetailedStatus(task, state));
  let detailedStatus: string | undefined;
  if (stageDerived) detailedStatus = stageDerived;
  else if (state === "queued") {
    const waitCode = task.queue_wait?.code;
    const localizedWait = waitCode ? tr(`errors.queueWait.${waitCode}`, task.queue_wait?.label || "") : task.queue_wait?.label;
    detailedStatus = task.user_challenge?.primed ? tr("downloads.status.queued", "Primed (Ready)") : localizedWait || tr("downloads.status.queued", "Starting");
  }
  else if (state === "downloading") detailedStatus = tr("downloads.status.downloading", "Downloading");
  else if (state === "preflight") detailedStatus = tr("downloads.status.resolving", "Preparing");
  else if (state === "verifying") detailedStatus = tr("downloads.status.verifying", "Verifying");
  else if (state === "postprocessing") detailedStatus = tr("downloads.status.extracting", "Extracting");
  else if (state === "needs_user") {
    detailedStatus = needsUserLabel(task);
  } else if (state === "retrying") detailedStatus = tr("common.retry", "Retrying");
  else if (state === "paused") detailedStatus = tr("downloads.status.paused", "Paused");
  else if (state === "completed") detailedStatus = tr("downloads.status.completed", "Completed");
  else if (state === "failed") {
    const code = failureCode(state, task.stage_detail);
    detailedStatus = code ? tr(`errors.failure.${code}.title`, "Failed") : tr("downloads.status.failed", "Failed");
  }
  else if (state === "canceled") detailedStatus = tr("downloads.status.cancelled", "Cancelled");

  return {
    id: task.id,
    name: bestTitle(
      [
        ...(task.display_name ? [{ text: task.display_name, source: "provider" as const }] : []),
        ...extractUrlCandidates(task.source_url),
      ],
      task.display_name || task.source_url
    ),
    url: task.source_url,
    provider: task.provider,
    // The backend records the resolved item's actual containing directory;
    // use it for UI actions while retaining the task root as a fallback.
    extractedDirectory,
    destination: extractedDirectory || task.folder_path || task.destination,
    size: mb(task.size),
    downloaded: task.size ? Math.min(mb(task.completed_bytes), mb(task.size)) : mb(task.completed_bytes),
    speed: stopped ? 0 : mb(task.speed_bytes_per_second),
    eta: etaLabel(stopped ? null : task.eta_seconds),
    status,
    type: extension(task),
    category: task.category ?? null,
    added: displayTime(task.started_at || task.telemetry_updated_at),
    speedHistory: speedHistory.map(mb),
    speedBands,
    selected: false,
    acceptRanges: task.accept_ranges ?? null,
    rawState: task.state,
    detailedStatus,
    stage: task.stage || undefined,
    stageDetail: waiting && !phase ? { ...task.stage_detail, transfer_phase: "waiting_slot" } : task.stage_detail || undefined,
    stageEnteredAt: task.stage_entered_at ?? undefined,
    error: task.error,
    pausedReason: task.paused_reason,
    waitCode: state === "queued" ? task.queue_wait?.code : undefined,
    waitUntil: state === "queued" ? task.queue_wait?.until : undefined,
    user_action: task.user_action,
    user_challenge: task.user_challenge,
    packageKey: task.package_key ?? null,
    ...taskCollectionMeta(task),
    packagePartNumber: task.package_part_number ?? null,
    packagePartCount: task.package_part_count ?? null,
    selectedItemIds: task.selected_item_ids ?? null,
  };
}

export function tasksToFigmaDownloads(
  tasks: Task[],
  history: Record<string, number[]> = {},
  legacy = new Map<string, string>(),
  bands: Record<string, import("./types").SpeedBandKind[]> = {}
): DownloadWithHistory[] {
  const folders = extractionFolders(tasks, legacy);
  return tasks.map((task) => taskToFigmaDownload(task, history[task.id] || [], folders.get(task.id), bands[task.id]));
}

export function tasksToFigmaHistory(tasks: Task[], legacy = new Map<string, string>()) {
  const folders = extractionFolders(tasks, legacy);
  return tasks
    .filter((task) => ["completed", "failed", "canceled"].includes(task.state))
    .map((task) => {
      const finishedAt = task.finished_at || task.telemetry_updated_at || null;
      const durationSeconds = finishedAt && task.started_at && finishedAt >= task.started_at
        ? finishedAt - task.started_at
        : null;
      return {
        id: task.id,
        name: task.display_name || task.source_url,
        size: mb(task.size),
        status: task.state === "completed" ? "completed" as const : task.state === "canceled" ? "cancelled" as const : "failed" as const,
        date: displayTime(finishedAt || task.started_at),
        duration: durationSeconds === null ? "—" : etaLabel(durationSeconds),
        finishedAt,
        durationSeconds,
        error: task.error || null,
        type: extension(task),
        category: task.category ?? null,
        extractedDirectory: folders.get(task.id),
        savedTo: folders.get(task.id) || task.folder_path || task.destination || "—",
        destination: task.folder_path || task.destination || undefined,
        packageKey: task.package_key ?? null,
        ...taskCollectionMeta(task),
        packagePartNumber: task.package_part_number ?? null,
        url: task.source_url,
        provider: task.provider,
      };
    });
}

export function settingsToFigma(settings: UiSettings, destination: string): Record<string, unknown> {
  return {
    ...settings.general,
    ...(settings.media || {}),
    ...settings.network,
    ...settings.appearance,
    ...settings.notifications,
    ...settings.captcha,
    ...settings.routes,
    savePath: destination,
  };
}

export function linkGrabberCount(entries: LinkGrabberEntry[]): number {
  return entries.filter((entry) => entry.state !== "ignored").length;
}

/**
 * Derives the effective destination path for a new download, automatically
 * nesting multi-part archives inside a dedicated package folder.
 */
export function resolveDestinationWithPackage(
  baseDestination: string,
  url: string,
  displayName?: string,
  createSubfolder = true
): string {
  if (!createSubfolder) return baseDestination;
  const target = displayName || url;
  const folder = getMultiPartFolder(target);
  if (!folder) return baseDestination;
  const cleanBase = baseDestination.replace(/[/\\]+$/, "");
  // Maintain platform-friendly path formatting
  const sep = cleanBase.includes("\\") ? "\\" : "/";
  // Idempotent: the modal may already have appended the package folder; never
  // nest it twice (…\<Pkg>\<Pkg>\).
  if (cleanBase.toLowerCase().endsWith(`${sep}${folder}`.toLowerCase())) return cleanBase;
  return `${cleanBase}${sep}${folder}`;
}

