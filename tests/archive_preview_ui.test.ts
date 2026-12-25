import { test } from "node:test";
import assert from "node:assert/strict";
import { archiveName, archiveParts, isLonePart, previewTasks } from "../src/figma/archivePreview.ts";
import { exploreArchive } from "../src/figma/pages/explore/explorePreview.ts";
import type { ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import type { DownloadWithHistory } from "../src/figma/types.ts";

const parts = (...names: string[]) => archiveParts(names, (n) => archiveName(n));

test("finds the archive name in a label or an address", () => {
  assert.equal(archiveName("Download", undefined, "https://x.test/f/My%20App.7z?k=1"), "My App.7z");
  assert.equal(archiveName("Download", "https://x.test/setup.exe"), undefined);
});

test("puts the parts of one archive in reading order and refuses a mixture", () => {
  assert.deepEqual(parts("a.part10.rar", "a.part2.rar", "a.part1.rar"), ["a.part1.rar", "a.part2.rar", "a.part10.rar"]);
  assert.deepEqual(parts("a.r00", "a.rar", "a.r01"), ["a.rar", "a.r00", "a.r01"]);
  assert.deepEqual(parts("a.zip", "a.z02", "a.z01"), ["a.z01", "a.z02", "a.zip"]);
  assert.equal(parts("a.zip", "b.zip"), null);
  assert.equal(parts("a.part1.rar", "notes.txt"), null);
  assert.equal(parts("a.zip", "a.rar"), null);
  assert.ok(isLonePart("a.part1.rar", 1) && !isLonePart("a.part1.rar", 2) && !isLonePart("a.rar", 1));
});

const task = (id: string, name: string, extra = {}) => ({ id, name, ...extra }) as unknown as DownloadWithHistory;

test("one part of a download brings the rest of its package", () => {
  const all = [task("2", "a.part2.rar", { packageKey: "k" }), task("1", "a.part1.rar", { packageKey: "k" }), task("9", "a.part1.rar", { packageKey: "other" })];
  assert.deepEqual(previewTasks([all[0]], all)?.map((d) => d.id), ["1", "2"]);
  assert.deepEqual(previewTasks([task("z", "z.zip")])?.map((d) => d.id), ["z"]);
  assert.equal(previewTasks([task("v", "movie.mp4")]), null);
  assert.equal(previewTasks([task("z", "z.zip", { extractedDirectory: "C:/z" })]), null);
});

test("Explore gathers parts from the same host only", () => {
  const file = (id: string, label: string, host: string) => ({ id, type: "file", label, host, url: `https://${host}/${id}`, children: [], origin: { kind: "none" } }) as ExploreNode;
  const tree = [file("b", "a.part2.rar", "one.test"), file("a", "a.part1.rar", "one.test"), file("m", "a.part1.rar", "two.test"), file("t", "x.txt", "one.test")];
  assert.deepEqual(exploreArchive([tree[0]], tree)?.map((n) => n.id), ["a", "b"]);
  assert.equal(exploreArchive([tree[3]], tree), null);
  assert.equal(exploreArchive([tree[0], tree[3]], tree), null);
});
