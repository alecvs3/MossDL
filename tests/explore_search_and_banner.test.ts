import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { bannerAfterOpenCrawl, bannerAfterRemoval } from "../src/figma/pages/explore/exploreBanner.ts";
import { buildTree, type ExploreData } from "../src/figma/pages/explore/exploreModel.ts";
import { applySearch, initialView, searchCounts, visibleRows, type ViewState } from "../src/figma/pages/explore/exploreView.ts";

const link = (id: string, text: string) => ({
  id, tag: "a", text, target_url: `https://rock.test/${id}`, host: "rock.test", score: 10,
  category: "secondary", is_shortlink: false, followable: true,
});
const crawl = (id: string, title: string, elements: unknown[], parentId?: string) => ({
  id, url: `https://rock.test/page-${id}`, parentId, loading: false, headless: false, startedAt: 1,
  response: { url: `https://rock.test/page-${id}`, title, total_elements: elements.length, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements },
});
const menu = Array.from({ length: 40 }, (_, i) => link(`genre${i}`, i ? `Folk Metal ${i}` : "Garage Punk"));
const tree = buildTree({
  crawls: [
    crawl("x1", "Mercury Maze", [link("get", "MP3 320"), link("about", "About")]),
    // Following "MP3 320" landed on a page whose title repeats the words.
    crawl("x2", "Mercury Maze mp3 320", [...menu, link("real", "Download mp3 320 kbps")], "m:x1:get"),
  ],
  resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
} as unknown as ExploreData);
const search = (query: string, more: Partial<ViewState> = {}) => {
  const view = applySearch(tree, { ...initialView, query, ...more });
  return { view, labels: visibleRows(tree, view).map((r) => r.node.label), counts: searchCounts(tree, view) };
};

test("a matching link does not drag in every row of the scan nested under it", () => {
  const { labels, counts } = search("mp3 320");
  assert.ok(labels.includes("MP3 320") && labels.includes("Download mp3 320 kbps"));
  assert.ok(!labels.some((l) => /Folk|Garage|About/.test(l)), labels.join(", "));
  assert.equal(counts.found, 3, "the link, the nested page and its matching link");
});

test("searching for a page by name still shows what is on that page", () => {
  assert.ok(search("mercury maze").labels.includes("About"));
  assert.ok(!search("mercury maze").labels.includes("Garage Punk"));
});

test("searching for 'download' or other group heading words does not match the category itself", () => {
  const withDetected = buildTree({
    crawls: [
      crawl("d1", "Example Game Page", [
        { ...link("zip", "Metal Slug Anthology.zip"), score: 87, category: "high_utility", file_kind: "archives" },
        { ...link("btn", "Get ROM"), score: 77, category: "high_utility" },
        { ...link("priv", "Privacy"), score: 10, category: "secondary" },
      ]),
    ],
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  } as unknown as ExploreData);
  const run = (query: string) => {
    const view = applySearch(withDetected, { ...initialView, query });
    return { labels: visibleRows(withDetected, view).map((r) => r.node.label), counts: searchCounts(withDetected, view) };
  };
  assert.deepEqual(run("download").labels, []);
  assert.equal(run("download").counts.found, 0);
  assert.deepEqual(run("other").labels, []);
  assert.equal(run("other").counts.found, 0);
  assert.ok(run("metal slug").labels.includes("Detected downloads"));
  assert.ok(run("metal slug").labels.includes("Metal Slug Anthology.zip"));
  assert.ok(!run("metal slug").labels.includes("Get ROM"));
});

test("the match count covers collapsed rows and never exceeds its total", () => {
  assert.equal(search("mp3 320").counts.total, 45, "two pages and 43 links, open or not");
  for (const query of ["mp3 320", "rock.test", "folk", "nothing-here", "-folk"]) {
    for (const groupBy of ["site", "source", "kind", "host"] as const) {
      const { found, total } = search(query, { groupBy }).counts;
      assert.ok(found <= total, `${query}/${groupBy}: ${found} of ${total}`);
    }
  }
});

test("a sign-in notice goes with its own scan and stays while that scan is gated", () => {
  const gated = { text: "Sign in on the source page", tone: "warn" as const, retry: { crawlId: "x1", url: "https://a.test" } };
  assert.equal(bannerAfterOpenCrawl(gated, "x1"), null);
  assert.equal(bannerAfterOpenCrawl(gated, "x2"), gated, "another scan finishing leaves it");
  assert.equal(bannerAfterRemoval(gated, new Set(["x1"])), null);
  assert.equal(bannerAfterRemoval(gated, new Set(["x2"])), gated);
  const follow = { text: "Verify", tone: "warn" as const, retryFollow: { node: { id: "m:x1:get" }, autoExploreFinal: true } } as never;
  assert.equal(bannerAfterRemoval(follow, new Set(["x1"])), null);
  assert.equal(bannerAfterRemoval(follow, new Set(["x10"])), follow);
});

test("the Explore hook applies those rules", () => {
  const source = readFileSync(new URL("../src/figma/pages/explore/useExploreData.ts", import.meta.url), "utf8");
  assert.match(source, /if \(!options\.parentId\) setBanner\(null\);\s+const promise = runCrawl/);
  assert.match(source, /bannerAfterOpenCrawl\(b, id\)/);
  assert.match(source, /bannerAfterRemoval\(b, doomed\)/);
});
