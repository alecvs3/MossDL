// Explore's tree, derived entirely from engine results plus id-keyed UI state.
// Nothing here fetches or simulates: crawls, shortlink resolutions, browser
// captures and pasted links come from the engine; this turns them into rows.
import { nameByRelease } from "./releaseNames.ts";
import { withParts } from "./followedParts.ts";
import { isHttpUrl } from "../../../lib/httpUrl.ts";
import type {
  CaptureBatch,
  CaptureCandidate,
  CrawlPageMatrixResponse,
  FileDetails,
  LinkGrabberEntry,
  MatrixElement,
  ShortlinkResolutionResult,
} from "../../../api";
import { displayKind, extensionOf } from "../../../lib/fileKinds.ts";
import { isRated, ratedGroups, ratedTag } from "./exploreRated.ts";
import { classifyCrawlVisibility } from "./explorePolicy.ts";

export type NodeType = "site" | "source" | "group" | "button" | "step" | "folder" | "link" | "file";
export type Tone = "ok" | "warn" | "info" | "danger" | "muted";

export type Origin =
  | { kind: "matrix"; element: MatrixElement; crawlId: string }
  | { kind: "capture"; batchId: string; candidate: CaptureCandidate; index: number }
  | { kind: "entry"; entry: LinkGrabberEntry }
  | { kind: "crawl"; crawlId: string }
  | { kind: "none" };

export interface ExploreNode {
  id: string;
  type: NodeType;
  label: string;
  sub?: string;
  /** What would be downloaded or opened for this row. */
  url?: string;
  host?: string;
  kind?: string;
  ext?: string;
  size?: number | null;
  sizeText?: string;
  match?: number;
  /** Chance (0-1) that this is the requested file; `match` then shows it as a percentage. */
  chance?: number;
  /** Codes for why, translated by the row. */
  reasons?: string[];
  best?: boolean;
  via?: "Explored" | "Captured" | "Pasted";
  meta?: string;
  tag?: { tone: Tone; text: string };
  /** The engine can follow this row further (resolve or explore it). */
  followable?: boolean;
  /** Set when checked and confirmed to have no further links to follow. */
  terminalReason?: string;
  /** Ended without a usable link: the user may get further on the page itself. */
  stuck?: boolean;
  /** Engine work in flight for this row. */
  busy?: string;
  low?: boolean;
  /** Contains a high-scoring download: opened by default, everything else starts collapsed. */
  hot?: boolean;
  /** Shown open even without a high score (e.g. the posts on an index page). */
  openByDefault?: boolean;
  /** Capture batches merged into this page row (removing the row dismisses them all). */
  batchIds?: string[];
  /** When the engine found it (ms since epoch). */
  addedAt?: number;
  /** The label is the link's or button's text, not a file name. */
  linkText?: boolean;
  /** Release named by the page this came from, for a file whose host gives no name or only an id. */
  release?: string;
  /** The host's own name, when the label shows the release instead. */
  hostName?: string;
  /** Rows under a site header; set when the view groups by site. */
  virtual?: boolean;
  children: ExploreNode[];
  origin: Origin;
}

export interface CrawlRecord {
  id: string;
  url: string;
  /** Row this crawl was started from, when following a link. */
  parentId?: string;
  /** Page this one was opened from. The engine names it to the site as a browser would. */
  sourceUrl?: string;
  response?: CrawlPageMatrixResponse;
  error?: string;
  loading: boolean;
  headless: boolean;
  startedAt: number;
  /** What the person said they were looking for, if anything. */
  request?: string;
}

export interface ExploreData {
  crawls: CrawlRecord[];
  resolutions: Record<string, ShortlinkResolutionResult>;
  resolveErrors: Record<string, string>;
  resolving: Set<string>;
  progress?: Record<string, string>;
  /** Nodes checked and confirmed terminal (no further followable links). */
  terminalNodes?: Record<string, string>;
  /** What plugins said links hold, by address. */
  fileDetails?: Record<string, FileDetails>;
  batches: CaptureBatch[];
  entries: LinkGrabberEntry[];
}

export { isHttpUrl };
/** Ends the id of the file shown under a link once a plugin named it. */
export const NAMED_FILE = "/file";

export const hostOf = (url?: string | null): string => {
  if (!url) return "";
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
};
/**
 * The site a URL belongs to: its registrable domain ("rutrk.org" for
 * "v3.rutrk.org"), keeping one more label for two-level country suffixes
 * such as "co.uk" or "com.au".
 */
export function siteOf(url?: string | null): string {
  const host = hostOf(url) || (url ?? "");
  const labels = host.split(".").filter(Boolean);
  if (labels.length <= 2) return labels.join(".");
  const [second, tld] = labels.slice(-2);
  const twoLevel = tld.length === 2 && ["co", "com", "net", "org", "ac", "gov", "edu", "ne", "or"].includes(second);
  return labels.slice(twoLevel ? -3 : -2).join(".");
}

/** File name from a URL's path (never its host), or "" when the path has none. */
const leafName = (url: string): string => {
  let path = url;
  try { path = new URL(url).pathname; } catch { path = url.split(/[?#]/)[0]; }
  let leaf = path.split("/").filter(Boolean).pop() ?? "";
  try { leaf = decodeURIComponent(leaf); } catch { /* keep the raw segment: it is still a usable name */ }
  return /\.[a-z0-9]{1,8}$/i.test(leaf) ? leaf : "";
};
/** The address a crawl ended on. */
export const pageOf = (crawl: CrawlRecord): string => crawl.response?.url || crawl.url;
const shortUrl = (url: string): string => url.replace(/^https?:\/\/(www\.)?/, "");
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

const node = (id: string, type: NodeType, label: string, origin: Origin, extra: Partial<ExploreNode> = {}): ExploreNode =>
  ({ id, type, label, origin, children: [], ...extra });

/* ── Crawl results ─────────────────────────────────────────── */

/** The engine's score once the host confirmed a file named after this page. */
const confirmedScore = (el: MatrixElement, crawl: CrawlRecord, data: ExploreData): number | undefined =>
  data.fileDetails?.[el.target_url]?.scores?.[pageOf(crawl)];

function elementNode(el: MatrixElement, crawl: CrawlRecord, data: ExploreData): ExploreNode {
  const id = `m:${crawl.id}:${el.id}`;
  const origin: Origin = { kind: "matrix", element: el, crawlId: crawl.id };
  const resolution = data.resolutions[id];
  const url = resolution?.final_url || el.source_url || el.target_url;
  const kind = displayKind(el.file_kind);
  const fileName = el.filename_hint || leafName(url);
  // A mirror behind the page's own address goes to the host the page names for it.
  const viaPage = Boolean(el.mirrors?.length && el.mirror_host?.includes(".")) && !resolution?.direct_url
    && siteOf(url) === siteOf(crawl.response?.url || crawl.url);
  const host = (viaPage && el.mirror_host) || hostOf(url) || el.host;
  const rated = isRated(el);
  const score = confirmedScore(el, crawl, data) ?? el.score;
  const common = {
    url, host, match: Math.round(rated ? el.chance! * 100 : score), sizeText: el.size_hint || undefined,
    ...(rated ? { chance: el.chance, reasons: el.chance_reasons } : {}),
  };
  const busy = data.resolving.has(id) ? data.progress?.[id] ?? "Following…" : undefined;
  const error = data.resolveErrors[id];

  if (resolution?.parts?.length) {
    const isLink = el.tag === "a" && isHttpUrl(el.target_url);
    return withParts(node(id, isLink ? "link" : "button", el.text || shortUrl(el.target_url), origin, {
      ...common, url: el.target_url, host: el.host, sub: shortUrl(el.target_url) }), resolution);
  }
  if (resolution) {
    const resolvedTarget = resolution.direct_url || resolution.final_url;
    const lastHop = resolution.hops.at(-1);
    const lastHopDuplicatesFinal = Boolean(
      lastHop && !lastHop.captcha_encountered && !lastHop.error &&
      lastHop.output_url && resolvedTarget && lastHop.output_url === resolvedTarget,
    );
    const visibleHops = lastHopDuplicatesFinal ? resolution.hops.slice(0, -1) : resolution.hops;
    const steps = visibleHops.map((hop, i) =>
      node(`${id}/hop:${i}`, "step", shortUrl(hop.output_url || hop.input_url), { kind: "none" }, {
        url: hop.output_url, host: hostOf(hop.output_url), sub: hop.strategy.replace(/_/g, " "),
        tag: hop.captcha_encountered ? { tone: "warn", text: "captcha" } : hop.error ? { tone: "danger", text: hop.error } : undefined,
      }));
    // Button-following names the file itself (Content-Disposition); a stop
    // short of a file says why instead.
    const stopped = resolution.error && !resolution.direct_url;
    const finalName = stopped || resolution.captcha ? "" : resolution.filename || (resolution.direct_url ? leafName(resolution.direct_url) || "Download" : "");
    const finalId = `${id}/final`;
    const finalTerminal = data.terminalNodes?.[finalId];
    const finalFollowable = !finalName && !finalTerminal && isHttpUrl(resolution.final_url);
    const finalNode = node(finalId, finalName ? "file" : "link", finalName || shortUrl(resolution.final_url), origin, {
      ...common, url: resolvedTarget,
      sub: lastHopDuplicatesFinal && lastHop?.strategy ? lastHop.strategy.replace(/_/g, " ") : undefined,
      kind: finalName ? displayKind(el.file_kind !== "other" ? el.file_kind : undefined) : undefined,
      ext: extensionOf(finalName), followable: finalFollowable,
      linkText: Boolean(finalName) && !resolution.filename && !leafName(resolution.direct_url ?? ""),
      terminalReason: finalTerminal,
      stuck: Boolean(finalTerminal),
      tag: finalTerminal ? { tone: "muted", text: "final" } : undefined,
    });
    return node(id, el.tag !== "a" || !isHttpUrl(el.target_url) ? "button" : "link", el.text || shortUrl(el.target_url), origin, {
      ...common, sub: shortUrl(el.target_url), children: [...steps, finalNode], stuck: Boolean(resolution.captcha || stopped),
      tag: resolution.captcha ? { tone: "warn", text: "captcha: follow in browser" }
        : stopped ? { tone: "danger", text: resolution.error! }
        : { tone: "ok", text: `${plural(resolution.hops.length, "step")}` },
    });
  }
  const details = el.method === "POST" || el.media_options || el.item_id || el.is_multipart ? undefined : data.fileDetails?.[el.target_url];
  const heading = (el.section_heading ?? "").trim();
  const withHeading = (label: string, baseSub?: string): string | undefined => {
    if (!heading || label.toLowerCase().includes(heading.toLowerCase())) return baseSub;
    return baseSub ? `${heading} · ${baseSub}` : heading;
  };
  if (details?.dead) {
    const label = el.text || shortUrl(url);
    return node(id, "link", label, origin, {
      ...common,
      sub: withHeading(label, shortUrl(url)),
      followable: false,
      low: true,
      best: false,
      stuck: true,
      terminalReason: details.error || `File not found (${details.status ?? 404})`,
      tag: { tone: "danger", text: details.status ? `Dead (${details.status})` : "Dead link" },
    });
  }
  if (details) {
    const file = node(`${id}${NAMED_FILE}`, "file", details.name, origin, {
      ...common, url: el.target_url, size: details.size ?? undefined, sizeText: details.size == null ? common.sizeText : undefined,
      kind: details.files > 1 ? "other" : displayKind(details.kind || el.file_kind), ext: details.files > 1 ? undefined : extensionOf(details.name),
      sub: details.files > 1 ? plural(details.files, "file") : undefined,
    });
    const label = el.text || shortUrl(url);
    return node(id, "link", label, origin, {
      ...common, sub: withHeading(label, shortUrl(url)), children: [file], openByDefault: true, busy, tag: rated ? ratedTag(el, crawl.response?.pick) : undefined,
    });
  }
  if (el.method !== "POST" && kind !== "other" && isHttpUrl(url)) {
    const label = fileName || el.text || shortUrl(url);
    return node(id, "file", label, origin, {
      ...common, sub: withHeading(label), kind, ext: extensionOf(fileName || label), busy, linkText: !fileName && !el.media_options && !el.item_id,
      tag: rated ? ratedTag(el, crawl.response?.pick) : undefined,
    });
  }
  const isButton = el.tag !== "a" || !isHttpUrl(el.target_url);
  const checkedTerminal = data.terminalNodes?.[id];
  const engineFollowable = typeof el.followable === "boolean" ? el.followable : (isButton || isHttpUrl(el.target_url));
  const followable = !checkedTerminal && engineFollowable;
  const terminalReason = checkedTerminal ?? (!followable ? (el.unfollowable_reason ?? "No further links to follow") : undefined);
  const rowLabel = isButton ? `“${el.text || "Download"}”` : el.text || shortUrl(url);
  const baseSub = isButton ? `${el.tag}${el.method === "POST" ? " · form post" : ""}`
    : el.mirrors?.length && !el.is_multipart ? `${shortUrl(url)} · ${plural(el.mirrors.length, "mirror")}` : shortUrl(url);
  return node(id, isButton ? "button" : "link", rowLabel, origin, {
    ...common,
    sub: withHeading(rowLabel, baseSub),
    followable,
    terminalReason,
    stuck: Boolean(checkedTerminal || error),
    busy,
    tag: checkedTerminal ? { tone: "muted", text: "final" }
      : error ? { tone: "danger", text: "couldn't follow" }
      : el.is_shortlink ? { tone: "info", text: "shortlink" }
      : undefined,
  });
}

/** Words that mark site navigation rather than content. */
const NAV_TEXT = /^(home|about|contact|login|log in|register|sign ?(in|up)|search|category|categories|tag|tags|faq|dmca|privacy|terms|vip|discord|next|prev(ious)?|page \d+|\d+|more|read more)$/i;

/** A link to another post or page on the same site, worth following. */
function isPostLink(el: MatrixElement, site: string): boolean {
  if (el.tag !== "a" || !el.target_url || siteOf(el.target_url) !== site) return false;
  const text = (el.text || "").trim();
  if (text.length < 8 || NAV_TEXT.test(text)) return false;
  try {
    const path = new URL(el.target_url).pathname;
    return path.length > 1 && !/\/(category|tag|author|page|search|feed|wp-|tdb_)/i.test(path);
  } catch {
    return false;
  }
}

const OPTIONAL_ROLES = new Set(["selective_language", "optional_bonus", "update_patch"]);

function isOptionalRole(el: MatrixElement): boolean {
  if (el.payload_role && OPTIONAL_ROLES.has(el.payload_role)) return true;
  const sig = `${el.package_name || ""} ${el.filename_hint || ""} ${el.text || ""}`.toLowerCase();
  return /(?:^|[._\s-])(?:fg-selective|fg-optional|selective-|optional-|voiceover|\w+-vo\.bin)/i.test(sig);
}

/** Optional single files (language packs, bonus content) mirrored on several hosts sit in one subfolder per host. */
function byMirrorHost(crawlId: string, items: ExploreNode[]): ExploreNode[] {
  const hostKey = (n: ExploreNode) => {
    const origin = n.origin.kind === "matrix" ? n.origin.element : undefined;
    return (origin?.mirror_host || n.host || "other").toLowerCase();
  };
  const hosts = new Map<string, ExploreNode[]>();
  for (const n of items) hosts.set(hostKey(n), [...(hosts.get(hostKey(n)) ?? []), n]);
  if (hosts.size < 2) return items;
  return [...hosts.entries()]
    .sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))
    .map(([host, files]) => node(`${crawlId}/opt:${host}`, "folder", host, { kind: "none" }, {
      host, sub: plural(files.length, "file"), match: Math.max(...files.map((f) => f.match ?? 0)), children: files,
    }));
}

/** Parts of one archive are one choice, so they sit in one folder with one chance. */
function ratedPackages(crawlId: string, files: ExploreNode[]): ExploreNode[] {
  const packages = new Map<string, ExploreNode>();
  const out: ExploreNode[] = [];
  for (const n of files) {
    const el = n.origin.kind === "matrix" ? n.origin.element : undefined;
    if (!el?.is_multipart || !el.multipart_base) { out.push(n); continue; }
    let folder = packages.get(el.multipart_base);
    if (!folder) {
      folder = node(`${crawlId}/rated:${el.multipart_base}`, "folder", el.package_name || el.multipart_base, { kind: "none" }, {
        kind: n.kind, host: n.host, match: n.match, chance: n.chance, reasons: n.reasons, tag: n.tag, openByDefault: false,
      });
      packages.set(el.multipart_base, folder);
      out.push(folder);
    }
    folder.children.push(n);
    folder.sub = plural(folder.children.length, "part");
  }
  return out;
}

function crawlChildren(crawl: CrawlRecord, data: ExploreData): ExploreNode[] {
  const res = crawl.response;
  if (!res) return [];
  const detected: ExploreNode[] = [];
  const optionalItems: ExploreNode[] = [];
  const buttons: ExploreNode[] = [];
  const posts: ExploreNode[] = [];
  const other: ExploreNode[] = [];
  const rated: ExploreNode[] = [];

  // Option A nested grouping: payloadKey -> hostKey -> { files, optional, hasBest }
  type MirrorBucket = { host: string; children: ExploreNode[]; hasBest: boolean; maxMatch: number; expected: number; indices: Set<number> };
  const partCount = (m: MirrorBucket) => m.expected > m.indices.size
    ? `${m.indices.size} of ${m.expected} parts linked` : plural(m.children.length, "part");
  type PayloadBucket = {
    key: string;
    label: string;
    kind?: string;
    optional: boolean;
    mirrors: Map<string, MirrorBucket>;
  };
  const payloads = new Map<string, PayloadBucket>();
  const site = siteOf(crawl.url);

  // Nested structured collection folders (albums, galleries, S3 buckets, RSS feeds).
  const groupRootFolders: ExploreNode[] = [];
  const groupFolderByPath = new Map<string, ExploreNode>();
  const ensureGroupFolder = (segments: string[]): ExploreNode => {
    let parent: ExploreNode | null = null;
    let accum = "";
    for (const seg of segments) {
      accum = accum ? `${accum}/${seg}` : seg;
      let folder = groupFolderByPath.get(accum);
      if (!folder) {
        folder = node(`${crawl.id}/grp:${accum}`, "folder", seg, { kind: "none" }, {
          openByDefault: true,
          hot: true,
          match: 95,
          children: [],
        });
        groupFolderByPath.set(accum, folder);
        if (parent) parent.children.push(folder);
        else groupRootFolders.push(folder);
      }
      parent = folder;
    }
    return parent!;
  };

  const offered: ExploreNode[] = []; // download buttons the search found and left for the person to press
  for (const el of res.elements) {
    const n = elementNode(el, crawl, data);
    if (res.pick?.buttons?.includes(el.id)) {
      offered.push(n);
      continue;
    }
    if (isRated(el)) {
      rated.push(n); // already in order: the engine put the likeliest file first
      continue;
    }
    const isDead = Boolean(n.low && n.tag?.tone === "danger");
    if (el.is_best && !isDead) n.best = true;
    const opt = isOptionalRole(el);
    if (el.group_path && el.group_path.length > 0) {
      const targetFolder = ensureGroupFolder(el.group_path);
      targetFolder.children.push(n);
      continue;
    }
    if (el.is_multipart && (el.package_name || el.multipart_base)) {
      // The Rust ranker's logical group joins mirrors whose stems differ (`_--_` vs `_-_`).
      const label = el.package_name || el.multipart_base!;
      const key = el.logical_group_id || label;
      const mHost = (el.mirror_host || el.host || hostOf(el.target_url) || "mirror").toLowerCase();
      let payload = payloads.get(key);
      if (!payload) {
        payload = { key, label, kind: displayKind(el.file_kind), optional: opt, mirrors: new Map() };
        payloads.set(key, payload);
      }
      if (!opt) payload.optional = false;
      let mirror = payload.mirrors.get(mHost);
      if (!mirror) {
        mirror = { host: mHost, children: [], hasBest: false, maxMatch: 0, expected: 0, indices: new Set() };
        payload.mirrors.set(mHost, mirror);
      }
      if (el.is_best) mirror.hasBest = true;
      mirror.maxMatch = Math.max(mirror.maxMatch, n.match ?? 0);
      mirror.children.push(n);
      if (el.multipart_format === "linked_parts") {
        mirror.expected = Math.max(mirror.expected, el.multipart_total || 0);
        mirror.indices.add(el.multipart_part || 0);
      }
      continue;
    }
    // Detected = engine rated it highly (and not chrome noise), or real non-secondary file.
    const isFile = n.type === "file" || n.children.some((c) => c.id === `${n.id}${NAMED_FILE}`);
    const useful = !isDead && !el.is_chrome && (confirmedScore(el, crawl, data) != null || el.category === "high_utility" || (isFile && el.category !== "secondary" && el.score >= 60));
    if (useful) {
      if (opt) optionalItems.push(n);
      else detected.push(n);
    } else if (!el.is_chrome && ((n.type === "button" && el.score > 0) || el.is_shortlink || el.category === "candidate")) {
      buttons.push(n);
    } else if (!el.is_chrome && isPostLink(el, site)) {
      const twin = posts.findIndex((p) => p.url === n.url);
      if (twin < 0) posts.push(n);
      else if (n.label.length > posts[twin].label.length) posts[twin] = n;
    } else {
      other.push({ ...n, low: true });
    }
  }

  // Materialize Option A folders in ranked order (never unshift/reverse!).
  const coreFolders: ExploreNode[] = [];
  const optFolders: ExploreNode[] = [];
  for (const payload of payloads.values()) {
    const mirrorList = [...payload.mirrors.values()].sort((a, b) => {
      if (a.hasBest !== b.hasBest) return a.hasBest ? -1 : 1;
      if (b.maxMatch !== a.maxMatch) return b.maxMatch - a.maxMatch;
      if (b.children.length !== a.children.length) return b.children.length - a.children.length;
      return a.host.localeCompare(b.host);
    });

    let folderNode: ExploreNode;
    if (mirrorList.length === 1) {
      // Single hoster: keep direct part children under the package folder in ascending part order.
      const only = mirrorList[0];
      const sortedParts = [...only.children].sort((a, b) => {
        const pa = a.origin.kind === "matrix" && a.origin.element.multipart_part ? a.origin.element.multipart_part : Number.POSITIVE_INFINITY;
        const pb = b.origin.kind === "matrix" && b.origin.element.multipart_part ? b.origin.element.multipart_part : Number.POSITIVE_INFINITY;
        if (pa !== pb) return pa - pb;
        return a.label.localeCompare(b.label);
      });
      folderNode = node(`${crawl.id}/pkg:${payload.key}`, "folder", payload.label, { kind: "none" }, {
        kind: payload.kind,
        host: only.host,
        sub: partCount(only),
        match: only.maxMatch,
        best: only.hasBest && !payload.optional,
        openByDefault: !payload.optional,
        children: sortedParts,
      });
    } else {
      // Multi-hoster Option A: Payload folder -> one subfolder per file hoster!
      const mirrorFolders = mirrorList.map((m) => {
        const sortedParts = [...m.children].sort((a, b) => {
          const pa = a.origin.kind === "matrix" && a.origin.element.multipart_part ? a.origin.element.multipart_part : Number.POSITIVE_INFINITY;
          const pb = b.origin.kind === "matrix" && b.origin.element.multipart_part ? b.origin.element.multipart_part : Number.POSITIVE_INFINITY;
          if (pa !== pb) return pa - pb;
          return a.label.localeCompare(b.label);
        });
        return node(`${crawl.id}/pkg:${payload.key}/${m.host}`, "folder", m.host, { kind: "none" }, {
          kind: payload.kind,
          host: m.host,
          sub: partCount(m),
          match: m.maxMatch,
          best: m.hasBest && !payload.optional,
          tag: m.hasBest && !payload.optional ? { tone: "ok", text: "recommended mirror" } : undefined,
          children: sortedParts,
        });
      });
      const topMirror = mirrorList[0];
      folderNode = node(`${crawl.id}/pkg:${payload.key}`, "folder", payload.label, { kind: "none" }, {
        kind: payload.kind,
        sub: `${plural(mirrorList.length, "mirror")} · ${partCount(topMirror)}`,
        match: Math.max(...mirrorList.map((m) => m.maxMatch)),
        openByDefault: !payload.optional,
        hot: !payload.optional,
        children: mirrorFolders,
      });
    }

    if (payload.optional) optFolders.push(folderNode);
    else coreFolders.push(folderNode);
  }

  // Sort core folders & files descending without reversing engine order.
  coreFolders.sort((a, b) => {
    const aBest = a.best || a.children.some((c) => c.best) ? 1 : 0;
    const bBest = b.best || b.children.some((c) => c.best) ? 1 : 0;
    if (bBest !== aBest) return bBest - aBest;
    return (b.match ?? 0) - (a.match ?? 0);
  });
  optFolders.sort((a, b) => (b.match ?? 0) - (a.match ?? 0));

  // Finalize structured group folders: preserve track_number order and attach counts.
  const finalizeGroupFolder = (folder: ExploreNode): number => {
    let count = 0;
    folder.children.sort((a, b) => {
      const aFolder = a.type === "folder" ? 1 : 0;
      const bFolder = b.type === "folder" ? 1 : 0;
      if (aFolder !== bFolder) return bFolder - aFolder;
      const aTrack = a.origin.kind === "matrix" && typeof a.origin.element.track_number === "number"
        ? a.origin.element.track_number : Number.POSITIVE_INFINITY;
      const bTrack = b.origin.kind === "matrix" && typeof b.origin.element.track_number === "number"
        ? b.origin.element.track_number : Number.POSITIVE_INFINITY;
      if (aTrack !== bTrack) return aTrack - bTrack;
      return a.label.localeCompare(b.label);
    });
    for (const child of folder.children) {
      count += child.type === "folder" ? finalizeGroupFolder(child) : 1;
    }
    folder.sub = plural(count, "item");
    return count;
  };
  groupRootFolders.forEach(finalizeGroupFolder);

  const detectedOrdered = [...groupRootFolders, ...coreFolders, ...detected];
  const optionalOrdered = [...optFolders, ...byMirrorHost(crawl.id, optionalItems)];

  // High-confidence matches (>= PROMISING_MATCH) stay expanded and starred;
  // only star a fallback item when Rust ranker did not already mark a winner.
  const PROMISING_MATCH = 65;
  // Once files were rated against a request, a star means "the one you asked for".
  if (rated.length) for (const n of [...detectedOrdered, ...detectedOrdered.flatMap((d) => d.children)]) n.best = false;
  const alreadyStarred = rated.length > 0 || detectedOrdered.some((n) => n.best || n.children.some((c) => c.best));
  if (!alreadyStarred) {
    const ranked = [...detectedOrdered, ...buttons].sort((a, b) => (b.match ?? 0) - (a.match ?? 0));
    if (ranked[0] && (ranked[0].match ?? 0) >= PROMISING_MATCH) ranked[0].best = true;
  }

  const primaryItems = detectedOrdered.length ? detectedOrdered : buttons.slice(0, 5);
  const primaryTopMatch = primaryItems.reduce((m, item) => Math.max(m, item.match ?? 0), 0);
  const primaryPromising = detectedOrdered.length > 0 || primaryTopMatch >= PROMISING_MATCH;
  const secondaryButtons = detectedOrdered.length ? buttons : buttons.slice(5);

  const group = (key: string, label: string, items: ExploreNode[], extra: Partial<ExploreNode> = {}) =>
    items.length ? [node(`${crawl.id}/g:${key}`, "group", label, { kind: "none" }, { children: items, ...extra })] : [];
  const tryThese = group("offered", "Download buttons you can try", offered, { openByDefault: true, hot: true });
  if (rated.length) {
    const { label, shown, rest } = ratedGroups(ratedPackages(crawl.id, rated));
    return [
      ...group("rated", label, shown, { openByDefault: true, hot: true }),
      ...tryThese,
      ...group("rated-rest", "Other files found", rest, { low: true, openByDefault: false }),
      ...group("detected", "Everything else on this page", [...detectedOrdered, ...optionalOrdered, ...buttons, ...posts, ...other], { low: true, openByDefault: false }),
    ];
  }
  const vis = classifyCrawlVisibility(detectedOrdered.length > 0, primaryTopMatch, buttons.length > 0);
  const hasConfident = offered.length > 0 || vis.recommended;
  const fallbackLabel = vis.headingLabel;
  let surfacedOther: ExploreNode[] = [];
  let remainingOther = other;
  if (!hasConfident && !posts.length && other.length) {
    const isMediaPic = (n: ExploreNode) =>
      n.kind === "pictures" || (n.origin.kind === "matrix" && (n.origin.element.file_kind === "pictures" || n.origin.element.payload_role === "page_media"));
    const eligible = other
      .filter((n) => n.origin.kind === "matrix" && !n.origin.element.is_chrome && (n.followable || n.type === "file"))
      .sort((a, b) => Number(isMediaPic(a)) - Number(isMediaPic(b)) || (b.match ?? 0) - (a.match ?? 0));
    let chosen: ExploreNode[] = [];
    if (!primaryItems.length) {
      chosen = eligible.slice(0, 40);
    } else {
      // Even when a few stray `candidate` items (e.g. poster images or homepage links) exist,
      // never bury a repeated external-host cluster (>= 3 links) inside collapsed Other links.
      // Rank non-picture links and larger clusters first so screenshots never displace real routes.
      const hostCounts = new Map<string, number>();
      for (const n of eligible) {
        const h = n.host || "";
        if (h && siteOf(n.url) !== site && !isMediaPic(n)) hostCounts.set(h, (hostCounts.get(h) ?? 0) + 1);
      }
      const clusterHosts = new Set([...hostCounts].filter(([, count]) => count >= 3).map(([h]) => h));
      if (clusterHosts.size) {
        chosen = eligible
          .filter((n) => clusterHosts.has(n.host || "") && !isMediaPic(n))
          .sort((a, b) => (hostCounts.get(b.host || "") ?? 0) - (hostCounts.get(a.host || "") ?? 0) || (b.match ?? 0) - (a.match ?? 0))
          .slice(0, 40);
      }
    }
    if (chosen.length) {
      const picked = new Set(chosen.map((n) => n.id));
      surfacedOther = chosen.map((n) => ({ ...n, low: false }));
      remainingOther = other.filter((n) => !picked.has(n.id));
    }
  }
  return [
    ...tryThese,
    ...group("detected", fallbackLabel, primaryItems, {
      openByDefault: primaryPromising || !hasConfident,
      hot: primaryPromising,
      low: false,
    }),
    ...group("fallback", "No confident download detected — links found", surfacedOther, {
      openByDefault: true,
      hot: false,
      low: false,
    }),
    ...group("optional", "Optional & Language Packs", optionalOrdered, { low: true, openByDefault: false }),
    ...group("buttons", "Possible buttons", secondaryButtons, { low: true, openByDefault: false }),
    // An index or listing page has no downloads of its own, only posts that do:
    // show those open so the next step (double-click to explore one) is obvious.
    ...group("posts", detectedOrdered.length || buttons.length ? "Pages on this site" : "Pages on this site — open one to find its downloads", posts,
      { openByDefault: !detectedOrdered.length && !primaryPromising, low: detectedOrdered.length > 0 || primaryPromising }),
    ...group("other", "Other links", remainingOther, { low: true, openByDefault: false }),
  ];
}

function crawlNode(crawl: CrawlRecord, data: ExploreData): ExploreNode {
  const res = crawl.response;
  const meta = res
    ? [plural(res.total_elements, "link"), res.ads_stripped ? `${res.ads_stripped} ads removed` : "", res.used_headless ? "opened in browser" : "",
       res.has_countdown_timer ? "has a countdown" : ""].filter(Boolean).join(" · ")
    : undefined;
  return node(`crawl:${crawl.id}`, "source", res?.title || hostOf(crawl.url) || crawl.url, { kind: "crawl", crawlId: crawl.id }, {
    sub: shortUrl(crawl.url), url: crawl.url, host: hostOf(crawl.url), via: "Explored", meta,
    busy: crawl.loading ? data.progress?.[crawl.id] ?? (crawl.headless ? "Opening in browser…" : "Exploring…") : undefined,
    tag: crawl.error ? { tone: "danger", text: crawl.error } : undefined,
    stuck: !crawl.loading && res?.gate_type !== "login_gate" && Boolean(crawl.error || res?.gated || (res && !res.elements.length)),
    children: crawlChildren(crawl, data),
  });
}

/* ── Browser captures and pasted links ─────────────────────── */

/** High enough that a row is worth showing without being asked. */
export const HOT_MATCH = 85;

/**
 * One row per captured page: the extension sends a batch per request burst,
 * so the same page arrives many times. Requests are merged by address, and
 * the ones the engine marked as noise (bot challenges, analytics, ads) go into
 * a collapsed "Other requests" group instead of competing with real files.
 */
function captureNodes(batches: CaptureBatch[]): { at: number; node: ExploreNode }[] {
  const pages = new Map<string, CaptureBatch[]>();
  for (const b of batches) {
    const key = b.page_url || b.page_origin;
    pages.set(key, [...(pages.get(key) ?? []), b]);
  }
  return [...pages].map(([page, group]) => {
    const byUrl = new Map<string, ExploreNode>();
    const noise: ExploreNode[] = [];
    for (const batch of group) {
      batch.candidates.forEach((c, index) => {
        const name = c.filename || leafName(c.url) || shortUrl(c.url);
        const n = node(`c:${batch.batch_id}:${c.candidate_id ?? index}`, "file", name, { kind: "capture", batchId: batch.batch_id, candidate: c, index }, {
          url: c.url, host: hostOf(c.url), kind: displayKind(c.file_kind), ext: extensionOf(name) || (c.mime?.split("/")[1] ?? ""),
          size: c.size ?? null, match: c.confidence != null ? Math.round(c.confidence * 100) : undefined,
          tag: c.noise ? { tone: "muted", text: c.noise } : undefined,
          addedAt: batch.created_at * 1000,
        });
        if (c.noise) { n.low = true; noise.push(n); return; }
        const prev = byUrl.get(c.url);
        if (!prev || (n.match ?? 0) > (prev.match ?? 0)) byUrl.set(c.url, n);
      });
    }
    const files = [...byUrl.values()].sort((x, y) => (y.match ?? 0) - (x.match ?? 0));
    if (files[0]) files[0].best = true;
    const children = noise.length
      ? [...files, node(`capture:${page}/noise`, "group", "Other requests", { kind: "none" }, { children: noise, low: true })]
      : files;
    const imported = group.every((b) => b.state === "imported");
    return {
      at: Math.max(...group.map((b) => b.created_at)) * 1000,
      node: node(`capture:${page}`, "source", hostOf(page) || "Browser capture", { kind: "none" }, {
        sub: shortUrl(page), url: page, host: hostOf(page), via: "Captured", children,
        batchIds: group.map((b) => b.batch_id),
        meta: `${plural(files.length, "file")}${noise.length ? ` · ${noise.length} other` : ""} from your browser`,
        tag: imported ? { tone: "ok", text: "imported" } : undefined,
      }),
    };
  });
}

/** Rows without their own time take the time their page was found. */
function inheritAddedAt(n: ExploreNode, at: number | undefined): void {
  if (n.addedAt == null) n.addedAt = at;
  else if (n.type === "source") at = n.addedAt;
  for (const c of n.children) inheritAddedAt(c, n.addedAt ?? at);
}

/** Siblings with the same name get their distinguishing path as a hint. */
function disambiguate(n: ExploreNode): void {
  const byLabel = new Map<string, ExploreNode[]>();
  for (const c of n.children) if (c.url) byLabel.set(c.label, [...(byLabel.get(c.label) ?? []), c]);
  for (const same of byLabel.values()) {
    if (same.length < 2) continue;
    for (const c of same) {
      if (c.sub) continue;
      try {
        const u = new URL(c.url!);
        const dirs = u.pathname.split("/").filter(Boolean).slice(0, -1);
        c.sub = `${u.hostname.replace(/^www\./, "")}/${dirs.slice(-2).join("/")}${u.search ? " " + u.search.slice(0, 24) : ""}`;
      } catch { c.sub = c.url; }
    }
  }
}

/** Marks every node that is, or contains, a high-scoring real download. */
function markHot(n: ExploreNode): boolean {
  const self = !n.low && n.type !== "group" && n.type !== "source" && (n.match ?? 0) >= HOT_MATCH;
  let child = false;
  for (const c of n.children) if (markHot(c) && !c.low) child = true;
  n.hot = self || child;
  return n.hot;
}

function entryNodes(entries: LinkGrabberEntry[], terminalNodes?: Record<string, string>): ExploreNode[] {
  const bySource = new Map<string, LinkGrabberEntry[]>();
  for (const e of entries) {
    const key = e.source_context || e.source || "Pasted links";
    bySource.set(key, [...(bySource.get(key) ?? []), e]);
  }
  return [...bySource].map(([source, list]) =>
    node(`entries:${source}`, "source", source === "clipboard" ? "From clipboard" : source, { kind: "none" }, {
      via: "Pasted", meta: plural(list.length, "link"),
      children: list.map((e) => {
        const url = e.normalized_url || e.url;
        const name = e.title || leafName(url);
        const kind = displayKind(e.file_kind);
        const id = `e:${e.id}`;
        const checkedTerminal = terminalNodes?.[id];
        const isFile = kind !== "other";
        const followable = !isFile && !checkedTerminal && isHttpUrl(url);
        return node(id, isFile ? "file" : "link", name || shortUrl(url), { kind: "entry", entry: e }, {
          url, host: hostOf(url), kind: isFile ? kind : undefined, ext: extensionOf(name), addedAt: e.created_at * 1000,
          followable,
          terminalReason: checkedTerminal ?? (!isFile && !followable ? "Cannot follow non-HTTP link" : undefined),
          tag: checkedTerminal ? { tone: "muted", text: "final" }
            : e.state === "failed" ? { tone: "danger", text: e.error || "failed" }
            : undefined,
        });
      }),
    }));
}

/** Walks every node, including ones attached during the walk. */
export function walk(nodes: ExploreNode[], visit: (n: ExploreNode, parent: ExploreNode | null) => void, parent: ExploreNode | null = null) {
  for (const n of nodes) {
    visit(n, parent);
    walk(n.children, visit, n);
  }
}

/** Newest first: captures and explored pages interleave by time. */
export function buildTree(data: ExploreData): ExploreNode[] {
  const roots: { at: number; node: ExploreNode }[] = [];
  const rootTimes = new Map<string, number>();
  const followed = new Map<string, ExploreNode[]>();
  for (const crawl of data.crawls) {
    const n = crawlNode(crawl, data);
    if (crawl.parentId) followed.set(crawl.parentId, [...(followed.get(crawl.parentId) ?? []), n]);
    else roots.push({ at: crawl.startedAt, node: n });
  }
  roots.push(...captureNodes(data.batches));
  roots.forEach((r) => rootTimes.set(r.node.id, r.at));
  const tree = [...roots.sort((a, b) => b.at - a.at).map((r) => r.node), ...entryNodes(data.entries, data.terminalNodes)];
  // A crawl started by following a row hangs under that row, so a multi-step
  // path (page → button → mirror page → file) reads top to bottom.
  // Always keep a row carrying a user-initiated child crawl visible and open.
  if (followed.size) walk(tree, (n) => {
    const kids = followed.get(n.id);
    if (kids) {
      n.children.push(...kids);
      n.openByDefault = true;
      n.low = false;
    }
  });
  nameByRelease(tree, data.crawls);
  tree.forEach(markHot);
  for (const root of tree) inheritAddedAt(root, root.addedAt ?? rootTimes.get(root.id));
  walk(tree, disambiguate);
  return tree;
}
