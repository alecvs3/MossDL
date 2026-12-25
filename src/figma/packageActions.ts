// Which parts a pause, resume or retry acts on. The package header, the
// right-click menu and the selection bar all use these, so they agree.
import { isActiveStage, isArchiveDrivenStage, type Download } from "./types.ts";
import { isWaitingForUser, needsUserKind } from "../lib/stopReason.ts";

type Part = Pick<Download, "status" | "rawState" | "stage" | "stageDetail" | "user_action" | "user_challenge">;

/** Stopped until the user acts. Pausing it would only overwrite the engine's reason; a CAPTCHA can still be paused. */
function isStoppedForUser(t: Pick<Part, "status" | "stage" | "user_action" | "user_challenge">): boolean {
  return isWaitingForUser(t) && needsUserKind(t) !== "captcha";
}

const DONE_OR_STOPPED = new Set(["completed", "error", "cancelled", "paused"]);

/** A part pause applies to: streaming, resolving, in a hoster timer or CAPTCHA, or queued to start. */
export function isPausablePart(t: Part): boolean {
  if (DONE_OR_STOPPED.has(t.status) || isStoppedForUser(t)) return false;
  // Extraction and verification run after the transfer; pausing them is not offered.
  return !isArchiveDrivenStage(t) && t.rawState !== "postprocessing" && t.rawState !== "verifying";
}

// Resolving, preflight and retrying parts project to status "queued", so the
// engine's own state and stage decide whether a part is being worked on.
const WORKING_STATES = new Set(["resolving", "preflight", "retrying", "needs_user", "downloading"]);

/** Work in progress, as opposed to parts that are only waiting their turn. */
export function isRunningPart(t: Part): boolean {
  if (!isPausablePart(t)) return false;
  return t.status !== "queued" || WORKING_STATES.has(t.rawState ?? "") || isActiveStage(t.stage);
}

export function isFailedPart(t: Pick<Download, "status">): boolean {
  return t.status === "error" || t.status === "cancelled";
}

export function isResumablePart(t: Pick<Part, "status" | "stage" | "user_action" | "user_challenge">): boolean {
  return t.status === "paused" || t.status === "queued" || isStoppedForUser(t);
}
