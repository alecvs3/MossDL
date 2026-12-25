import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { isRandomName, splitEnding } from "../src/lib/randomName.ts";
import { buildTree, walk, type CrawlRecord, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { releaseOf } from "../src/figma/pages/explore/releaseNames.ts";

const cases = JSON.parse(readFileSync(new URL("./random_name_cases.json", import.meta.url), "utf8"));
const ID = "0f1e2d3c-4b5a-4678-9abc-def012345678";
const OTHER = "9f86d081-884c-4d65-9a2f-eaa0c55ad015";
const PAGE = "https://relhub.test/star_kart_nsw-grp/";
const el = (id: string, target_url: string, o: Record<string, unknown> = {}) => ({
  id, tag: "a", text: id, target_url, host: new URL(target_url).hostname, score: 80, category: "high_utility", is_shortlink: false, followable: true, file_kind: "archives", ...o,
});
const crawl = (id: string, url: string, title: string, elements: unknown[], o: Record<string, unknown> = {}) => ({
  id, url, loading: false, headless: false, startedAt: 1, ...o,
  response: { url, title, total_elements: 1, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements, ...(o.response as object) },
}) as unknown as CrawlRecord;
/** A release page, the link protector opened from it, and the files that one lists. */
const through = (names: string[]) => [
  crawl("x1", PAGE, "Star_Kart_NSW-GRP &#187; RELHUB.test", [el("e1", "https://crypt.test/c/1", { file_kind: "other" })]),
  crawl("x2", "https://crypt.test/c/1", "Container", names.map((name, i) => el(`f${i}`, `https://drain.test/u/${i}`, { filename_hint: name })), {
    parentId: "m:x1:e1", response: { tier_used: "protector:crypt" },
  }),
];
const files = (crawls: CrawlRecord[]) => {
  const tree = buildTree({ crawls, entries: [], resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [] } as unknown as ExploreData);
  const out: ExploreNode[] = [];
  walk(tree, (n) => { if (n.type === "file") out.push(n); });
  return out;
};

test("the engine and the window agree on which names are random", () => {
  for (const name of cases.random) assert.equal(isRandomName(name), true, name);
  for (const name of cases.real) assert.equal(isRandomName(name), false, name);
  for (const [release, name, wanted] of cases.readable) {
    if (release && isRandomName(name)) assert.equal(release + splitEnding(name).ending, wanted);
  }
});

test("a file with only an id takes the release name of the page two steps back, and keeps the host's name", () => {
  const [file] = files(through([`${ID}.rar`]));
  assert.deepEqual([file.label, file.hostName, file.ext], ["Star_Kart_NSW-GRP.rar", `${ID}.rar`, "rar"]);
});

test("a real name is left alone", () => {
  const [file] = files(through(["Real.Name-GRP.rar"]));
  assert.deepEqual([file.label, file.hostName], ["Real.Name-GRP.rar", undefined]);
});

test("parts share one base and keep the ending that unpacks", () => {
  assert.deepEqual(files(through([`${ID}.part1.rar`, `${ID}.part2.rar`])).map((f) => f.label),
    ["Star_Kart_NSW-GRP.part1.rar", "Star_Kart_NSW-GRP.part2.rar"]);
  assert.deepEqual(files(through([`${ID}.rar`, `${ID}.r00`])).map((f) => f.label).sort(),
    ["Star_Kart_NSW-GRP.r00", "Star_Kart_NSW-GRP.rar"]);
});

test("two sets on one page are never merged into one", () => {
  const labels = files(through([`${ID}.part1.rar`, `${ID}.part2.rar`, `${OTHER}.part1.rar`, `${OTHER}.part2.rar`])).map((f) => f.label);
  assert.equal(new Set(labels).size, 4);
  assert.ok(labels.includes("Star_Kart_NSW-GRP [0f1e2d3c].part2.rar"));
  assert.ok(labels.includes("Star_Kart_NSW-GRP [9f86d081].part2.rar"));
});

test("a page title gives the release without the site or its sales words", () => {
  for (const [title, url, wanted] of [
    ["Star_Kart_NSW-GRP &#187; RELHUB.test", "https://relhub.test/star_kart/", "Star_Kart_NSW-GRP"],
    ["Star Kart VR Free Download (B-01022023 + Multiplayer) » GameRIP", "https://gamerip.test/star-kart-vr/", "Star Kart VR (B-01022023 + Multiplayer)"],
    ["Star Kart Free Download (v2031.4.12.0 + Multiplayer) - GameUnder", "https://gameunder.test/star-kart/", "Star Kart (v2031.4.12.0 + Multiplayer)"],
    ["GameUnder", "https://gameunder.test/x/", ""],
    ["Star Kart", "https://site.test/", ""],
    ["Just a moment...", "https://site.test/x", ""],
  ]) assert.equal(releaseOf(title, url), wanted, title);
});

test("an unnamed link carries its page's release to Downloads", () => {
  const [row] = files([crawl("x1", PAGE, "Star_Kart_NSW-GRP » RELHUB.test", [el("buzz", "https://buzz.test/f/Ab12")])]);
  assert.deepEqual([row.label, row.release, row.linkText], ["buzz", "Star_Kart_NSW-GRP", true]);
  const read = (p: string) => readFileSync(new URL(`../src/${p}`, import.meta.url), "utf8");
  assert.match(read("figma/pages/explore/useExploreDownload.ts"), /archiveOptions\.releaseName = f\.release/);
  assert.match(read("App.tsx"), /releaseName: archiveOptions\?\.releaseName/);
  assert.match(read("api.ts"), /release_name: archiveOptions\.releaseName/);
});
