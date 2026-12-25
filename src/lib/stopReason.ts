// Why a download is standing still, read from the engine's own state, action
// and message. Rows, packages, menus and the details panel all ask here.
import type { Download } from "../figma/types";
import { isHttpUrl } from "./httpUrl.ts";
import { tr } from "./i18nBridge.ts";

type Stopped = Pick<Download, "status"> & Partial<Pick<Download, "stage" | "error" | "pausedReason" | "user_action" | "user_challenge" | "url">>;

export type NeedsUserKind = "captcha" | "browser" | "password" | "login" | "quota" | "disk" | "conflict" | "other";

/** Engine `user_action` codes (NeedsUser in engine/ and plugins/). Unlisted ones are "other". */
const KINDS: Record<string, NeedsUserKind> = {
  captcha: "captcha", turnstile: "captcha", hcaptcha: "captcha", recaptcha: "captcha",
  browser_handoff: "browser",
  password: "password", archive_password: "password",
  login: "login", account: "login", session_required: "login",
  quota: "quota",
  disk_space: "disk",
  destination_conflict: "conflict",
};

export function needsUserKind(d: Pick<Stopped, "user_action" | "user_challenge">): NeedsUserKind {
  const known = d.user_action ? KINDS[d.user_action] : undefined;
  if (known) return known;
  const challenge = d.user_challenge;
  return challenge?.id || challenge?.challenge_id || challenge?.captcha_type ? "captcha" : "other";
}

/** Stages only a running solver or site timer moves a task into. */
export const SOLVER_STAGES = ["hoster_wait_timer", "captcha_solving", "captcha_verifying"];

/** The engine keeps a task in `needs_user` while a solver works on its CAPTCHA: that is work, not a stop. */
export function isSolving(d: Stopped): boolean {
  if (d.status !== "needs_user") return false;
  const challenge = d.user_challenge;
  // `verifying`: the answer is in and the site is checking it.
  if (challenge?.solver_active === true || challenge?.verifying === true) return true;
  if (challenge?.solver_active === false || challenge?.solver_error) return false;
  const captcha = !d.user_action || needsUserKind(d) === "captcha";
  return captcha && !!d.stage && SOLVER_STAGES.includes(d.stage);
}

/** Nothing happens to this download until the user does something. */
export function isWaitingForUser(d: Stopped): boolean {
  return d.status === "needs_user" && !isSolving(d);
}

/** Short badge text for a task that waits for the user. */
export function needsUserLabel(d: Pick<Stopped, "user_action" | "user_challenge">): string {
  switch (needsUserKind(d)) {
    case "captcha": return tr("downloads.status.captcha", "Captcha required");
    case "login": return tr("errors.failure.login.title", "Sign-in needed");
    case "quota": return tr("shellExt.downloadQuotaReached", "Download Quota Reached");
    case "disk": return tr("errors.failure.disk.title", "Disk full");
    case "conflict": return tr("errors.failure.folder.title", "Can't save to the folder");
    default: return tr("downloads.status.needsYou", "Needs you");
  }
}

/** The page to continue on, when opening it in the browser is what helps. */
export function browserPage(d: Stopped): string | null {
  if (!isWaitingForUser(d) || !["browser", "password", "login"].includes(needsUserKind(d))) return null;
  const candidates = [d.user_challenge?.url, d.user_challenge?.page_url, d.url];
  return candidates.find((url): url is string => typeof url === "string" && isHttpUrl(url)) ?? null;
}

/** The web page a download's link turned out to be, when Explore can find what is on it. */
export function explorablePage(d: Stopped): string | null {
  // A CAPTCHA stop keeps what the host said about the page under `params`.
  const params = d.user_challenge?.params as Record<string, unknown> | null | undefined;
  const shown = params?.can_show_page === true ? params : d.user_challenge;
  const url = shown?.can_show_page === true && isWaitingForUser(d) ? shown.url : null;
  return typeof url === "string" && isHttpUrl(url) ? url : null;
}

/** Reasons that only repeat that the user pressed Pause. */
const PLAIN_PAUSE = /^paused by (user|global control)$/i;

/** The engine's reason while downloads wait for the VPN (engine/vpn_guard.py, direct_route.rs). */
const VPN_OFF = /^(.+) is off\. Reconnect it, then press Resume$/;

function pauseText(reason?: string | null): string {
  if (!reason || PLAIN_PAUSE.test(reason.trim())) return "";
  const vpn = VPN_OFF.exec(reason)?.[1];
  if (vpn) return tr("downloads.status.vpnOff", reason, { vpn });
  if (reason.includes("Paused when MossDL closed")) return tr("downloads.status.pausedOnClose", reason);
  if (reason.includes("Partial file missing on disk")) return tr("downloads.status.partialMissing", reason);
  return reason;
}

/** The engine's reason for a paused or waiting download, or "" when there is nothing to add. */
export function stopReason(d: Stopped): string {
  if (isWaitingForUser(d)) {
    const solverError = d.user_challenge?.solver_error;
    return (typeof solverError === "string" && solverError) || d.error || pauseText(d.pausedReason);
  }
  // The stored pause reason outranks `error`, which is often just "Paused by user".
  if (d.status === "paused") return pauseText(d.pausedReason) || pauseText(d.error);
  return "";
}
