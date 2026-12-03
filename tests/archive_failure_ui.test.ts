// A failed or blocked extraction must read as stopped, with its reason, and offer
// a retry. Observed live: a package whose extraction failed in 0.6 s (not enough
// space) showed "Extracting" for 3.5 hours.
import assert from "node:assert/strict";
import test from "node:test";
import type { EventEnvelope, Task } from "../src/api.ts";
import { applyEngineEvents } from "../src/lib/engineEvents.ts";
import { taskToFigmaDownload } from "../src/figma/liveAdapters.ts";
import { aggregatePackageStatus, downloadBucket, packageStageCarrier, stoppedExtraction } from "../src/figma/types.ts";

const NO_SPACE = "not enough free space to extract: the archive unpacks to 43.9 GB, which needs 54.9 GB free";

const part = (id: string, overrides: Partial<Task> = {}): Task =>
  ({
    id,
    source_url: `https://datanodes.to/${id}/Game.${id}.rar`,
    destination: "N:\\dl's\\Game",
    display_name: `Game.${id}.rar`,
    completed_bytes: 10,
    size: 10,
    state: "completed",
    stage: "completed",
    stage_detail: {},
    ...overrides,
  }) as Task;

const archiveEvent = (id: number, eventType: string, payload: Record<string, unknown>): EventEnvelope =>
  ({ id, event_id: String(id), event_type: eventType, task_id: "part01", payload }) as EventEnvelope;

test("a failed extraction leaves Extracting with its reason and job id", () => {
  const extracting = part("part01", { stage: "unraring_extracting", stage_detail: { source: "archive" } });
  const [failed] = applyEngineEvents([extracting], [
    archiveEvent(1, "ArchiveFailed", { job_id: "job-1", state: "failed", operation: "extract", error: NO_SPACE }),
  ]);
  assert.equal(failed.stage, "archive_failed");
  const row = taskToFigmaDownload(failed);
  assert.match(row.detailedStatus ?? "", /^Extraction failed: not enough free space/);
  assert.deepEqual(stoppedExtraction(row), { jobId: "job-1", error: NO_SPACE, needsUser: false });
  assert.equal(downloadBucket(row), "failed", "a failed extraction is not a finished download");

  // Retrying sends it back into the archive stages, which outrank nothing here.
  const [retried] = applyEngineEvents([failed], [archiveEvent(2, "ArchiveQueued", { job_id: "job-1", state: "queued" })]);
  assert.equal(retried.stage, "unraring_pending");
});

test("an extraction reports how much it has written", () => {
  const row = taskToFigmaDownload(part("part01", {
    stage: "unraring_extracting",
    stage_detail: { source: "archive", operation: "extract", progress_bytes: 12 * 1024 ** 3 },
  }));
  assert.equal(row.detailedStatus, "Extracting (12.0 GB so far)");
});

// The menu offers Retry extraction / Extract to another folder exactly when
// `stoppedExtraction` finds a job (downloadMenu.ts); its icon imports keep it
// out of this Node-run test.
test("the package shows the stopped extraction", () => {
  const rows = [
    taskToFigmaDownload(part("part01", {
      stage: "archive_failed",
      stage_detail: { source: "archive", job_id: "job-1", error: NO_SPACE },
    })),
    taskToFigmaDownload(part("part02")),
  ];
  assert.equal(aggregatePackageStatus(rows), "error");
  assert.equal(packageStageCarrier(rows)?.id, "part01");
  assert.equal(stoppedExtraction(rows[1]), null, "only the job's owner carries it");

  const blocked = [taskToFigmaDownload(part("part01", {
    stage: "archive_needs_user",
    stage_detail: { source: "archive", job_id: "job-1", error: "archive password is required" },
  }))];
  assert.equal(aggregatePackageStatus(blocked), "needs_user");
  assert.equal(downloadBucket(blocked[0]), "waiting");

  const finished = [taskToFigmaDownload(part("part01")), taskToFigmaDownload(part("part02"))];
  assert.equal(aggregatePackageStatus(finished), "completed");
});
