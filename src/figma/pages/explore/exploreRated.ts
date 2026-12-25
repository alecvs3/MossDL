// How files rated against a request are shown. The engine supplies every chance;
// this file only decides which group a file goes in and which tags it carries.
import type { CrawlPageMatrixResponse, ExplorePick, MatrixElement } from "../../../api";
import type { ExploreNode } from "./exploreModel";

/** The first file is starred only at or above this chance. */
export const STRONG_CHANCE = 0.85;
export const LIKELY_CHANCE = 0.6;
/** Alternatives shown open beside the first choice; the rest stay folded. */
const SHOWN = 3;
const WORTH_SHOWING = 0.05;

/** Wording for the engine's reason codes. */
export const REASON_KEY = {
  version_match: "exploreExt.why_version_match",
  version_other: "exploreExt.why_version_other",
  system_match: "exploreExt.why_system_match",
  system_other: "exploreExt.why_system_other",
  chip_match: "exploreExt.why_chip_match",
  chip_other: "exploreExt.why_chip_other",
  form_match: "exploreExt.why_form_match",
  form_other: "exploreExt.why_form_other",
  newest_version: "exploreExt.why_newest_version",
  older_version: "exploreExt.why_older_version",
  test_version: "exploreExt.why_test_version",
  excluded_word: "exploreExt.why_excluded_word",
  name_match: "exploreExt.why_name_match",
  same_site: "exploreExt.why_same_site",
} as const;
/** The first few reasons that have wording; a newer engine may send codes this page does not know. */
export const knownReasons = (codes: readonly string[] = []): (keyof typeof REASON_KEY)[] =>
  codes.filter((c): c is keyof typeof REASON_KEY => c in REASON_KEY).slice(0, 4);

export type Band = "strong" | "likely" | "unsure";
export const bandOf = (chance: number): Band => (chance >= STRONG_CHANCE ? "strong" : chance >= LIKELY_CHANCE ? "likely" : "unsure");

export const isRated = (el: MatrixElement): boolean => typeof el.chance === "number";

const BAND_LABEL: Record<Band, string> = {
  strong: "Strong match", likely: "Likely match", unsure: "Not sure, please check",
};
const GATE_TAG: Record<string, string> = {
  login_gate: "Sign-in needed", captcha_gate: "CAPTCHA", verification_gate: "Browser check",
  monetized_ad_gate: "Ad step", countdown_gate: "Countdown",
};

/** A gate is a fact about the route, so it is a tag and never changes the chance. */
export function ratedTag(el: MatrixElement, pick?: ExplorePick): ExploreNode["tag"] {
  const gate = pick?.gates.find((g) => g.page_url === el.found_on);
  if (gate) return { tone: "warn", text: GATE_TAG[gate.gate_type ?? ""] ?? "Needs a step on the site" };
  return el.supported_site ? { tone: "info", text: "Supported site" } : undefined;
}

/** Splits rated files, best first, into the group shown open and the folded rest. */
export function ratedGroups(files: ExploreNode[]): { label: string; shown: ExploreNode[]; rest: ExploreNode[] } {
  const chance = (n: ExploreNode) => n.chance ?? 0;
  const band = bandOf(files.length ? chance(files[0]) : 0);
  const shown = files.filter((n, i) => i === 0 || (i < SHOWN && chance(n) >= WORTH_SHOWING));
  const top = shown[0];
  if (top) shown[0] = { ...top, best: band === "strong" };
  return {
    label: BAND_LABEL[band], shown,
    rest: files.filter((n) => !shown.some((s) => s.id === n.id)).map((n) => ({ ...n, low: true })),
  };
}

export interface SearchNotice {
  text: string;
  tone: "info" | "warn";
  verificationUrl?: string;
  gateType?: string;
}

/** What the person should know after a search, or null when the results speak for themselves. */
export function searchNotice(res: CrawlPageMatrixResponse): SearchNotice | null {
  if (res.pick_unavailable) return { text: "Your request could not be compared with this page, so these are the ordinary results.", tone: "warn" };
  const pick = res.pick;
  if (!pick) return null;
  const rated = res.elements.filter(isRated);
  const top = rated[0];
  const pages = `${pick.pages.length} page${pick.pages.length === 1 ? "" : "s"}`;
  const gate = pick.gates.find((g) => g.page_url !== top?.found_on && g.chance > (top?.chance ?? 0));
  if (gate) {
    const step = gate.gate_type === "login_gate" ? "needs you to sign in" : "needs a check in your browser";
    return { text: `A page that may have your file ${step}.${top ? " The best open choice is shown below." : ""}`, tone: "warn",
      verificationUrl: gate.url, gateType: gate.gate_type ?? "verification_gate" };
  }
  if (!top && pick.buttons?.length) return { text: `No file link found after checking ${pages}, but there is a download button you can try.`, tone: "info" };
  if (!top) return { text: `No matching file found after checking ${pages}.`, tone: "info" };
  if (top.chance_reasons?.includes("version_other") && !rated.some((el) => el.chance_reasons?.includes("version_match"))) {
    return { text: "The version you asked for was not found. Other versions are listed below.", tone: "warn" };
  }
  return pick.stopped === "cancelled" ? { text: `Search stopped after ${pages}. This is what was found so far.`, tone: "info" } : null;
}
