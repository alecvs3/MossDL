import type { Page } from "../types";

export type TourKind = "onboarding" | "advanced" | "release";

export type TourDemoAction =
  | "start-multipart-demo"
  | "explore-demo-page"
  | "download-demo-video";

export interface TourStep {
  id: string;
  /** Automatically navigates to this page before anchoring the spotlight. */
  route?: Page;
  /** Matches `[data-tour="<anchor>"]` in the DOM. Falls back to centered card if absent. */
  anchor?: string;
  /**
   * Card placement relative to the anchor:
   * - `"center"`: centered modal card over a dimmed backdrop
   * - `"dock"`: clean non-blocking corner card (leaves the active page unobstructed & interactive)
   * - `"top" | "bottom" | "left" | "right"`: positioned next to the spotlighted anchor
   */
  placement?: "top" | "bottom" | "left" | "right" | "center" | "dock";
  /** Horizontal alignment when placed `"top"` or `"bottom"`. Defaults to `"start"`. */
  align?: "start" | "end";
  /** Keep the full page bright and interactive (no dark spotlight cutout). */
  interactive?: boolean;
  badgeKey?: string;
  titleKey: string;
  bodyKey: string;
  /** Optional interactive button inside the card (e.g. launch a live demo). */
  action?: {
    kind: TourDemoAction;
    labelKey: string;
    runningLabelKey?: string;
    doneLabelKey?: string;
  };
  /** Automatically triggers a demo action once when entering this step. */
  autoRun?: TourDemoAction;
  /** Optional secondary opt-in button to chain into another tour (e.g. Advanced VPN tour). */
  secondaryTour?: {
    tourId: string;
    labelKey: string;
  };
}

export interface TourDefinition {
  id: string;
  kind: TourKind;
  /** Semver version associated with a release tour (e.g. "0.4.0"). */
  version?: string;
  titleKey: string;
  summaryKey?: string;
  /** Whether this tour uses the local Rust loopback demo server and needs demo cleanup. */
  usesDemoServer?: boolean;
  steps: TourStep[];
}

export interface TourDemoState {
  busy: boolean;
  ranActions: Record<string, boolean>;
  statusText: string | null;
  error: string | null;
}
