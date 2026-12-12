import test from "node:test";
import assert from "node:assert/strict";
import {
  ALL_TOURS,
  compareSemver,
  findPendingReleaseTour,
  getLatestReleaseTour,
  ONBOARDING_TOUR,
  ADVANCED_TOUR,
  WHATS_NEW_0_4_0_TOUR,
} from "../src/figma/tours/registry.ts";

test("compareSemver compares versions accurately", () => {
  assert.equal(compareSemver("0.4.0", "0.3.3"), 1);
  assert.equal(compareSemver("0.3.3", "0.4.0"), -1);
  assert.equal(compareSemver("0.4.0", "v0.4.0"), 0);
  assert.equal(compareSemver("0.10.0", "0.4.9"), 1);
});

test("findPendingReleaseTour triggers for 0.3.3 -> 0.4.0 upgrade and never repeats once seen", () => {
  const pending = findPendingReleaseTour("0.4.0", "0.3.3", []);
  assert.equal(pending?.id, "whats-new-0.4.0");

  // Already seen 0.4.0 -> should not show again
  assert.equal(findPendingReleaseTour("0.4.0", "0.4.0", []), null);

  // Completed explicitly -> should not show again
  assert.equal(findPendingReleaseTour("0.4.0", "0.3.3", ["whats-new-0.4.0"]), null);

  // Older build (0.3.3) should not show 0.4.0 banner prematurely
  assert.equal(findPendingReleaseTour("0.3.3", "", []), null);
});

test("tour definitions include onboarding multipart + explore demos, advanced opt-in, and 0.4.0 release tour", () => {
  assert.ok(ALL_TOURS[ONBOARDING_TOUR.id]);
  assert.ok(ALL_TOURS[ADVANCED_TOUR.id]);
  assert.ok(ALL_TOURS[WHATS_NEW_0_4_0_TOUR.id]);
  assert.equal(ONBOARDING_TOUR.usesDemoServer, true);
  assert.ok(ONBOARDING_TOUR.steps.some((s) => s.autoRun === "start-multipart-demo"));
  assert.ok(ONBOARDING_TOUR.steps.some((s) => s.autoRun === "explore-demo-page"));
  assert.ok(ONBOARDING_TOUR.steps.some((s) => s.secondaryTour?.tourId === "advanced"));
  assert.equal(getLatestReleaseTour()?.id, "whats-new-0.4.0");
});
