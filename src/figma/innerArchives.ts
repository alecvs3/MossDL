import type { DownloadWithHistory } from "./types.ts";

/** How many archives the finished extraction left packed, as the engine counted them. */
export function innerArchiveCount(task: Pick<DownloadWithHistory, "status" | "stage" | "stageDetail">): number {
  if (task.status !== "completed" || task.stage !== "completed") return 0;
  const count = task.stageDetail?.inner_archives;
  return typeof count === "number" && count > 0 ? count : 0;
}

export const innerArchiveOwner = <T extends Pick<DownloadWithHistory, "status" | "stage" | "stageDetail">>(tasks: T[]): T | undefined =>
  tasks.find((task) => innerArchiveCount(task) > 0);

export const innerArchiveLabel = (count: number): string => (count === 1 ? "Archive inside…" : `${count} archives inside…`);

/** The menu entry. Extractions finished before the engine counted inner archives can still be checked. */
export function innerArchiveEntry(tasks: DownloadWithHistory[]): { task: DownloadWithHistory; label: string } | null {
  const counted = innerArchiveOwner(tasks);
  if (counted) return { task: counted, label: innerArchiveLabel(innerArchiveCount(counted)) };
  const older = tasks.find((task) => task.extractedDirectory && task.stageDetail?.inner_archives === undefined);
  return older ? { task: older, label: "Check for archives inside…" } : null;
}
