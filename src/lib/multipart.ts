/**
 * Single source of truth for multi-part archive detection, filename normalization,
 * and generic multi-part collection partitioning across Downloads, History, and Link Grabber.
 */
import { detectProvider } from "./providerDetection.ts";
import { bestPackageTitle, RE_SITE_TAG } from "./titleScorer.ts";

export interface MultiPartInfo {
  base: string;
  part: number;
  ext: string;
}

export type PackageKind = "archive" | "collection";
export type CollectionSubtype =
  | "album"
  | "playlist"
  | "series"
  | "gallery"
  | "folder"
  | "feed"
  | "collection";

export interface MultiPartPackage<T> {
  key: string;
  name: string;
  provider: string;
  kind: PackageKind;
  subtype?: CollectionSubtype;
  items: T[];
}

export interface PartitionedItems<T> {
  packages: MultiPartPackage<T>[];
  standalone: T[];
}

/**
 * Extracts and sanitizes valid HTTP and HTTPS URLs from multi-line text, HTML snippets,
 * and comma/semicolon/whitespace-separated lists.
 */
export function extractUrls(text: string): string[] {
  if (!text || typeof text !== "string") return [];
  const seen = new Set<string>();
  const results: string[] = [];

  // Match href="..." or href='...'
  const hrefRegex = /href=["'](https?:\/\/[^"'>]+)["']/gi;
  let match: RegExpExecArray | null;
  while ((match = hrefRegex.exec(text)) !== null) {
    const u = match[1].trim();
    if (!seen.has(u)) {
      seen.add(u);
      results.push(u);
    }
  }

  // Match standard standalone http:// or https:// URLs
  const urlRegex = /https?:\/\/[^\s<>"',;()[\]{}|\\^`]+/gi;
  while ((match = urlRegex.exec(text)) !== null) {
    let u = match[0].trim();
    // Strip trailing punctuation often caught in sentences
    u = u.replace(/[.,:;!?)]+$/, "");
    if (u && !seen.has(u)) {
      seen.add(u);
      results.push(u);
    }
  }

  return results;
}

/**
 * Parses a filename or URL path into base name, part number, and archive extension.
 * Supports .part01.rar, .001, .r00, .z01, and standard web/archive patterns.
 */
export function detectMultiPart(rawNameOrUrl: string): MultiPartInfo | null {
  if (!rawNameOrUrl) return null;

  // Extract clean filename if a full URL or path was passed
  let filename = rawNameOrUrl.trim();
  try {
    if (filename.includes("/") || filename.includes("\\")) {
      const parts = filename.split(/[/\\]/);
      filename = parts[parts.length - 1].split("?")[0].split("#")[0] || filename;
    }
  } catch {
    // Keep original filename
  }

  // standard .part01.rar, .part1.zip, .part002.7z
  let m = filename.match(/^(.+?)[._-]part(\d+)\.(rar|7z|zip)$/i);
  if (m) return { base: m[1], part: parseInt(m[2], 10), ext: m[3].toLowerCase() };

  // split archives .001, .002, etc.
  m = filename.match(/^(.+?)\.(\d{3})$/i);
  if (m) return { base: m[1], part: parseInt(m[2], 10), ext: m[2] };

  // classic RAR volumes .r00, .r01 (.rar is part 1, .r00 is part 2)
  m = filename.match(/^(.+?)\.r(\d{2,})$/i);
  if (m) return { base: m[1], part: parseInt(m[2], 10) + 2, ext: `r${m[2]}`.toLowerCase() };

  // classic 7z / zip split volumes .z01, .z02
  m = filename.match(/^(.+?)\.z(\d{2,})$/i);
  if (m) return { base: m[1], part: parseInt(m[2], 10), ext: `z${m[2]}`.toLowerCase() };

  // trailing part designation before extension: archive_part1.rar, game.part.1.rar
  m = filename.match(/^(.+?)[._-]part[._-]?(\d+)\.([a-z0-9]+)$/i);
  if (m && ["rar", "7z", "zip", "tar", "iso"].includes(m[3].toLowerCase())) {
    return { base: m[1], part: parseInt(m[2], 10), ext: m[3].toLowerCase() };
  }

  return null;
}

/**
 * Strips release group prefixes/suffixes, site URLs, domain tags, unicode hyphens,
 * and normalizes whitespace into a human-readable folder / package name.
 */
export function normalizePackageName(base: string): string {
  if (!base) return "Package";
  let s = base.replace(/[\u2010-\u2015\u2212\ufffd]+/g, " - ");
  s = s.replace(RE_SITE_TAG, " ");
  s = s.replace(/(?:[-_ ]+)?(?:www\.)?[a-z0-9-]+\.(?:com|org|site|net|to|cr|is|ru|su|co)(?:[-_ ]+)?/gi, " ");
  s = s.replace(/[_]+/g, " ");
  s = s.replace(/[-]{2,}/g, " ");
  const cleaned = s.trim().replace(/^[-_ ]+|[-_ ]+$/g, "");
  return cleaned || base;
}

/**
 * Sanitizes a package name for use as a folder name, preventing directory traversal
 * and illegal filesystem characters.
 */
export function sanitizePackageFolderName(name: string): string {
  if (!name) return "Package";
  // Strip null bytes and illegal path characters: / \ : * ? " < > |
  let sanitized = name.replace(/[\x00/\\:*?"<>|]/g, "_");
  // Prevent directory traversal (../ or ..\)
  sanitized = sanitized.replace(/\.{2,}/g, ".");
  sanitized = sanitized.trim().replace(/^[\. ]+|[\. ]+$/g, "");
  return sanitized || "Package";
}

/**
 * Determines whether a URL or filename represents a multipart archive part,
 * returning the sanitized package subfolder name if detected.
 */
export function getMultiPartFolder(rawNameOrUrl: string): string | null {
  const info = detectMultiPart(rawNameOrUrl);
  if (!info) return null;
  const pkgName = normalizePackageName(info.base);
  return sanitizePackageFolderName(pkgName);
}

const COLLECTION_SUBTYPES = new Set<CollectionSubtype>([
  "album",
  "playlist",
  "series",
  "gallery",
  "folder",
  "feed",
  "collection",
]);

function parseCollectionKeyMeta(rawKey: string): { subtype: CollectionSubtype; fallbackTitle: string } | null {
  const key = rawKey.trim();
  if (!key.toLowerCase().startsWith("collection:")) return null;
  const body = key.slice("collection:".length);
  const parts = body.split(":");
  if (
    parts.length >= 3 &&
    COLLECTION_SUBTYPES.has(parts[0].toLowerCase() as CollectionSubtype) &&
    /^[0-9a-f]{8}$/i.test(parts[1])
  ) {
    const subtype = parts[0].toLowerCase() as CollectionSubtype;
    const slug = parts.slice(2).join(":");
    return { subtype, fallbackTitle: slug.replace(/[-_]+/g, " ").trim() || "Collection" };
  }
  const sepIdx = body.indexOf("::");
  if (sepIdx >= 0) {
    const artist = body.slice(0, sepIdx).trim();
    const album = body.slice(sepIdx + 2).trim();
    if (artist && album) return { subtype: "album", fallbackTitle: `${artist} — ${album}` };
    return { subtype: "album", fallbackTitle: album || artist || "Album" };
  }
  return { subtype: "collection", fallbackTitle: body.replace(/[._-]+/g, " ").trim() || "Collection" };
}

function packageKeyDisplayBase(rawKey: string, destinations: Array<string | undefined>): string {
  const parsedCol = parseCollectionKeyMeta(rawKey);
  let body = parsedCol ? parsedCol.fallbackTitle : rawKey.trim();
  if (!parsedCol) {
    const colonIdx = body.indexOf(":");
    if (colonIdx > 0 && !/^[A-Za-z]:[/\\]/.test(body)) {
      body = body.slice(colonIdx + 1);
    }
  }
  const normalizedBody = body.replace(/[._-]+/g, " ").trim();
  for (const dest of destinations) {
    const cleanDest = (dest || "").replace(/[/\\]+$/, "");
    if (!cleanDest) continue;
    const leaf = cleanDest.split(/[/\\]/).pop() || "";
    if (leaf && leaf.toLowerCase() === normalizedBody.toLowerCase()) {
      return leaf;
    }
  }
  return normalizedBody || rawKey;
}

/**
 * Generic multi-part partitioner: groups items belonging to the same engine packageKey
 * or host & multi-part archive into unified packages. Single-item buckets stay standalone.
 * When `groupRelatedFiles` is enabled (default), companion files sharing the package's
 * base name on the same host or residing in the package's dedicated subfolder are folded
 * into the package so they only appear inside the package folder.
 */
export function partitionMultiPartItems<T extends {
  name: string;
  url?: string;
  provider?: string;
  destination?: string;
  packageKey?: string | null;
  packageName?: string | null;
  packageKind?: PackageKind | null;
  collectionSubtype?: CollectionSubtype | null;
  packagePartNumber?: number | null;
}>(
  items: T[],
  sortItemsFn?: (list: T[]) => T[],
  options?: { groupRelatedFiles?: boolean }
): PartitionedItems<T> {
  const sorted = sortItemsFn ? sortItemsFn(items) : items;
  const groupRelated = options?.groupRelatedFiles ?? true;
  const packageBuckets = new Map<string, {
    provider: string;
    baseName: string;
    explicitKey: boolean;
    kind: PackageKind;
    subtype?: CollectionSubtype;
    rawBases: Set<string>;
    items: T[];
  }>();
  const standalone: T[] = [];

  for (const item of sorted) {
    const explicitPkg = (item.packageKey || "").trim();
    const multi = detectMultiPart(item.name) || (item.url ? detectMultiPart(item.url) : null);
    if (explicitPkg) {
      const prov = detectProvider(item.url || "", item.provider);
      const pkgKey = `pkg::${explicitPkg}`;
      const existing = packageBuckets.get(pkgKey);
      const colMeta = parseCollectionKeyMeta(explicitPkg);
      const isCol = item.packageKind === "collection" || colMeta !== null;
      const explicitName = (item.packageName || "").trim();
      const baseName =
        existing?.baseName ||
        explicitName ||
        (multi && !isCol ? normalizePackageName(multi.base) : packageKeyDisplayBase(explicitPkg, [item.destination]));
      const subtype = existing?.subtype || item.collectionSubtype || colMeta?.subtype;
      const bucket = existing || {
        provider: prov,
        baseName,
        explicitKey: true,
        kind: isCol ? "collection" : "archive",
        subtype: isCol ? subtype || "collection" : undefined,
        rawBases: new Set<string>(),
        items: [],
      };
      if (explicitName && (!existing || existing.baseName === colMeta?.fallbackTitle)) {
        bucket.baseName = explicitName;
      }
      if (multi && !isCol) bucket.rawBases.add(multi.base.toLowerCase());
      bucket.rawBases.add(baseName.toLowerCase());
      bucket.items.push(item);
      packageBuckets.set(pkgKey, bucket);
    } else if (multi) {
      const prov = detectProvider(item.url || "", item.provider);
      const pkgName = normalizePackageName(multi.base);
      const pkgKey = `${prov}::${pkgName.toLowerCase()}`;
      const bucket = packageBuckets.get(pkgKey) || {
        provider: prov,
        baseName: pkgName,
        explicitKey: false,
        kind: "archive" as PackageKind,
        rawBases: new Set<string>(),
        items: [],
      };
      bucket.rawBases.add(multi.base.toLowerCase());
      bucket.rawBases.add(pkgName.toLowerCase());
      bucket.items.push(item);
      packageBuckets.set(pkgKey, bucket);
    } else {
      standalone.push(item);
    }
  }

  const packages: MultiPartPackage<T>[] = [];
  const packageMeta: Array<{ pkg: MultiPartPackage<T>; rawBases: Set<string>; folderPaths: Set<string> }> = [];
  for (const [pkgKey, bucket] of packageBuckets.entries()) {
    if (bucket.items.length > 1) {
      const persistedName = bucket.items.map((i) => (i.packageName || "").trim()).find(Boolean);
      if (persistedName) {
        bucket.baseName = persistedName;
      } else if (bucket.explicitKey) {
        const refreshedBase = packageKeyDisplayBase(
          pkgKey.slice("pkg::".length),
          bucket.items.map((i) => i.destination)
        );
        if (refreshedBase) bucket.baseName = refreshedBase;
      }
      const partNames = bucket.items.map((i) => i.name);
      const cleanName = bucket.kind === "collection"
        ? bucket.baseName
        : bestPackageTitle(partNames, bucket.baseName);
      const orderedItems = bucket.items.some((i) => typeof i.packagePartNumber === "number")
        ? [...bucket.items].sort((a, b) => (a.packagePartNumber ?? 999999) - (b.packagePartNumber ?? 999999))
        : bucket.items;
      const pkg: MultiPartPackage<T> = {
        key: pkgKey,
        name: cleanName,
        provider: bucket.provider,
        kind: bucket.kind,
        subtype: bucket.subtype,
        items: orderedItems,
      };
      const expectedFolder = sanitizePackageFolderName(bucket.baseName).toLowerCase();
      const folderPaths = new Set<string>();
      for (const part of bucket.items) {
        const dest = (part.destination || "").replace(/[/\\]+$/, "");
        if (!dest) continue;
        const leaf = dest.split(/[/\\]/).pop()?.toLowerCase() || "";
        if (leaf && (leaf === expectedFolder || bucket.rawBases.has(leaf))) {
          folderPaths.add(dest.toLowerCase());
        }
      }
      packages.push(pkg);
      packageMeta.push({ pkg, rawBases: bucket.rawBases, folderPaths });
    } else {
      standalone.push(...bucket.items);
    }
  }

  if (!groupRelated || packageMeta.length === 0 || standalone.length === 0) {
    return { packages, standalone };
  }

  const remainingStandalone: T[] = [];
  for (const item of standalone) {
    const prov = detectProvider(item.url || "", item.provider);
    const lowerName = (item.name || "").trim().toLowerCase();
    const itemDest = (item.destination || "").replace(/[/\\]+$/, "").toLowerCase();
    const matched = packageMeta.find(({ pkg, rawBases, folderPaths }) => {
      if (itemDest && folderPaths.has(itemDest)) return true;
      // Never fold unrelated standalone files into a collection by filename prefix alone.
      if (pkg.kind === "collection") return false;
      if (pkg.provider !== prov) return false;
      for (const base of rawBases) {
        if (!base) continue;
        if (
          lowerName.startsWith(`${base}.`) ||
          lowerName.startsWith(`${base}_`) ||
          lowerName.startsWith(`${base}-`) ||
          lowerName.startsWith(`${base} `)
        ) {
          return true;
        }
      }
      return false;
    });
    if (matched) {
      matched.pkg.items.push(item);
    } else {
      remainingStandalone.push(item);
    }
  }

  return { packages, standalone: remainingStandalone };
}
