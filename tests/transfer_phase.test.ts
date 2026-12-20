import assert from "node:assert/strict";
import test from "node:test";
import { taskToFigmaDownload } from "../src/figma/liveAdapters.ts";
import { isGenuinelyDownloading, isTransferRunning, packageStageCarrier } from "../src/figma/types.ts";
import type { Task } from "../src/api.ts";

function row(phase: string, reason?: string) {
  return taskToFigmaDownload({
    id: phase, source_url: "https://example.test/file", state: "downloading",
    stage: "downloading", stage_detail: { transfer_phase: phase, wait_reason: reason },
  } as Task);
}

test("queued and connecting children remain pausable without implying byte flow", () => {
  const waiting = row("waiting_slot", "provider");
  const connecting = row("connecting");
  const moving = row("transferring");
  assert.equal(waiting.detailedStatus, "Waiting for provider");
  assert.equal(connecting.detailedStatus, "Connecting");
  for (const d of [waiting, connecting]) {
    assert.equal(isTransferRunning(d), true);
    assert.equal(isGenuinelyDownloading(d), false);
  }
  assert.equal(isGenuinelyDownloading(moving), true);
  assert.equal(packageStageCarrier([waiting, moving]), moving);
  assert.equal(packageStageCarrier([waiting]), waiting);
});
