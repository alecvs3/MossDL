import assert from "node:assert/strict";
import test from "node:test";
import { splitMiddleEllipsis } from "../src/lib/format.ts";
import { findNonResumableAtRisk } from "../src/lib/pauseGuard.ts";
import type { DownloadWithHistory } from "../src/figma/types.ts";

test("splitMiddleEllipsis preserves multi-part archive suffixes", () => {
  const split = splitMiddleEllipsis("Very.Long.Release.Title.2026.Remastered.part85.rar");
  assert.ok(split, "expected middle split for long multi-part filename");
  const [prefix, suffix] = split;
  assert.equal(prefix + suffix, "Very.Long.Release.Title.2026.Remastered.part85.rar");
  assert.ok(suffix.endsWith(".part85.rar"), `expected .part85.rar in suffix, got ${suffix}`);
});

test("splitMiddleEllipsis returns null for short names", () => {
  assert.equal(splitMiddleEllipsis("short.zip"), null);
});

test("findNonResumableAtRisk flags only active non-resumable downloads with progress", () => {
  const mk = (overrides: Partial<DownloadWithHistory>): DownloadWithHistory => ({
    id: "1",
    name: "file.iso",
    url: "https://example.com/file.iso",
    size: 1000,
    downloaded: 500,
    speed: 10,
    eta: "50s",
    status: "downloading",
    type: "ISO",
    added: "now",
    speedHistory: [10],
    selected: false,
    acceptRanges: false,
    ...overrides,
  });

  const tasks = [
    mk({ id: "at-risk", status: "downloading", acceptRanges: false, downloaded: 250 }),
    mk({ id: "resumable", status: "downloading", acceptRanges: true, downloaded: 250 }),
    mk({ id: "unknown-ranges", status: "downloading", acceptRanges: null, downloaded: 250 }),
    mk({ id: "zero-bytes", status: "downloading", acceptRanges: false, downloaded: 0 }),
    mk({ id: "already-paused", status: "paused", acceptRanges: false, downloaded: 250 }),
  ];

  const flagged = findNonResumableAtRisk(tasks);
  assert.deepEqual(
    flagged.map((t) => t.id),
    ["at-risk"]
  );
});
