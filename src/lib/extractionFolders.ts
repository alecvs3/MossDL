import type { ArchiveJob, Task } from "../api";

export function finishedExtraction(task: Task): boolean {
  const detail = task.stage_detail;
  return task.state === "completed" && detail?.source === "archive" && detail.operation === "extract"
    && (task.stage === "completed" || detail.event === "ArchiveCompleted");
}

/** Older task snapshots discarded the output path after cleanup. Only trust committed jobs. */
export function completedOutputs(jobs: ArchiveJob[]): Map<string, string> {
  const latest = new Map<string, ArchiveJob>();
  for (const job of jobs) {
    if (job.state === "completed" && job.operation === "extract" && job.output_directory &&
        (!latest.has(job.task_id) || latest.get(job.task_id)!.updated_at < job.updated_at)) {
      latest.set(job.task_id, job);
    }
  }
  return new Map([...latest].map(([id, job]) => [id, job.output_directory]));
}

export function extractionFolders(tasks: Task[], legacy: ReadonlyMap<string, string>): Map<string, string> {
  const byId = new Map<string, string>();
  const byPackage = new Map<string, string | null>();
  for (const task of tasks) {
    if (finishedExtraction(task)) {
      const output = task.stage_detail?.output_directory;
      const dir = typeof output === "string" && output ? output : legacy.get(task.id);
      if (dir) {
        byId.set(task.id, dir);
        if (task.package_key && task.package_part_number != null) {
          const old = byPackage.get(task.package_key);
          byPackage.set(task.package_key, old === undefined || old === dir ? dir : null);
        }
      }
    }
  }
  if (byPackage.size) {
    for (const task of tasks) {
      const dir = task.package_key && byPackage.get(task.package_key);
      if (dir && task.package_part_number != null && task.state === "completed") byId.set(task.id, dir);
    }
  }
  return byId;
}
