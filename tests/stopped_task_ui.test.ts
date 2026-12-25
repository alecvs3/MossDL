import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { taskToFigmaDownload } from "../src/figma/liveAdapters.ts";
import { ACTIVE_STAGES, collectPendingChallenges, downloadBucket, packageStageCarrier } from "../src/figma/types.ts";
import { isPausablePart, isResumablePart, isRunningPart } from "../src/figma/packageActions.ts";
import { browserPage, isSolving, isWaitingForUser, stopReason } from "../src/lib/stopReason.ts";
import { detectProvider, providerLabel } from "../src/lib/providerDetection.ts";
import type { Task } from "../src/api.ts";

const PAGE = "https://rapidgator.net/file/abc/Album.rar.html";
const REASON = "Rapidgator's free downloads are one slow file every two hours. Pick another mirror, or continue in your browser";
const row = (over: Partial<Task>) =>
  taskToFigmaDownload({ id: "t", source_url: PAGE, destination: "C:/dl", completed_bytes: 0, state: "queued", ...over } as Task);
const handoff = () => row({
  state: "needs_user", stage: "resolving_metadata", stage_detail: {}, error: REASON,
  user_action: "browser_handoff", user_challenge: { url: PAGE, reason: "free_tier" },
});

test("a browser hand-off says it needs the user, never that it is getting metadata", () => {
  const d = handoff();
  assert.equal(d.detailedStatus, "Needs you");
  assert.equal(d.stage, undefined);
  assert.equal(stopReason(d), REASON);
  assert.equal(browserPage(d), PAGE);
  assert.equal(downloadBucket(d), "waiting");
  assert.equal(isRunningPart(d), false);
  assert.equal(isPausablePart(d), false, "Pause would overwrite the reason");
  assert.equal(isResumablePart(d), true);
});

test("every reason to wait for the user has its own label, whatever the last stage was", () => {
  const labels: Record<string, string> = {
    browser_handoff: "Needs you", password: "Needs you", file_selection: "Needs you", mega_key: "Needs you",
    captcha: "Captcha required", turnstile: "Captcha required", hcaptcha: "Captcha required",
    login: "Sign-in needed", account: "Sign-in needed", session_required: "Sign-in needed",
    quota: "Download Quota Reached", disk_space: "Disk full", destination_conflict: "Can't save to the folder",
  };
  for (const [user_action, label] of Object.entries(labels)) {
    for (const stage of ["resolving_metadata", "captcha_challenge_detected", "direct_link_acquired", "downloading", "verifying_integrity", "failed"]) {
      const d = row({ state: "needs_user", stage, user_action, error: "why" });
      assert.equal(d.detailedStatus, label, `${user_action} at ${stage}`);
      assert.equal(d.stage, undefined);
      assert.equal(stopReason(d), "why");
    }
  }
});

test("paused, failed and canceled tasks drop every working stage", () => {
  for (const [state, label] of [["paused", "Paused"], ["failed", "Failed"], ["canceled", "Cancelled"]] as const) {
    for (const stage of ACTIVE_STAGES) {
      const d = row({ state, stage, stage_detail: { countdown_seconds: 9 } });
      assert.equal(d.detailedStatus, label, `${state} at ${stage}`);
      assert.equal(d.stage, undefined);
    }
  }
});

test("a solver working on a needs_user task still shows its progress", () => {
  const solving = row({ state: "needs_user", stage: "captcha_solving", stage_detail: { solver: "Clearcote" }, user_action: "turnstile" });
  assert.equal(isSolving(solving), true);
  assert.equal(solving.detailedStatus, "Solving CAPTCHA (Clearcote)");
  const stopped = row({ state: "needs_user", stage: "captcha_solving", user_action: "turnstile", user_challenge: { id: "c", solver_active: false } });
  assert.equal(isWaitingForUser(stopped), true);
  assert.equal(stopped.detailedStatus, "Captcha required");
});

test("a check the app solves itself never asks the user, from the first save to the site's verdict", () => {
  const challenge = { id: "c", captcha_type: "turnstile" };
  const pending = (coordinator_state?: string) => [{ id: "c", task_id: "t", params: { coordinator_state } }] as unknown as Parameters<typeof collectPendingChallenges>[0];
  const steps: [Partial<Task>, string][] = [
    [{ stage: "resolving_metadata", user_challenge: { ...challenge, solver_active: true } }, "clearcote_pending"],
    [{ stage: "captcha_challenge_detected", user_challenge: { ...challenge, solver_active: true } }, "clearcote_pending"],
    [{ stage: "captcha_solving", user_challenge: { ...challenge, solver_active: true } }, "clearcote_active"],
    [{ stage: "captcha_solving", user_challenge: { challenge_id: "c", verifying: true, solver_active: false } }, "clearcote_active"],
  ];
  for (const [over, coordinator] of steps) {
    const d = row({ state: "needs_user", user_action: "turnstile", ...over });
    assert.equal(d.detailedStatus, "Solving CAPTCHA", String(over.stage));
    assert.equal(isWaitingForUser(d), false);
    assert.deepEqual(collectPendingChallenges(pending(coordinator), [d]), []);
  }
  for (const over of [{ solver_active: false }, { solver_active: false, solver_error: "gave up" }]) {
    const d = row({ state: "needs_user", stage: "captcha_challenge_detected", user_action: "turnstile", user_challenge: { ...challenge, ...over } });
    assert.equal(d.detailedStatus, "Captcha required");
    assert.equal(collectPendingChallenges(pending("manual_required"), [d]).length, 1);
  }
});

test("a pause shows the engine's stored reason over a generic error", () => {
  const vpn = "The VPN disconnected. Reconnect it, then press Resume";
  assert.equal(stopReason(row({ state: "paused", stage: "downloading", error: "Paused by user", paused_reason: vpn })), vpn);
  assert.equal(stopReason(row({ state: "paused", error: "Paused by user", paused_reason: "Paused by user" })), "");
  assert.equal(stopReason(row({ state: "downloading", error: "x", paused_reason: vpn })), "");
});

test("only web addresses are opened, and only when the browser helps", () => {
  const d = handoff();
  assert.equal(browserPage({ ...d, user_challenge: { url: "file:///C:/Windows/system32/calc.exe" } }), PAGE);
  assert.equal(browserPage({ ...d, url: "C:/x.exe", user_challenge: {} }), null);
  assert.equal(browserPage({ ...d, user_action: "disk_space" }), null);
});

test("a package header follows the part that needs the user, not a working sibling", () => {
  const moving = { ...row({ state: "downloading", stage: "downloading" }), id: "moving" };
  const waiting = { ...handoff(), id: "waiting" };
  assert.equal(packageStageCarrier([moving, waiting])?.id, "waiting");
});

test("rows, package parts, details and menu all offer the browser hand-off", () => {
  const read = (file: string) => readFileSync(new URL(`../src/figma/components/${file}`, import.meta.url), "utf8");
  for (const file of ["DownloadRow.tsx", "DownloadPackageRow.tsx"]) assert.match(read(file), /<NeedsUserActions /, file);
  assert.match(read("DownloadSheet.tsx"), /<StopNotice /);
  assert.match(read("downloadMenu.ts"), /act\("browser"\)/);
});

test("NitroFlare links are named", () => {
  assert.equal(detectProvider("https://nitroflare.com/view/ABC/file.rar"), "nitroflare");
  assert.equal(detectProvider("https://nitro.download/view/ABC/file.rar"), "nitroflare");
  assert.equal(providerLabel("nitroflare"), "NitroFlare");
});

test("a download held for the VPN says so", () => {
  const reason = "ExpressVPN is off. Reconnect it, then press Resume";
  assert.equal(stopReason(row({ state: "paused", paused_reason: reason, error: reason })), reason);
});

test("in Connections only the buttons connect; a double click on a location does not", () => {
  const locations = readFileSync(new URL("../src/figma/pages/routes/ProviderLocations.tsx", import.meta.url), "utf8");
  assert.ok(!locations.includes("onDoubleClick"));
  const page = readFileSync(new URL("../src/figma/pages/routes/ConnectionsPage.tsx", import.meta.url), "utf8");
  assert.ok(page.includes('t("routesExt.useDirect")'), "the way back to Direct is next to the current choice");
});
