// Closing the window of a captured link: what is dismissed, and what must stay.
import assert from "node:assert/strict";
import test from "node:test";
import type { CaptureBatch } from "../src/api.ts";
import { closeCapture } from "../src/figma/captureIntake.ts";

const batch = (id: string, urls: string[], state = "pending") =>
  ({ batch_id: id, state, candidates: urls.map((url) => ({ url })) }) as unknown as CaptureBatch;
const target = { url: "https://v.test/a", batchId: "now" };

test("cancelling dismisses the capture and older copies of the same link", () => {
  const batches = [batch("now", [target.url]), batch("old", [target.url]), batch("other", ["https://v.test/b"])];
  assert.deepEqual(closeCapture(batches, target, false), { hide: ["now", "old"], dismiss: ["now", "old"] });
});

test("a capture that was downloaded is not dismissed, so Explore still shows it as imported", () => {
  const batches = [batch("now", [target.url]), batch("old", [target.url])];
  assert.deepEqual(closeCapture(batches, target, true), { hide: ["now", "old"], dismiss: ["old"] });
});

test("a capture the engine already settled is left alone", () => {
  for (const state of ["imported", "duplicate"]) {
    assert.deepEqual(closeCapture([batch("now", [target.url], state)], target, false).dismiss, []);
  }
});

test("cancelling one link of several keeps the capture", () => {
  assert.deepEqual(closeCapture([batch("now", [target.url, "https://v.test/b"])], target, false), { hide: [], dismiss: [] });
});
