import assert from "node:assert/strict";
import {
  clearExploreSession,
  EXPLORE_SESSION_KEY,
  MAX_ELEMENTS_PER_CRAWL,
  MAX_EXPLORE_SESSION_BYTES,
  MAX_STORED_CRAWLS,
  maxCrawlSeq,
  pruneForCrawls,
  readExploreSession,
  writeExploreSession,
  type SessionStorageLike,
} from "../src/figma/pages/explore/exploreSession.ts";
import type { CrawlRecord } from "../src/figma/pages/explore/exploreModel.ts";

function memoryStorage(): SessionStorageLike & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (k) => map.get(k) ?? null,
    setItem: (k, v) => { map.set(k, v); },
    removeItem: (k) => { map.delete(k); },
  };
}

function throwingStorage(): SessionStorageLike {
  const boom = () => { throw new Error("quota exceeded"); };
  return { getItem: boom, setItem: boom, removeItem: boom };
}

function makeCrawl(id: string, startedAt: number, elementCount = 1, extra: Partial<CrawlRecord> = {}): CrawlRecord {
  return {
    id,
    url: `https://example.com/${id}`,
    loading: false,
    headless: false,
    startedAt,
    response: {
      url: `https://example.com/${id}`,
      title: `Page ${id}`,
      total_elements: elementCount,
      ads_stripped: 0,
      used_headless: false,
      has_countdown_timer: false,
      elements: Array.from({ length: elementCount }, (_, i) => ({
        id: `el-${i}`,
        tag: "a",
        text: `File ${i}`,
        target_url: `https://example.com/${id}/file-${i}.zip`,
        host: "example.com",
        score: 90,
        category: "high_utility",
        is_shortlink: false,
      })),
    },
    ...extra,
  };
}

// Round-trips crawls, resolutions, and terminal flags.
{
  const store = memoryStorage();
  const crawl = makeCrawl("x3", 1000, 2);
  const res = { final_url: "https://cdn.example.com/a.zip", hops: [], direct_url: "https://cdn.example.com/a.zip" };
  assert.equal(writeExploreSession({
    crawls: [crawl],
    resolutions: { "m:x3:el-0": res },
    terminalNodes: { "m:x3:el-1": "final", "e:paste-1": "no links" },
  }, store), true);

  const loaded = readExploreSession(store);
  assert.equal(loaded.crawls.length, 1);
  assert.equal(loaded.crawls[0].id, "x3");
  assert.equal(maxCrawlSeq(loaded.crawls), 3);
  assert.deepEqual(loaded.resolutions, { "m:x3:el-0": res });
  assert.deepEqual(loaded.terminalNodes, { "m:x3:el-1": "final", "e:paste-1": "no links" });
}

// Clears storage cleanly when session is empty.
{
  const store = memoryStorage();
  writeExploreSession({ crawls: [makeCrawl("x1", 1)], resolutions: {}, terminalNodes: {} }, store);
  assert.equal(writeExploreSession({ crawls: [], resolutions: {}, terminalNodes: {} }, store), false);
  assert.equal(store.map.has(EXPLORE_SESSION_KEY), false);
}

// Resets interrupted loading crawls on hydrate so spinners never hang.
{
  const store = memoryStorage();
  store.map.set(EXPLORE_SESSION_KEY, JSON.stringify({
    crawls: [{ id: "x2", url: "https://example.com/slow", loading: true, headless: false, startedAt: 500 }],
    resolutions: {},
    terminalNodes: {},
  }));
  const loaded = readExploreSession(store);
  assert.equal(loaded.crawls[0].loading, false);
  assert.equal(loaded.crawls[0].error, "Reloaded before finishing");
}

// Enforces max stored crawls and max elements per crawl.
{
  const store = memoryStorage();
  const many = Array.from({ length: MAX_STORED_CRAWLS + 5 }, (_, i) => makeCrawl(`x${i + 1}`, i + 1, i === MAX_STORED_CRAWLS + 4 ? MAX_ELEMENTS_PER_CRAWL + 50 : 1));
  assert.equal(writeExploreSession({ crawls: many, resolutions: {}, terminalNodes: {} }, store), true);
  const loaded = readExploreSession(store);
  assert.equal(loaded.crawls.length, MAX_STORED_CRAWLS);
  assert.equal(loaded.crawls[0].id, `x${MAX_STORED_CRAWLS + 5}`);
  assert.equal(loaded.crawls[0].response?.elements.length, MAX_ELEMENTS_PER_CRAWL);
}

// Drops oldest crawls when serialized size exceeds byte budget.
{
  const store = memoryStorage();
  const big = "A".repeat(4_000);
  const crawls = [1, 2, 3, 4].map((i) => ({
    ...makeCrawl(`x${i}`, i, 120),
    response: {
      ...makeCrawl(`x${i}`, i, 120).response!,
      elements: Array.from({ length: 120 }, (_, j) => ({
        id: `el-${j}`,
        tag: "a",
        text: big,
        target_url: `https://example.com/${i}/${j}`,
        host: "example.com",
        score: 50,
        category: "candidate" as const,
        is_shortlink: false,
      })),
    },
  }));
  assert.equal(writeExploreSession({ crawls, resolutions: {}, terminalNodes: {} }, store), true);
  const raw = store.map.get(EXPLORE_SESSION_KEY) ?? "";
  assert.ok(raw.length <= MAX_EXPLORE_SESSION_BYTES);
  const loaded = readExploreSession(store);
  assert.ok(loaded.crawls.length >= 1 && loaded.crawls.length < crawls.length);
  assert.equal(loaded.crawls[0].id, "x4");
}

// Prunes orphaned resolutions & terminal flags for removed crawls while keeping entry flags.
{
  const pruned = pruneForCrawls(
    [makeCrawl("x2", 2)],
    {
      "m:x1:el-0": { final_url: "https://old.example", hops: [] },
      "m:x2:el-0": { final_url: "https://keep.example", hops: [] },
    },
    {
      "crawl:x1": "removed",
      "m:x2:el-1": "final",
      "e:abc": "final",
    },
  );
  assert.deepEqual(Object.keys(pruned.resolutions), ["m:x2:el-0"]);
  assert.deepEqual(Object.keys(pruned.terminalNodes).sort(), ["e:abc", "m:x2:el-1"]);
}

// Handles corrupt JSON and blocked/throwing storage safely.
{
  const store = memoryStorage();
  store.map.set(EXPLORE_SESSION_KEY, "{broken");
  assert.deepEqual(readExploreSession(store), { crawls: [], resolutions: {}, terminalNodes: {} });
  const blocked = throwingStorage();
  assert.deepEqual(readExploreSession(blocked), { crawls: [], resolutions: {}, terminalNodes: {} });
  assert.equal(writeExploreSession({ crawls: [makeCrawl("x1", 1)], resolutions: {}, terminalNodes: {} }, blocked), false);
  assert.equal(clearExploreSession(blocked), false);
}

console.log("explore session persistence tests passed");
