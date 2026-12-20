// Explore's search language. Words match anything a row shows; filters narrow by
// one property. Everything must match, "-" excludes, quotes keep words together:
//   ubuntu iso -beta host:archive.org size:>500mb "release candidate"
// An unknown filter ("foo:bar") is treated as plain text, so a pasted address works.
import { KINDS } from "../../../lib/fileKinds.ts";
import type { ExploreNode } from "./exploreModel.ts";

/** Facts about a row the tree does not hold itself. */
export interface SearchProbe {
  queued?: (n: ExploreNode) => boolean;
  selected?: (n: ExploreNode) => boolean;
  fresh?: (n: ExploreNode) => boolean;
}
export type Matcher = (n: ExploreNode, probe?: SearchProbe) => boolean;
export interface CompiledSearch {
  matches: Matcher;
  /** Names the row itself, so what lies under a matching page stays visible. */
  textOnly: boolean;
  empty: boolean;
}

/** Filters offered in the search bar's help menu. */
export const SEARCH_HELP: { insert: string; what: string }[] = [
  { insert: "type:", what: "type:video, type:archives" },
  { insert: "ext:", what: "ext:mkv or ext:zip,rar" },
  { insert: "host:", what: "host:gofile.io" },
  { insert: "size:>", what: "size:>500mb, size:<2gb, size:10-50mb" },
  { insert: "match:>", what: "match:>80 (how likely it is)" },
  { insert: "url:", what: "url:part-of-the-address" },
  { insert: "via:", what: "via:explored, captured or pasted" },
  { insert: "added:<", what: "added:<2h, added:>3d" },
  { insert: "is:", what: "is:best, new, queued, selected, file, page, link, failed, low" },
  { insert: "-", what: "-word leaves matches out" },
  { insert: "\"\"", what: "\"exact words\"" },
];

const UNITS: Record<string, number> = { "": 1024 ** 2, b: 1, k: 1024, kb: 1024, m: 1024 ** 2, mb: 1024 ** 2, g: 1024 ** 3, gb: 1024 ** 3, t: 1024 ** 4, tb: 1024 ** 4 };
const AGES: Record<string, number> = { "": 3_600_000, m: 60_000, min: 60_000, h: 3_600_000, d: 86_400_000, w: 604_800_000 };

/** "500mb" → bytes. Without a unit, sizes are megabytes and ages are hours. */
function amount(text: string, units: Record<string, number>): number | null {
  const found = /^(\d+(?:\.\d+)?)([a-z]*)$/.exec(text.trim());
  if (!found || !(found[2] in units)) return null;
  return Number(found[1]) * units[found[2]];
}

/** ">80", "<=2gb", "10-50mb" or a bare value (meaning "at least"). */
function range(text: string, units: Record<string, number>): ((value: number) => boolean) | null {
  const compare = /^(>=|<=|>|<|=)?(.+)$/.exec(text);
  if (!compare) return null;
  const [, op, body] = compare;
  const span = !op && /^([\d.]+)([a-z]*)-([\d.]+[a-z]*)$/.exec(body);
  if (span) {
    const unit = span[2] || /[a-z]*$/.exec(span[3])![0];
    const low = amount(span[1] + unit, units), high = amount(span[3], units);
    return low === null || high === null ? null : (v) => v >= low && v <= high;
  }
  const limit = amount(body, units);
  if (limit === null) return null;
  if (op === "<") return (v) => v < limit;
  if (op === "<=") return (v) => v <= limit;
  if (op === ">") return (v) => v > limit;
  if (op === "=") return (v) => v === limit;
  return (v) => v >= limit;
}

const searchable = (n: ExploreNode) =>
  [n.label, n.url, n.host, n.sub, n.meta, n.ext, n.kind && KINDS[n.kind]?.label, n.tag?.text, n.via].filter(Boolean).join("\n").toLowerCase();

const IS: Record<string, Matcher> = {
  best: (n) => Boolean(n.best),
  new: (n, p) => Boolean(p?.fresh?.(n)),
  queued: (n, p) => Boolean(p?.queued?.(n)),
  selected: (n, p) => Boolean(p?.selected?.(n)),
  file: (n) => n.type === "file",
  page: (n) => n.type === "source" || n.type === "site",
  folder: (n) => n.type === "folder",
  link: (n) => n.type === "link" || n.type === "button" || n.type === "step",
  failed: (n) => n.tag?.tone === "danger",
  low: (n) => Boolean(n.low),
};

const some = (value: string, test: (one: string) => boolean) => value.split(",").filter(Boolean).some(test);

/** A filter's test, or null when the text is not a usable filter. */
function filter(key: string, value: string): Matcher | null {
  if (!value) return null;
  switch (key) {
    case "type": case "kind":
      return (n) => some(value, (v) => Boolean(n.kind && (n.kind.startsWith(v) || KINDS[n.kind]?.label.toLowerCase().startsWith(v))));
    case "ext":
      return (n) => some(value, (v) => (n.ext ?? "").toLowerCase().replace(/^\./, "") === v.replace(/^\./, ""));
    case "host": case "site":
      return (n) => some(value, (v) => (n.host ?? "").toLowerCase().includes(v));
    case "url":
      return (n) => (n.url ?? "").toLowerCase().includes(value);
    case "name":
      return (n) => n.label.toLowerCase().includes(value);
    case "via":
      return (n) => some(value, (v) => (n.via ?? ({ crawl: "explored", matrix: "explored", capture: "captured", entry: "pasted", none: "" })[n.origin.kind]).toLowerCase().startsWith(v));
    case "is":
      return Object.hasOwn(IS, value) ? IS[value] : null;
    case "size": {
      const test = range(value, UNITS);
      return test && ((n) => n.size != null && test(n.size));
    }
    case "match": {
      const test = range(value.replace(/%$/, ""), { "": 1 });
      return test && ((n) => n.match != null && test(n.match));
    }
    case "added": {
      const test = range(value, AGES);
      return test && ((n) => n.addedAt != null && test(Date.now() - n.addedAt));
    }
    default:
      return null;
  }
}

function compile(query: string): CompiledSearch {
  const tests: Matcher[] = [];
  let textOnly = true;
  // -key:"two words"  |  -"two words"  |  -word
  for (const [token] of query.toLowerCase().matchAll(/-?(?:[a-z]+:)?"[^"]*"?|\S+/g)) {
    const not = token.length > 1 && token.startsWith("-");
    const body = not ? token.slice(1) : token;
    const split = /^([a-z]+):(.*)$/s.exec(body);
    const clean = (s: string) => s.replace(/^"|"$/g, "");
    const named = split ? filter(split[1], clean(split[2])) : null;
    // A half-typed filter ("size:>") must not blank the list.
    if (split && !named && /^[<>=]*$/.test(split[2])) continue;
    const text = clean(body);
    if (!named && !text) continue;
    const test = named ?? ((n: ExploreNode) => searchable(n).includes(text));
    if (named || not) textOnly = false;
    tests.push(not ? (n, p) => !test(n, p) : test);
  }
  return { matches: (n, p) => tests.every((test) => test(n, p)), textOnly, empty: tests.length === 0 };
}

let last: { query: string; compiled: CompiledSearch } | null = null;
/** Compiles a query once; every row of one render shares it. */
export function compileSearch(query: string): CompiledSearch {
  if (last?.query !== query) last = { query, compiled: compile(query) };
  return last.compiled;
}

/** A single pasted address: Enter explores it instead of searching for it. */
export const asUrl = (query: string): string | null => (/^https?:\/\/\S+$/i.test(query.trim()) ? query.trim() : null);

export type SearchBarKeyAction = "clear" | "explore" | "enter-results" | "noop";

/** Keydown action for the Explore search bar. Text Enter is always a no-op (never jumps into results or triggers downloads). */
export function searchBarKeyAction(key: string, query: string, canEnter: boolean): SearchBarKeyAction | null {
  if (key === "Escape" && query) return "clear";
  if (key === "Enter") return asUrl(query) ? "explore" : "noop";
  if (key === "ArrowDown" && canEnter) return "enter-results";
  return null;
}
