// V7 Track #12 — Explicit Visibility / Confidence / Automation UI Policy.
// Keeps visibility (can the user inspect a discovered route?) strictly separate from
// recommendation (starring a confident download) without ever inflating scores to 70%.

export type ConfidenceBand = "recommended" | "possible" | "low";

export const RECOMMEND_MATCH = 70;
export const AUTOMATE_MATCH = 85;
export const POSSIBLE_MATCH = 25;

export interface VisibilityPolicyResult {
  band: ConfidenceBand;
  recommended: boolean;
  autoEligible: boolean;
  /** Group heading shown when surfacing primary items. */
  headingLabel: string;
}

/**
 * Classifies a crawl's primary results into honest UI tiers without fabricating
 * high-confidence scores on ambiguous or empty pages.
 */
export function classifyCrawlVisibility(
  hasDetectedDownloads: boolean,
  topMatch: number,
  hasButtonsOrRoutes: boolean,
): VisibilityPolicyResult {
  if (hasDetectedDownloads || topMatch >= RECOMMEND_MATCH) {
    return {
      band: "recommended",
      recommended: true,
      autoEligible: topMatch >= AUTOMATE_MATCH,
      headingLabel: hasDetectedDownloads ? "Detected downloads" : "Most promising",
    };
  }
  if (hasButtonsOrRoutes || topMatch >= POSSIBLE_MATCH) {
    return {
      band: "possible",
      recommended: false,
      autoEligible: false,
      headingLabel: "No confident download detected — possible next steps",
    };
  }
  return {
    band: "low",
    recommended: false,
    autoEligible: false,
    headingLabel: "No confident download detected — links found",
  };
}
