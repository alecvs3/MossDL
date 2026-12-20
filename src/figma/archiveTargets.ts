import { stoppedExtraction, type DownloadWithHistory } from "./types.ts";

export type ArchiveTarget = {
  jobId: string;
  taskId: string;
  name: string;
  password: "required" | "wrong" | null;
};

export function archiveTarget(task: DownloadWithHistory): ArchiveTarget | null {
  const stopped = stoppedExtraction(task);
  if (!stopped) return null;
  const reason = task.stageDetail?.recovery_reason;
  // Previously persisted stages only carry the worker's error text.
  const wrong = reason === "wrong_password" || stopped.error === "archive password is incorrect";
  const required = reason === "password_required" || stopped.error === "archive password is required";
  return {
    jobId: stopped.jobId, taskId: task.id, name: task.name,
    password: !stopped.needsUser ? null : wrong ? "wrong" : required ? "required" : null,
  };
}

/** Resolve a selected sibling to the package owner without expanding ordinary download actions. */
export function archiveTargets(selected: DownloadWithHistory[], all = selected): ArchiveTarget[] {
  const packages = new Set(selected.map(d => d.packageKey).filter(Boolean));
  const jobs = new Map<string, ArchiveTarget>();
  for (const d of [...selected, ...all.filter(d => d.packageKey && packages.has(d.packageKey))]) {
    const target = archiveTarget(d);
    if (target) jobs.set(target.jobId, target);
  }
  return [...jobs.values()];
}
