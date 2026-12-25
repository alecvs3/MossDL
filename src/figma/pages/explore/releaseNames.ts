// A file its host only knows by a generated id is shown under the release name of the page it came from.
import { isPartEnding, isRandomName, splitEnding } from "../../../lib/randomName.ts";
import { siteOf, walk, type CrawlRecord, type ExploreNode } from "./exploreModel.ts";

const letters = (text: string) => text.toLowerCase().replace(/[^a-z0-9]/g, "");

/** The release a page is about, from its title, or "" when the title only names the site. */
export function releaseOf(title: string, url: string): string {
  let path = "";
  try { path = new URL(url).pathname; } catch { return ""; }
  if (path === "/") return "";
  const site = letters(siteOf(url).split(".")[0]);
  const text = title.replace(/&#187;|&raquo;/g, "»").replace(/&#8211;|&ndash;/g, "–").replace(/&amp;/g, "&").replace(/&#0?39;|&#8217;/g, "'");
  const kept = text.split(/\s+[»|–—·-]\s+/).filter((part) => !(site && letters(part).includes(site)));
  const name = (kept[0] ?? "").replace(/\b(?:free\s+)?download\b/gi, " ").replace(/[\\/:*?"<>|]/g, " ")
    .replace(/\s+/g, " ").trim().replace(/[. ]+$/, "").slice(0, 120);
  return /[a-z]{2}/i.test(name) && !isRandomName(name) && !/^(?:just a moment|index|home|error|access denied|\d{3}\b)/i.test(name) ? name : "";
}

/** The nearest page that names a release. A link protector's own page never does. */
function releases(crawls: CrawlRecord[]): Map<string, string> {
  const found = new Map<string, string>();
  for (const start of crawls) {
    const seen = new Set<string>();
    for (let crawl: CrawlRecord | undefined = start; crawl && !seen.has(crawl.id);) {
      seen.add(crawl.id);
      const res = crawl.response;
      const release = res && !res.tier_used?.startsWith("protector") ? releaseOf(res.title ?? "", res.url || crawl.url) : "";
      if (release) { found.set(start.id, release); break; }
      const row: string | undefined = crawl.parentId;
      crawl = row ? crawls.find((c) => row.startsWith(`m:${c.id}:`)) : undefined;
    }
  }
  return found;
}

/** Renames in place. Every part of a set gets the same base, and two different files never share a name. */
export function nameByRelease(tree: ExploreNode[], crawls: CrawlRecord[]): void {
  const release = releases(crawls);
  if (!release.size) return;
  const random: { n: ExploreNode; crawlId: string; name: string }[] = [];
  const folders: ExploreNode[] = [];
  walk(tree, (n) => {
    if (n.type === "folder" && isRandomName(n.label)) folders.push(n);
    if (n.origin.kind !== "matrix") return;
    const name = release.get(n.origin.crawlId);
    if (!name) return;
    if (n.type === "file" && isRandomName(n.label)) random.push({ n, crawlId: n.origin.crawlId, name });
    else if (n.type !== "file" || n.linkText) n.release = name;
  });
  const inParts = new Set(random.filter(({ n }) => isPartEnding(splitEnding(n.label).ending)).map(({ n }) => splitEnding(n.label).stem));
  // Parts of one release may come from several pages; anything else is only compared within its page.
  const groupOf = ({ n, crawlId, name }: (typeof random)[number]) => (inParts.has(splitEnding(n.label).stem) ? name : `${crawlId}|${name}`);
  const owner = new Map<string, string>();
  const clashing = new Set<string>();
  for (const file of random) {
    const { stem, ending } = splitEnding(file.n.label);
    const key = `${groupOf(file)}|${ending.toLowerCase()}`;
    if ((owner.get(key) ?? stem) !== stem) clashing.add(groupOf(file));
    owner.set(key, stem);
  }
  const bases = new Map<string, string>();
  const plan = random.map((file) => {
    const { stem, ending } = splitEnding(file.n.label);
    const base = clashing.has(groupOf(file)) ? `${file.name} [${stem.slice(0, 8)}]` : file.name;
    bases.set(stem, base);
    return { n: file.n, base, ending };
  });
  for (const { n, base, ending } of plan) {
    n.hostName = n.label;
    n.release = base;
    n.label = `${base}${ending}`;
  }
  for (const folder of folders) {
    const base = bases.get(folder.label) ?? bases.get(splitEnding(folder.label).stem);
    if (base) { folder.hostName = folder.label; folder.label = base; }
  }
}
