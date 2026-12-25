import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { linksToName, newLinks, pagesOf, readFileDetails, writeFileDetails } from "../src/figma/pages/explore/exploreFileDetails.ts";
import { buildTree, walk, type CrawlRecord, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { applySearch, checkState, facetCounts, initialView, selectedFiles, setChecked, visibleRows } from "../src/figma/pages/explore/exploreView.ts";

const VIKING = "https://viking.test/f/abc123";
const el = (id: string, target_url: string, o: Record<string, unknown> = {}) => ({
  id, tag: "a", text: id, target_url, host: new URL(target_url).hostname, score: 80, category: "high_utility", is_shortlink: false, followable: true, file_kind: "archives", ...o,
});
const crawl = (startedAt = 100) => ({
  id: "x1", url: "https://under.test/game", loading: false, headless: false, startedAt,
  response: { url: "https://under.test/game", title: "Game", total_elements: 4, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements: [
    el("ViKiNG", VIKING),
    el("cover", "https://under.test/cover.png", { file_kind: "pictures" }),
    el("part", "https://parts.test/Game.part1.rar", { is_multipart: true, multipart_base: "Game", multipart_part: 1 }),
    el("Share", "https://social.test/share", { category: "secondary", score: 0, file_kind: "other" }),
  ] },
}) as unknown as CrawlRecord;
const build = (fileDetails?: ExploreData["fileDetails"], c = crawl()) =>
  buildTree({ crawls: [c], entries: [], resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], fileDetails } as unknown as ExploreData);
const find = (tree: ExploreNode[], id: string) => { let hit: ExploreNode | undefined; walk(tree, (n) => { if (n.id === id) hit = n; }); return hit; };
const named = { [VIKING]: { name: "Star-Kart.rar", size: 633455247, files: 1, kind: "archives" } };

test("until a plugin names it, the row keeps the link's text and says so", () => {
  const row = find(build(), "m:x1:ViKiNG")!;
  assert.equal(row.type, "file");
  assert.equal(row.label, "ViKiNG");
  assert.equal(row.linkText, true);
});

test("a named link keeps its text and host, and opens to the file with name, type and size", () => {
  const tree = build(named);
  const row = find(tree, "m:x1:ViKiNG")!;
  assert.deepEqual([row.type, row.label, row.host], ["link", "ViKiNG", "viking.test"]);
  const file = row.children[0];
  assert.deepEqual([file.type, file.label, file.size, file.kind, file.ext, file.url], ["file", "Star-Kart.rar", 633455247, "archives", "rar", VIKING]);
  assert.ok(!file.linkText);
  assert.ok(visibleRows(tree, initialView).some((r) => r.node.id === file.id), "shown without another click");
  assert.equal(facetCounts(tree, initialView).hosts["viking.test"], 1, "one file, counted once");
  assert.equal(applySearch(tree, { ...initialView, hosts: ["viking.test"] }).shown!.size, 1);
});

test("a middling link stays among the detected downloads once its file is named", () => {
  const c = crawl();
  Object.assign(c.response!.elements[0], { score: 65, category: "candidate" });
  const groupOf = (tree: ExploreNode[]) => {
    let label = "";
    walk(tree, (n) => { if (n.type === "group" && n.children.some((k) => k.id === "m:x1:ViKiNG")) label = n.label; });
    return label;
  };
  assert.ok(groupOf(build(undefined, c)));
  assert.equal(groupOf(build(named, c)), groupOf(build(undefined, c)));
});

test("the engine's score for a confirmed file is shown, on the page it was given for", () => {
  const c = crawl();
  Object.assign(c.response!.elements[0], { score: 50, category: "secondary" });
  const scored = (page: string) => ({ [VIKING]: { ...named[VIKING], scores: { [page]: 97 } } });
  const row = (page: string) => find(build(scored(page), c), "m:x1:ViKiNG")!;
  assert.deepEqual([row(c.url).match, row(c.url).children[0].match, row(c.url).low], [97, 97, undefined]);
  assert.equal(row("https://under.test/another").match, 50);
  assert.deepEqual(pagesOf([VIKING], build(), [crawl()]), { "https://under.test/game": { title: "Game", urls: [VIKING] } });
});

test("a row checked before its name arrived stays checked, and can be unchecked", () => {
  const tree = build(named);
  const selected = new Set(["m:x1:ViKiNG"]);
  assert.deepEqual(selectedFiles(tree, selected, initialView).map((n) => n.label), ["Star-Kart.rar"]);
  const file = find(tree, "m:x1:ViKiNG/file")!;
  assert.equal(checkState(file, selected, initialView), "on");
  assert.equal(selectedFiles(tree, setChecked(selected, [file], false, initialView), initialView).length, 0);
});

test("only the links Explore puts forward are looked up, once per exploration", () => {
  const tree = build();
  assert.deepEqual([...linksToName(tree).get("x1")!], [VIKING]);
  const asked = new Set<string>();
  assert.deepEqual(newLinks(tree, [crawl()], 50, asked), [VIKING]);
  assert.deepEqual(newLinks(tree, [crawl()], 50, asked), []);
  assert.deepEqual(newLinks(tree, [crawl(200)], 50, asked), [VIKING], "exploring again asks again");
  assert.deepEqual(newLinks(tree, [crawl()], 150, new Set()), [], "a page restored at launch asks for nothing");
});

test("names survive a restart, and damaged storage is ignored", () => {
  const kept = new Map<string, string>();
  const storage = { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v), removeItem: (k: string) => void kept.delete(k) };
  assert.equal(writeFileDetails(named, storage), true);
  assert.deepEqual(readFileDetails(storage), named);
  kept.set([...kept.keys()][0], '{"a":{"name":5}}');
  assert.deepEqual(readFileDetails(storage), {});
  kept.set([...kept.keys()][0], "{");
  assert.deepEqual(readFileDetails(storage), {});
});

test("link text is sent as link text all the way to the engine", () => {
  const read = (p: string) => readFileSync(new URL(`../src/${p}`, import.meta.url), "utf8");
  assert.match(read("figma/pages/explore/useExploreDownload.ts"), /f\.linkText[^\n]*\{\s*archiveOptions\.nameIsLinkText = true/);
  assert.match(read("App.tsx"), /nameIsLinkText: archiveOptions\?\.nameIsLinkText/);
  assert.match(read("api.ts"), /nameIsLinkText \? \{ name_source: "link" \}/);
  assert.match(read("App.tsx"), /"mossdl:explore-file-details"/);
});
