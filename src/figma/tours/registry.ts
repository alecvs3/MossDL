import type { TourDefinition } from "./types.ts";
export { APP_VERSION } from "./appVersion.ts";

export function compareSemver(a: string, b: string): number {
  const parse = (v: string) =>
    v
      .replace(/^v/i, "")
      .split("-")[0]
      .split(".")
      .map((n) => parseInt(n, 10) || 0);
  const pa = parse(a);
  const pb = parse(b);
  const len = Math.max(pa.length, pb.length, 3);
  for (let i = 0; i < len; i++) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff > 0 ? 1 : -1;
  }
  return 0;
}

export const ONBOARDING_TOUR: TourDefinition = {
  id: "onboarding",
  kind: "onboarding",
  titleKey: "tours.onboarding.title",
  usesDemoServer: true,
  steps: [
    {
      id: "welcome",
      route: "downloads",
      placement: "center",
      badgeKey: "tours.onboarding.badge",
      titleKey: "tours.onboarding.welcome.title",
      bodyKey: "tours.onboarding.welcome.body",
    },
    {
      id: "multipart-demo",
      route: "downloads",
      placement: "dock",
      interactive: true,
      badgeKey: "tours.onboarding.liveDemoBadge",
      titleKey: "tours.onboarding.multipart.title",
      bodyKey: "tours.onboarding.multipart.body",
      autoRun: "start-multipart-demo",
      action: {
        kind: "start-multipart-demo",
        labelKey: "tours.onboarding.multipart.runBtn",
        runningLabelKey: "tours.onboarding.multipart.runningBtn",
        doneLabelKey: "tours.onboarding.multipart.replayBtn",
      },
    },
    {
      id: "toolbar-controls",
      route: "downloads",
      anchor: "global-toolbar",
      placement: "bottom",
      align: "start",
      badgeKey: "tours.onboarding.badge",
      titleKey: "tours.onboarding.toolbar.title",
      bodyKey: "tours.onboarding.toolbar.body",
    },
    {
      id: "explore-demo",
      route: "explore",
      anchor: "explore-url-bar",
      placement: "bottom",
      align: "end",
      interactive: true,
      badgeKey: "tours.onboarding.liveDemoBadge",
      titleKey: "tours.onboarding.explore.title",
      bodyKey: "tours.onboarding.explore.body",
      autoRun: "explore-demo-page",
      action: {
        kind: "explore-demo-page",
        labelKey: "tours.onboarding.explore.runBtn",
        runningLabelKey: "tours.onboarding.explore.runningBtn",
        doneLabelKey: "tours.onboarding.explore.replayBtn",
      },
    },
    {
      id: "finish-optin",
      route: "downloads",
      placement: "center",
      badgeKey: "tours.onboarding.badge",
      titleKey: "tours.onboarding.finish.title",
      bodyKey: "tours.onboarding.finish.body",
      secondaryTour: {
        tourId: "advanced",
        labelKey: "tours.onboarding.advancedBtn",
      },
    },
  ],
};

export const ADVANCED_TOUR: TourDefinition = {
  id: "advanced",
  kind: "advanced",
  titleKey: "tours.advanced.title",
  usesDemoServer: false,
  steps: [
    {
      id: "routes-vpns",
      route: "routes",
      anchor: "nav-routes",
      placement: "right",
      badgeKey: "tours.advanced.badge",
      titleKey: "tours.advanced.routes.title",
      bodyKey: "tours.advanced.routes.body",
    },
    {
      id: "captchas-solvers",
      route: "captchas",
      anchor: "nav-captchas",
      placement: "right",
      badgeKey: "tours.advanced.badge",
      titleKey: "tours.advanced.captchas.title",
      bodyKey: "tours.advanced.captchas.body",
    },
    {
      id: "settings-power",
      route: "settings",
      anchor: "nav-settings",
      placement: "right",
      badgeKey: "tours.advanced.badge",
      titleKey: "tours.advanced.settings.title",
      bodyKey: "tours.advanced.settings.body",
    },
  ],
};

export const WHATS_NEW_0_4_0_TOUR: TourDefinition = {
  id: "whats-new-0.4.0",
  kind: "release",
  version: "0.4.0",
  titleKey: "tours.v040.title",
  summaryKey: "tours.v040.summary",
  usesDemoServer: false,
  steps: [
    {
      id: "v040-intro",
      route: "downloads",
      placement: "center",
      badgeKey: "tours.v040.badge",
      titleKey: "tours.v040.intro.title",
      bodyKey: "tours.v040.intro.body",
    },
    {
      id: "v040-downloads",
      route: "downloads",
      anchor: "downloads-header",
      placement: "bottom",
      align: "start",
      badgeKey: "tours.v040.badge",
      titleKey: "tours.v040.downloads.title",
      bodyKey: "tours.v040.downloads.body",
    },
    {
      id: "v040-explore",
      route: "explore",
      anchor: "nav-explore",
      placement: "right",
      badgeKey: "tours.v040.badge",
      titleKey: "tours.v040.explore.title",
      bodyKey: "tours.v040.explore.body",
    },
    {
      id: "v040-routes",
      route: "routes",
      anchor: "nav-routes",
      placement: "right",
      badgeKey: "tours.v040.badge",
      titleKey: "tours.v040.routes.title",
      bodyKey: "tours.v040.routes.body",
    },
  ],
};

export const RELEASE_TOURS: TourDefinition[] = [WHATS_NEW_0_4_0_TOUR];

export const ALL_TOURS: Record<string, TourDefinition> = {
  [ONBOARDING_TOUR.id]: ONBOARDING_TOUR,
  [ADVANCED_TOUR.id]: ADVANCED_TOUR,
  ...Object.fromEntries(RELEASE_TOURS.map((t) => [t.id, t])),
};

export function getLatestReleaseTour(): TourDefinition | null {
  if (!RELEASE_TOURS.length) return null;
  return [...RELEASE_TOURS].sort((a, b) => compareSemver(b.version ?? "0.0.0", a.version ?? "0.0.0"))[0];
}

/**
 * Returns the newest release tour the user hasn't seen yet when upgrading from an
 * older version. Returns null for fresh installs (where onboarding handles the intro)
 * or if the user has already seen or dismissed this version.
 */
export function findPendingReleaseTour(
  currentVersion: string,
  lastSeenVersion: string | null | undefined,
  completedIds: string[] = [],
): TourDefinition | null {
  const seen = (lastSeenVersion || "").trim();
  const candidates = RELEASE_TOURS
    .filter((t) => {
      if (!t.version) return false;
      if (completedIds.includes(t.id)) return false;
      if (compareSemver(t.version, currentVersion) > 0) return false;
      if (seen && compareSemver(t.version, seen) <= 0) return false;
      return true;
    })
    .sort((a, b) => compareSemver(b.version ?? "0.0.0", a.version ?? "0.0.0"));
  return candidates[0] ?? null;
}
