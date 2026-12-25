// Which downloads and links "Preview contents" can work on, and the parts it needs, in order.
import { detectMultiPart } from "../lib/multipart.ts";
import type { DownloadWithHistory } from "./types.ts";

const ARCHIVE = /\.(?:zip|rar|7z|cbz|cbr|cb7|r\d{2}|z\d{2}|\d{3})$/i;

const leaf = (value: string): string => {
  const path = value.split(/[?#]/)[0].split(/[/\\]/).pop() ?? "";
  try { return decodeURIComponent(path); } catch { return path; }
};

/** The archive file name among what is known about a link (its label, hint or address). */
export const archiveName = (...known: (string | null | undefined)[]): string | undefined =>
  known.map((value) => leaf(value ?? "").trim()).find((name) => ARCHIVE.test(name));

/** "game.rar" of a game.r00 set and "game.part1.rar" both belong to "game". */
const setOf = (name: string): string => (detectMultiPart(name)?.base ?? name.replace(/\.[^.]+$/, "")).toLowerCase();

/** The parts of the one archive `items` hold, in reading order; null when they are not one archive. */
export function archiveParts<T>(items: T[], nameOf: (item: T) => string | undefined): T[] | null {
  const named = items.map((item) => ({ item, name: nameOf(item) }));
  if (!named.length || named.some((n) => !n.name)) return null;
  if (new Set(named.map((n) => setOf(n.name!))).size > 1) return null;
  if (named.length > 1 && !named.some((n) => detectMultiPart(n.name!))) return null;
  // The .zip of a .z01 set is its last part; the .rar of a .r00 set is its first.
  const order = (name: string) => detectMultiPart(name)?.part ?? (/\.zip$/i.test(name) && named.length > 1 ? Infinity : 1);
  const sorted = [...named].sort((a, b) => order(a.name!) - order(b.name!));
  return sorted.filter((n, i) => i === 0 || n.name!.toLowerCase() !== sorted[i - 1].name!.toLowerCase()).map((n) => n.item);
}

/** The other parts of `item`'s archive among `all`, with `item`; just `item` when it is whole by itself. */
export function withSiblings<T>(item: T, all: T[], nameOf: (item: T) => string | undefined, sameGroup: (a: T, b: T) => boolean): T[] | null {
  const name = nameOf(item);
  if (!name) return null;
  const siblings = all.filter((other) => { const n = nameOf(other); return other === item || (n && sameGroup(item, other) && setOf(n) === setOf(name)); });
  return archiveParts(siblings.length ? siblings : [item], nameOf) ?? [item];
}

/** Downloads to preview for a menu's targets. An unpacked download has a folder to open instead. */
export function previewTasks(targets: DownloadWithHistory[], all: DownloadWithHistory[] = targets): DownloadWithHistory[] | null {
  if (!targets.length || targets.some((d) => d.extractedDirectory)) return null;
  const nameOf = (d: DownloadWithHistory) => archiveName(d.name);
  if (targets.length > 1) return archiveParts(targets, nameOf);
  return withSiblings(targets[0], all, nameOf, (a, b) => Boolean(a.packageKey) && a.packageKey === b.packageKey);
}

/** One part of several was all there was to read. */
export const isLonePart = (name: string, parts: number): boolean => parts === 1 && Boolean(detectMultiPart(name));

const REASONS: Record<string, string> = {
  names_locked: "The file names are locked with a password, so they can't be shown before unpacking.",
  host_scrambles: "This host encrypts its files, so they can't be read before downloading.",
  no_partial: "This site only sends whole files, so the contents can't be read before downloading.",
  host_wait: "This host wants a CAPTCHA, a wait or a sign-in first, so the contents can't be read before downloading.",
  page: "This link opens a web page, not the file itself. Follow it first, then preview the file it leads to.",
  folder: "This link holds several files. Preview one of them instead.",
  no_direct_link: "This host didn't give a link to the file.",
  not_archive: "This isn't a ZIP, RAR or 7z archive.",
  unreadable: "The list of files couldn't be read. A part may be missing or damaged.",
  too_slow: "The site took too long to answer.",
  unreachable: "The file couldn't be reached.",
};
export const previewProblem = (code: string): string => REASONS[code] ?? REASONS.unreachable;
