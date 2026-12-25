// Other hosts with the same file, offered when a host stops a download (engine/other_hosts.py decides which).
import type { Download } from "../figma/types";
import { failureCode } from "./failureReason.ts";
import { tr } from "./i18nBridge.ts";
import { detectProvider, providerLabel } from "./providerDetection.ts";
import { isWaitingForUser, needsUserLabel, stopReason } from "./stopReason.ts";

type Stopped = Pick<Download, "status"> & Partial<Pick<Download, "rawState" | "stage" | "stageDetail" | "error" | "pausedReason" | "user_action" | "user_challenge">>;

/** Best first; empty while the app itself works on the check. */
export function otherHosts(d: Stopped): string[] {
  if (!isWaitingForUser(d) && d.rawState !== "failed") return [];
  const hosts = d.user_challenge?.other_hosts;
  return Array.isArray(hosts) ? hosts.filter((host): host is string => typeof host === "string") : [];
}

/** Hosts that every stopped download among these can use. */
export function sharedHosts(tasks: Stopped[]): string[] {
  const [first = [], ...rest] = tasks.map(otherHosts).filter((hosts) => hosts.length);
  return first.filter((host) => rest.every((hosts) => hosts.includes(host)));
}

/** Why the host stopped the download, in words. */
export function hostStopReason(d: Stopped): string {
  if (isWaitingForUser(d)) return stopReason(d) || needsUserLabel(d);
  return failureCode(d.rawState, d.stageDetail) === "login"
    ? tr("errors.failure.login.title", "Sign-in needed")
    : tr("errors.failure.denied.title", "Site refused access");
}

export function hostName(host: string): string {
  const provider = detectProvider(`https://${host}/`);
  return provider === "direct" ? host : providerLabel(provider);
}

type Listed = Pick<Download, "id" | "url" | "name" | "size" | "status" | "selectedItemIds">;
const hostOf = (d: Listed) => (URL.canParse(d.url) ? new URL(d.url).hostname.replace(/^www\./, "") : "");

/** A stopped download with this one's name and exact size from another host. The engine checks again before it joins them. */
export function sameFileElsewhere<T extends Listed>(d: T, downloads: T[]): T | undefined {
  if (d.status === "completed" || !d.size || !hostOf(d) || d.selectedItemIds?.length) return undefined;
  return downloads.find((other) => other.id !== d.id && ["paused", "needs_user", "error"].includes(other.status) && other.size === d.size
    && other.name.toLowerCase() === d.name.toLowerCase() && hostOf(other) !== "" && hostOf(other) !== hostOf(d) && !other.selectedItemIds?.length);
}
