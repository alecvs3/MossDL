// Safe, bounded localStorage persistence for Explore crawls, resolutions, and terminal flags.
// Keeps Explore intact across dev hot-reloads and app restarts without waking Python.
import type { ShortlinkResolutionResult } from "../../../api";
import type { CrawlRecord } from "./exploreModel";

export const EXPLORE_SESSION_KEY = "mossdl.explore.session.v1";
export const MAX_STORED_CRAWLS = 20;
export const MAX_ELEMENTS_PER_CRAWL = 500;
export const MAX_EXPLORE_SESSION_BYTES = 1_500_000;

export interface ExploreSessionSnapshot {
  crawls: CrawlRecord[];
  resolutions: Record<string, ShortlinkResolutionResult>;
  terminalNodes: Record<string, string>;
}

export type SessionStorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

const EMPTY_SESSION: ExploreSessionSnapshot = { crawls: [], resolutions: {}, terminalNodes: {} };

function getDefaultStorage(): SessionStorageLike | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null; // Blocked storage (private mode / sandboxed webview) disables persistence
  }
}

export function maxCrawlSeq(crawls: readonly CrawlRecord[]): number {
  let max = 0;
  for (const crawl of crawls) {
    const match = /^x(\d+)$/.exec(crawl.id);
    if (match) max = Math.max(max, Number(match[1]));
  }
  return max;
}

export function belongsToCrawl(nodeId: string, crawlId: string): boolean {
  return nodeId === `crawl:${crawlId}` || nodeId.startsWith(`m:${crawlId}:`) || nodeId.startsWith(`${crawlId}/`);
}

function sanitizeCrawl(raw: unknown): CrawlRecord | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const rec = raw as Record<string, unknown>;
  if (typeof rec.id !== "string" || !rec.id || typeof rec.url !== "string" || !rec.url) return null;
  if (typeof rec.startedAt !== "number" || !Number.isFinite(rec.startedAt)) return null;
  const hasResponse = Boolean(rec.response && typeof rec.response === "object" && !Array.isArray(rec.response));
  const wasLoading = Boolean(rec.loading);
  const error = typeof rec.error === "string"
    ? rec.error
    : wasLoading && !hasResponse
      ? "Reloaded before finishing"
      : undefined;
  let response = hasResponse ? (rec.response as CrawlRecord["response"]) : undefined;
  if (response && Array.isArray(response.elements) && response.elements.length > MAX_ELEMENTS_PER_CRAWL) {
    response = { ...response, elements: response.elements.slice(0, MAX_ELEMENTS_PER_CRAWL) };
  }
  return {
    id: rec.id,
    url: rec.url,
    ...(typeof rec.parentId === "string" && rec.parentId ? { parentId: rec.parentId } : {}),
    ...(typeof rec.sourceUrl === "string" && rec.sourceUrl ? { sourceUrl: rec.sourceUrl } : {}),
    ...(response ? { response } : {}),
    ...(error ? { error } : {}),
    loading: false,
    headless: Boolean(rec.headless),
    startedAt: rec.startedAt,
  };
}

function isCrawlScopedNodeId(nodeId: string): boolean {
  return nodeId.startsWith("m:") || nodeId.startsWith("crawl:") || /^x\d+\//.test(nodeId);
}

export function pruneForCrawls(
  crawls: readonly CrawlRecord[],
  resolutions: Record<string, ShortlinkResolutionResult>,
  terminalNodes: Record<string, string>,
): ExploreSessionSnapshot {
  const activeIds = new Set(crawls.map((c) => c.id));
  const keepKey = (key: string): boolean => {
    if (!isCrawlScopedNodeId(key)) return true;
    for (const id of activeIds) {
      if (belongsToCrawl(key, id)) return true;
    }
    return false;
  };
  const nextResolutions: Record<string, ShortlinkResolutionResult> = {};
  for (const [k, v] of Object.entries(resolutions)) {
    if (keepKey(k)) nextResolutions[k] = v;
  }
  const nextTerminal: Record<string, string> = {};
  for (const [k, v] of Object.entries(terminalNodes)) {
    if (typeof v === "string" && keepKey(k)) nextTerminal[k] = v;
  }
  return { crawls: [...crawls], resolutions: nextResolutions, terminalNodes: nextTerminal };
}

export function readExploreSession(
  storage: SessionStorageLike | null = getDefaultStorage(),
): ExploreSessionSnapshot {
  if (!storage) return { crawls: [], resolutions: {}, terminalNodes: {} };
  try {
    const raw = storage.getItem(EXPLORE_SESSION_KEY);
    if (!raw) return { crawls: [], resolutions: {}, terminalNodes: {} };
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { crawls: [], resolutions: {}, terminalNodes: {} };
    }
    const rec = parsed as Record<string, unknown>;
    const crawls = Array.isArray(rec.crawls)
      ? rec.crawls.map(sanitizeCrawl).filter((c): c is CrawlRecord => c !== null).slice(0, MAX_STORED_CRAWLS)
      : [];
    const resolutions = rec.resolutions && typeof rec.resolutions === "object" && !Array.isArray(rec.resolutions)
      ? (rec.resolutions as Record<string, ShortlinkResolutionResult>)
      : {};
    const terminalNodes = rec.terminalNodes && typeof rec.terminalNodes === "object" && !Array.isArray(rec.terminalNodes)
      ? (rec.terminalNodes as Record<string, string>)
      : {};
    return pruneForCrawls(crawls, resolutions, terminalNodes);
  } catch {
    return { crawls: [], resolutions: {}, terminalNodes: {} }; // Corrupt JSON falls back cleanly
  }
}

export function writeExploreSession(
  snapshot: ExploreSessionSnapshot,
  storage: SessionStorageLike | null = getDefaultStorage(),
): boolean {
  if (!storage) return false;
  const sorted = [...snapshot.crawls]
    .sort((a, b) => b.startedAt - a.startedAt)
    .slice(0, MAX_STORED_CRAWLS)
    .map((c) => (
      c.response && Array.isArray(c.response.elements) && c.response.elements.length > MAX_ELEMENTS_PER_CRAWL
        ? { ...c, response: { ...c.response, elements: c.response.elements.slice(0, MAX_ELEMENTS_PER_CRAWL) } }
        : c
    ));
  let trimmed = pruneForCrawls(sorted, snapshot.resolutions, snapshot.terminalNodes);
  if (
    trimmed.crawls.length === 0 &&
    Object.keys(trimmed.resolutions).length === 0 &&
    Object.keys(trimmed.terminalNodes).length === 0
  ) {
    clearExploreSession(storage);
    return false;
  }
  let serialized = "";
  try {
    serialized = JSON.stringify({ ...EMPTY_SESSION, ...trimmed });
    while (serialized.length > MAX_EXPLORE_SESSION_BYTES && trimmed.crawls.length > 0) {
      trimmed = pruneForCrawls(trimmed.crawls.slice(0, -1), trimmed.resolutions, trimmed.terminalNodes);
      serialized = JSON.stringify({ ...EMPTY_SESSION, ...trimmed });
    }
    if (serialized.length > MAX_EXPLORE_SESSION_BYTES) return false;
    storage.setItem(EXPLORE_SESSION_KEY, serialized);
    return true;
  } catch {
    return false; // Quota or security errors must never break Explore
  }
}

export function clearExploreSession(
  storage: SessionStorageLike | null = getDefaultStorage(),
): boolean {
  if (!storage) return false;
  try {
    storage.removeItem(EXPLORE_SESSION_KEY);
    return true;
  } catch {
    return false; // Storage removal failure must not block clearing UI state
  }
}
