import type { DownloadWithHistory } from "../figma/types";

export function findNonResumableAtRisk(tasks: DownloadWithHistory[]): DownloadWithHistory[] {
  return tasks.filter(
    (d) => d.status === "downloading" && d.acceptRanges === false && d.downloaded > 0
  );
}
