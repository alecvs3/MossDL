import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { clearedIds, liveFacets, viewForAddress, withoutCleared } from "../src/figma/pages/explore/exploreClear.ts";
import { buildTree, type ExploreData } from "../src/figma/pages/explore/exploreModel.ts";
import { applySearch, facetCounts, filesUnder, hiddenBest, initialView, selectedFiles, summarize, visibleRows, type ViewState } from "../src/figma/pages/explore/exploreView.ts";

const el = (id: string, target_url: string, o: Record<string, unknown> = {}) => ({
  id, tag: "a", text: id, target_url, host: new URL(target_url).hostname, score: 80, category: "high_utility", is_shortlink: false, followable: true, ...o,
});
const crawl = (id: string, url: string, elements: unknown[]) => ({
  id, url, loading: false, headless: false, startedAt: Number(id.slice(1)),
  response: { url, title: id, total_elements: elements.length, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements },
});
const entry = (id: string, url: string) => ({ id, url, normalized_url: url, title: url.split("/").pop(), source: "manual", state: "queued", file_kind: "archives", created_at: 1 });
const A = crawl("x1", "https://kryo.test/game", [el("a", "https://dl.kryo.test/a.zip", { file_kind: "archives" }), el("pic", "https://kryo.test/pic.png", { file_kind: "pictures" })]);
const B = crawl("x2", "https://steam.test/game", [
  el("DOWNLOAD HERE", "https://megadb.test/kqwzt"),
  el("shot", "https://steam.test/shot.png", { file_kind: "pictures", category: "secondary", score: 5 }),
]);
const pasted = entry("e1", "https://nitro.test/view/old.zip");
const build = (crawls: unknown[], entries: unknown[] = [pasted]) =>
  buildTree({ crawls, entries, resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [] } as unknown as ExploreData);

/** Explore A with a pasted link present, then B: the other roots are cleared as ExplorePage does it. */
const removed = new Set(clearedIds(build([A])));
const all = build([A, B]);
const tree = withoutCleared(all, removed);
const view = (more: Partial<ViewState> = {}) => applySearch(tree, { ...initialView, removed, ...more });

test("explore A, clear, explore B: only B is listed and counted", () => {
  assert.deepEqual(tree.map((n) => n.id), ["crawl:x2"]);
  // The count itself also skips what lies under a cleared row.
  assert.deepEqual(Object.keys(facetCounts(all, { ...initialView, removed: new Set([...removed, "entries:manual"]) }).hosts).sort(), ["megadb.test", "steam.test"]);
  const counts = facetCounts(tree, view());
  assert.deepEqual(counts.hosts, { "megadb.test": 1, "steam.test": 1 });
  assert.equal(counts.kinds.all, summarize(tree[0], view()).files, "footer and page header agree");
});

test("each host's number is the number of rows picking it leaves", () => {
  const counts = facetCounts(tree, view());
  for (const [host, n] of Object.entries(counts.hosts)) {
    const picked = view({ hosts: [host] });
    assert.equal(visibleRows(tree, picked).filter((r) => picked.shown!.has(r.node.id)).length, n, host);
  }
});

test("share buttons and menu links do not add hosts; files and promising links do", () => {
  const weak = { category: "secondary", score: 0 };
  const page = build([crawl("x3", "https://under.test/game", [
    el("ViKiNG", "https://viking.test/f/abc"),
    el("Share", "https://social.test/sharer.php?u=x", weak),
    el("Menu", "https://https//under.test/", weak), // the page's own typo
    el("Get it", "https://button.test/go", { tag: "button", category: "candidate", score: 20 }),
    el("cover", "https://under.test/cover.png", { ...weak, file_kind: "pictures" }),
  ])], []);
  const at = (more: Partial<ViewState> = {}) => applySearch(page, { ...initialView, ...more });
  const { hosts } = facetCounts(page, at());
  assert.deepEqual(hosts, { "viking.test": 1, "under.test": 1 });
  for (const [host, n] of Object.entries(hosts)) {
    const picked = at({ hosts: [host] });
    assert.equal(picked.shown!.size, n, host);
    assert.equal(visibleRows(page, picked).filter((r) => picked.shown!.has(r.node.id)).length, n, host);
  }
});

test("a mirror behind the page's own address shows the host it goes to", () => {
  const mirrors = [{ host: "other.test" }];
  const page = build([crawl("x4", "https://bounty.test/game", [
    el("one", "https://bounty.test/api/dl/1", { mirror_host: "yard.test", mirrors }),
    el("two", "https://bounty.test/api/dl/2", { mirror_host: "drop.test", mirrors }),
    el("named", "https://viking.test/f/abc", { mirror_host: "wrong.test", mirrors }),
    el("alone", "https://bounty.test/api/dl/3", { mirror_host: "yard.test" }),
  ])], []);
  const at = { ...initialView };
  assert.deepEqual(facetCounts(page, at).hosts, { "yard.test": 1, "drop.test": 1, "viking.test": 1, "bounty.test": 1 });
  assert.equal(applySearch(page, { ...at, hosts: ["yard.test"] }).shown!.size, 1);
});

test("low-confidence rows are counted only while they are shown", () => {
  const counts = facetCounts(tree, view({ showLow: false }));
  assert.equal(counts.hosts["steam.test"], undefined);
  assert.equal(counts.kinds.all, 0);
  assert.equal(filesUnder(tree[0], view({ showLow: false })).length, 0);
});

test("a filter from a cleared site stops filtering", () => {
  const counts = facetCounts(tree, view());
  assert.deepEqual(liveFacets({ kind: "archives", hosts: ["kryo.test", "nitro.test"] }, counts), { kind: "all", hosts: [] });
  const hosts = ["megadb.test"];
  assert.equal(liveFacets({ kind: "all", hosts }, counts).hosts, hosts, "a usable filter is kept as it is");
});

test("a cleared site's selection is not acted on, and Undo restores everything", () => {
  const selected = new Set(["m:x1:a", "e:e1"]);
  assert.equal(selectedFiles(tree, selected, view()).length, 0);
  assert.equal(withoutCleared(all, new Set()), all);
});

test("a link pasted after the clear shows, without bringing the old one back", () => {
  const later = withoutCleared(build([A, B], [pasted, entry("e2", "https://new.test/new.zip")]), removed);
  assert.deepEqual(later.find((n) => n.id === "entries:manual")?.children.map((n) => n.id), ["e:e2"]);
});

test("the page reads the tree without cleared rows", () => {
  const page = readFileSync(new URL("../src/figma/pages/explore/ExplorePage.tsx", import.meta.url), "utf8");
  assert.match(page, /const tree = useMemo\(\(\) => withoutCleared\(fullTree, removed\)/);
  assert.match(page, /liveFacets\(/);
});

test("a newly explored address starts without the last page's search and filters", () => {
  const old: ViewState = { ...initialView, query: "dire", kind: "archives", hosts: ["megadb.test"], size: "large" };
  const fresh = viewForAddress(old, tree, "https://movie.test/some-film/");
  assert.deepEqual([fresh.query, fresh.kind, fresh.hosts, fresh.size], ["", "all", [], "any"]);
  assert.equal(viewForAddress(old, tree, B.url), old, "exploring the listed page again keeps them");
  const page = readFileSync(new URL("../src/figma/pages/explore/ExplorePage.tsx", import.meta.url), "utf8");
  assert.match(page, /viewForAddress\(v, tree, target\)/);
});

test("a best result the search leaves out is named, and one it lists is not", () => {
  const starred = build([crawl("x3", "https://movie.test/some-film/", [
    el("Rapidgator", "https://rapid.test/file/abc", { is_best: true, score: 100, file_kind: "archives" }),
    el("Direct help", "https://movie.test/direct-help", { score: 90 }),
  ])], []);
  const searched = (query: string) => hiddenBest(starred, applySearch(starred, { ...initialView, query }));
  assert.equal(searched("dire")?.label, "Rapidgator");
  assert.equal(searched("rapid"), null);
  assert.equal(searched(""), null);
  assert.equal(hiddenBest(starred, applySearch(starred, { ...initialView, hosts: ["movie.test"] }))?.label, "Rapidgator");
});
