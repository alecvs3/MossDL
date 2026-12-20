import { test } from "node:test";
import assert from "node:assert/strict";
import type { ArchiveJob, Task, EventEnvelope } from "../src/api.ts";
import { completedOutputs, extractionFolders } from "../src/lib/extractionFolders.ts";
import { applyEngineEvents } from "../src/lib/engineEvents.ts";
import { resolveDownloadFolderPath, resolveDownloadFilePath, canOpenDownloadedFile } from "../src/lib/filePaths.ts";

const archive = {
  id: "owner", state: "completed", stage: "completed", package_key: "rar", package_part_number: 1,
  stage_detail: { source: "archive", operation: "extract", cleanup_deleted_files: 2 },
} as Task;
const dir = "C:\\Downloads\\[example] Game";
const job = {
  task_id: archive.id, state: "completed", operation: "extract", updated_at: 1, output_directory: dir,
} as ArchiveJob;

test("legacy completion resolves its latest committed folder even when the input is gone", () => {
  const legacy = completedOutputs([
    job, { ...job, output_directory: "old", updated_at: 0 },
    { ...job, output_directory: "failed", updated_at: 2, state: "failed" },
    { ...job, output_directory: "unrelated", updated_at: 3, operation: "join_verify" },
  ]);
  const folders = extractionFolders([archive], legacy);
  const row = { name: "source.rar", status: "completed", destination: "C:\\Downloads", extractedDirectory: folders.get(archive.id) };
  assert.equal(resolveDownloadFolderPath(row), dir);
  assert.equal(resolveDownloadFilePath(row), null);
  assert.equal(canOpenDownloadedFile(row), false);
});

test("completed event retains output for archive owner and completed sibling only", () => {
  const [owner] = applyEngineEvents([archive], [{
    task_id: archive.id, event_type: "ArchiveCompleted", payload: { operation: "extract", output_directory: dir },
  } as EventEnvelope]);
  const sibling = { ...archive, id: "part2", package_part_number: 2, stage_detail: {} };
  const jobs = extractionFolders([owner, sibling,
    { ...sibling, id: "different", package_key: "other" },
    { ...sibling, id: "active", state: "downloading" },
    { ...sibling, id: "unrelated", package_part_number: null },
  ], new Map([[archive.id, "obsolete"]]));
  assert.deepEqual([...jobs], [["owner", dir], ["part2", dir]]);
});
