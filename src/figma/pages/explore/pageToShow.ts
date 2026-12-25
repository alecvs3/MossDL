// Which page to show for an Explore row that led nowhere, so the user can press its button.
import type { ShortlinkResolutionResult } from "../../../api";
import { isHttpUrl } from "../../../lib/httpUrl.ts";
import type { CrawlRecord, ExploreNode } from "./exploreModel";

export type PageToShow = { url: string; sourceUrl?: string; nodeId?: string };

/** A script-only button has no address of its own: its page is the one it sits on. */
export function pageToShow(n: ExploreNode, crawls: CrawlRecord[]): PageToShow | null {
  if (["file", "group", "site"].includes(n.type)) return null;
  const origin = n.origin;
  if (origin.kind === "crawl") {
    const crawl = crawls.find((c) => c.id === origin.crawlId);
    return crawl && isHttpUrl(crawl.url) ? { url: crawl.url, sourceUrl: crawl.sourceUrl } : null;
  }
  if (origin.kind !== "matrix") return n.url && isHttpUrl(n.url) ? { url: n.url } : null;
  const crawl = crawls.find((c) => c.id === origin.crawlId);
  const page = origin.element.found_on || crawl?.response?.url || crawl?.url;
  const followed = n.children.some((c) => c.id.endsWith("/final"));
  const onPage = n.type === "button" && !followed;
  const url = onPage ? page : n.url;
  return url && isHttpUrl(url) ? { url, sourceUrl: onPage ? crawl?.sourceUrl : page, nodeId: n.id.replace(/\/final$/, "") } : null;
}

/** What the user reached, as the same result a followed row has. */
export const pageResult = (found: { url: string; page: string }): ShortlinkResolutionResult => ({
  final_url: found.url,
  direct_url: found.url,
  hops: [{ hop_number: 1, input_url: found.page, output_url: found.url, strategy: "pressed_on_the_page", status: "resolved" }],
});
