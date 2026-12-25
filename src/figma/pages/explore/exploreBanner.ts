// When Explore's notice stops being true. A notice about one scan goes away with
// that scan; it never outlives it, and another scan finishing never removes it.
import type { ExploreBanner } from "./useExploreData";
import { belongsToCrawl } from "./exploreSession.ts";

/** A scan came back without a gate: its own earlier "sign in" notice is done, others stay. */
export const bannerAfterOpenCrawl = (banner: ExploreBanner | null, crawlId: string): ExploreBanner | null =>
  banner?.retry?.crawlId === crawlId ? null : banner;

/** Scans were removed: drop a notice about any of them, or about a row inside them. */
export function bannerAfterRemoval(banner: ExploreBanner | null, removed: ReadonlySet<string>): ExploreBanner | null {
  const nodeId = banner?.retryFollow?.node.id;
  const gone = [...removed].some((id) => banner?.retry?.crawlId === id || (nodeId !== undefined && belongsToCrawl(nodeId, id)));
  return gone ? null : banner;
}
