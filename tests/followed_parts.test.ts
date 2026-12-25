import assert from "node:assert/strict";
import { buildTree, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { filesUnder, followablesUnder, initialView, isOpen } from "../src/figma/pages/explore/exploreView.ts";

const button = { id: "b", tag: "button", text: "Get it", target_url: "https://news.test/release#get", host: "news.test", score: 80,
  category: "high_utility", is_shortlink: false, found_on: "https://news.test/release" };
const part = (n: number, o: Record<string, unknown> = {}) => ({ id: `part:${n}`, tag: "a", text: `Moss.part${n}.rar`, target_url: `https://files.test/${n}`,
  host: "files.test", score: 0, category: "candidate", is_shortlink: false, filename_hint: `Moss.part${n}.rar`, file_kind: "archives", size_hint: "1.0 GB",
  is_multipart: true, multipart_part: n, multipart_total: 2, multipart_base: "Moss", package_name: "Moss", mirror_host: "files.test", ...o });
const row = (found: Record<string, unknown>): ExploreNode => {
  const tree = buildTree({
    crawls: [{ id: "c1", url: "https://news.test/release", loading: false, headless: false, startedAt: 1,
      response: { url: "https://news.test/release", title: "", total_elements: 1, elements: [button] } }],
    resolutions: { "m:c1:b": { final_url: "https://files.test/1", hops: [], ...found } },
    resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  } as unknown as ExploreData);
  const find = (nodes: ExploreNode[]): ExploreNode | undefined => nodes.flatMap((n) => (n.id === "m:c1:b" ? [n] : find(n.children) ?? []))[0];
  return find(tree)!;
};

{ // the parts of one file: one folder, one download for all of them
  const n = row({ parts: [part(1), part(2)] });
  assert.deepEqual(n.children.map((c) => [c.type, c.label, c.sub]), [["folder", "Moss", "2 parts"]]);
  assert.ok(isOpen(n, initialView));
  const files = filesUnder(n, initialView);
  assert.deepEqual(files.map((f) => [f.label, f.url, f.sizeText]), [["Moss.part1.rar", "https://files.test/1", "1.0 GB"], ["Moss.part2.rar", "https://files.test/2", "1.0 GB"]]);
  assert.ok(files.every((f) => f.origin.kind === "matrix" && f.origin.element.is_multipart && f.origin.element.found_on === "https://news.test/release"));
}
{ // anything else: a row each, and one without a name can be followed
  const single = { is_multipart: false, package_name: "" };
  const n = row({ parts: [part(1, single), part(3, { ...single, filename_hint: "" })] });
  assert.deepEqual(n.children.map((c) => [c.type, c.label]), [["file", "Moss.part1.rar"], ["link", "files.test/3"]]);
  assert.equal(followablesUnder(n, initialView).length, 1);
}
{ // one link stays as it was
  const n = row({});
  assert.deepEqual(n.children.map((c) => c.id), ["m:c1:b/final"]);
  assert.equal(n.tag?.text, "0 steps");
}
console.log("followed_parts: ok");
