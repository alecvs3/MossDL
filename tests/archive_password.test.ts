import { test } from "node:test";
import assert from "node:assert/strict";
import { archiveTargets, archiveTarget } from "../src/figma/archiveTargets.ts";
import { applyEngineEvents } from "../src/lib/engineEvents.ts";
import type { DownloadWithHistory } from "../src/figma/types.ts";
import type { EventEnvelope, Task } from "../src/api.ts";

function part(id: string, key: string, detail?: Record<string, unknown>) {
  return {
    id, name: id, packageKey: key,
    stage: detail ? "archive_needs_user" : "completed",
    stageDetail: detail,
  } as DownloadWithHistory;
}

test("password prompt recognizes legacy stages and distinguishes wrong passwords", () => {
  const job_id = "j";
  assert.equal(archiveTarget(part("a", "", { job_id, error: "archive password is required" }))?.password, "required");
  assert.equal(archiveTarget(part("a", "", { job_id, recovery_reason: "password_required", error: "archive password is incorrect" }))?.password, "wrong");
  assert.equal(archiveTarget(part("a", "", { job_id, recovery_reason: "low_space" }))?.password, null);
  assert.equal(archiveTarget(part("a", "", { recovery_reason: "password_required" })), null);
});

test("a selected sibling reaches its owner once, with separate prompts for distinct jobs", () => {
  const owner = part("a1", "a", { job_id: "1", recovery_reason: "password_required" });
  const sibling = part("a2", "a");
  const other = part("b1", "b", { job_id: "2", recovery_reason: "wrong_password" });
  const all = [owner, sibling, other];
  assert.deepEqual(archiveTargets([sibling], all).map(t => t.taskId), ["a1"]);
  assert.deepEqual(archiveTargets(all, all).map(t => t.jobId), ["1", "2"]);
  assert.deepEqual(archiveTargets([part("other", "")], all), []);
});

test("archive events deliver the typed reason without propagating credentials", () => {
  const [result] = applyEngineEvents([{ id: "a", stage: "completed" } as Task], [{
    task_id: "a", event_type: "ArchiveNeedsUser",
    payload: { job_id: "j", recovery_reason: "wrong_password", password_ref: "private" },
  } as EventEnvelope]);
  assert.equal(result.stage_detail?.recovery_reason, "wrong_password");
  assert.equal(result.stage_detail?.password_ref, undefined);
});
