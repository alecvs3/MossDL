import { test } from "node:test";
import assert from "node:assert/strict";
import { innerArchiveCount, innerArchiveEntry, innerArchiveOwner } from "../src/figma/innerArchives.ts";
import type { DownloadWithHistory } from "../src/figma/types.ts";

const row = (id: string, extra: Record<string, unknown> = {}) =>
  ({ id, name: id, status: "completed", stage: "completed", ...extra }) as unknown as DownloadWithHistory;
const packed = row("part1", { stageDetail: { inner_archives: 2 }, extractedDirectory: "C:/x" });
const label = (...tasks: DownloadWithHistory[]) => innerArchiveEntry(tasks)?.label;

test("only a finished extraction with archives left is flagged", () => {
  assert.equal(innerArchiveCount(packed), 2);
  assert.equal(innerArchiveCount(row("a", { stageDetail: { inner_archives: 0 } })), 0);
  assert.equal(innerArchiveCount(row("a", { stage: "unraring_extracting", stageDetail: { inner_archives: 2 } })), 0);
  assert.equal(innerArchiveOwner([row("part2"), packed])?.id, "part1");
});

test("the menu offers them for one download, a package and older extractions", () => {
  assert.equal(label(packed), "2 archives inside…");
  assert.equal(label(row("part2"), packed), "2 archives inside…");
  assert.equal(label(row("old", { extractedDirectory: "C:/x" })), "Check for archives inside…");
  assert.equal(label(row("none", { extractedDirectory: "C:/x", stageDetail: { inner_archives: 0 } })), undefined);
  assert.equal(label(row("plain")), undefined);
});
