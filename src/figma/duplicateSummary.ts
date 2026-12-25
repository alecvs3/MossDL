import type { Task } from "../api";
import { tr } from "../lib/i18nBridge.ts";

export interface KnownDownload { task: Task; again: () => unknown }

const TEXT = {
  waiting: ["shellExt.dupAlready", "Already in Downloads: {{name}}"],
  finished: ["shellExt.dupFinished", "Already downloaded: {{name}}"],
  retried: ["shellExt.dupRetrying", "Trying again: {{name}}"],
} as const;

/** One text for all of them; `path` when it is one finished file; `again` for those that were not started. */
export function summarizeDuplicates(found: KnownDownload[]) {
  const text = (status: keyof typeof TEXT, name: string) => tr(TEXT[status][0], TEXT[status][1], { name });
  const ids = [...new Set(found.map(({ task }) => task.id))];
  const idle = found.filter(({ task }) => task.duplicate?.status !== "retried");
  const again = idle.length ? idle.map((one) => one.again) : undefined;
  if (found.length === 1) {
    const { task } = found[0];
    const { status, path } = task.duplicate!;
    return { message: text(status, task.display_name || task.source_url), path: status === "finished" ? path ?? undefined : undefined, ids, again };
  }
  const retried = found.length - idle.length;
  const message = [idle.length ? text("waiting", String(idle.length)) : "", retried ? text("retried", String(retried)) : ""].filter(Boolean).join(" · ");
  return { message, path: undefined, ids, again };
}
