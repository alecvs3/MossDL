// Which rows get their real file name looked up, and what is remembered of the answers.
import type { FileDetails } from "../../../api";
import { pageOf, type CrawlRecord, type ExploreNode } from "./exploreModel.ts";
import type { SessionStorageLike } from "./exploreSession";

export const FILE_DETAILS_KEY = "mossdl.explore.file-details.v1";
export const MAX_KEPT_DETAILS = 500;
export type DetailsByUrl = Record<string, FileDetails>;

/** Links worth naming: those Explore puts forward, not adverts, pictures, a gallery's own items or archive parts, which are named already. The engine decides which of them a plugin can name. */
export function linksToName(tree: ExploreNode[]): Map<string, Set<string>> {
  const byCrawl = new Map<string, Set<string>>();
  const visit = (n: ExploreNode) => {
    if (n.low) return;
    if (n.origin.kind === "matrix" && (n.type === "file" || n.type === "link")) {
      const { element: el, crawlId } = n.origin;
      if (el.tag === "a" && el.method !== "POST" && el.file_kind !== "pictures" && !el.media_options && !el.item_id && !el.is_multipart && /^https?:/i.test(el.target_url)) {
        byCrawl.set(crawlId, (byCrawl.get(crawlId) ?? new Set()).add(el.target_url));
      }
    }
    n.children.forEach(visit);
  };
  tree.forEach(visit);
  return byCrawl;
}

/** The pages these links are on, which the engine compares the files' names with. */
export function pagesOf(urls: string[], tree: ExploreNode[], crawls: CrawlRecord[]): Record<string, { title: string; urls: string[] }> {
  const links = linksToName(tree);
  return Object.fromEntries(crawls.flatMap((c) => {
    const here = urls.filter((url) => links.get(c.id)?.has(url));
    return here.length ? [[pageOf(c), { title: c.response?.title ?? "", urls: here }]] : [];
  }));
}

/** Links not asked about yet, on pages explored since `since`. Pages restored from an earlier run stay as they were. */
export function newLinks(tree: ExploreNode[], crawls: CrawlRecord[], since: number, asked: Set<string>): string[] {
  const started = new Map(crawls.filter((c) => c.response && !c.loading && c.startedAt >= since).map((c) => [c.id, c.startedAt]));
  const out = new Set<string>();
  for (const [crawlId, urls] of linksToName(tree)) {
    if (!started.has(crawlId)) continue;
    for (const url of urls) {
      const key = `${crawlId}|${started.get(crawlId)}|${url}`;
      if (!asked.has(key)) out.add(url);
      asked.add(key);
    }
  }
  return [...out];
}

const isDetails = (value: unknown): value is FileDetails => {
  const v = value as FileDetails | null;
  if (!v || typeof v !== "object" || typeof v.files !== "number") return false;
  return Boolean(v.dead || (typeof v.name === "string" && v.name));
};

export function readFileDetails(storage: SessionStorageLike): DetailsByUrl {
  try {
    const kept: unknown = JSON.parse(storage.getItem(FILE_DETAILS_KEY) ?? "{}");
    return Object.fromEntries(Object.entries(kept ?? {}).filter(([, v]) => isDetails(v)));
  } catch {
    return {}; // Damaged or blocked storage: the names are looked up again with the next exploration.
  }
}

/** Keeps the newest answers. Returns false when the browser would not store them. */
export function writeFileDetails(details: DetailsByUrl, storage: SessionStorageLike): boolean {
  try {
    storage.setItem(FILE_DETAILS_KEY, JSON.stringify(Object.fromEntries(Object.entries(details).slice(-MAX_KEPT_DETAILS))));
    return true;
  } catch {
    return false;
  }
}
