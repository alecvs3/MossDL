// "Show the page" for Explore rows that led nowhere, and "Open in Explore" for stopped downloads.
import assert from "node:assert/strict";
import { test } from "node:test";
import { buildTree, walk, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { pageResult, pageToShow } from "../src/figma/pages/explore/pageToShow.ts";
import { browserPage, explorablePage } from "../src/lib/stopReason.ts";

const PAGE = "https://site.example/post";
const element = (id: string, extra: object) => ({ id, tag: "a", text: id, target_url: `https://host.example/${id}`, method: "GET", score: 50, file_kind: "other", ...extra });
const response = (elements: object[], extra: object = {}) => ({ url: PAGE, title: "Post", elements, total_elements: elements.length, ads_stripped: 0, ...extra });
const crawl = (answer: object | undefined, extra: object = {}) => ({ id: "x1", url: PAGE, sourceUrl: "https://index.example/", loading: false, headless: false, startedAt: 1, response: answer, ...extra });

function rows(crawls: object[], data: object = {}): Map<string, ExploreNode> {
  const all = new Map<string, ExploreNode>();
  const tree = buildTree({ crawls, resolutions: {}, resolveErrors: {}, resolving: new Set(), terminalNodes: {}, batches: [], entries: [], ...data } as unknown as ExploreData);
  walk(tree, (n) => { all.set(n.id, n); });
  return all;
}

test("a row that could not be followed offers its page, coming from where it stands", () => {
  const crawls = [crawl(response([element("a1", {}), element("a2", {})]))];
  const all = rows(crawls, { resolveErrors: { "m:x1:a1": "It wants its own clicks" } });
  assert.equal(all.get("m:x1:a1")!.stuck, true);
  assert.equal(all.get("m:x1:a2")!.stuck, false);
  assert.deepEqual(pageToShow(all.get("m:x1:a1")!, crawls as never), { url: "https://host.example/a1", sourceUrl: PAGE, nodeId: "m:x1:a1" });
});

test("a button without an address offers the page it is on", () => {
  const crawls = [crawl(response([element("b1", { tag: "button", target_url: "" })]))];
  const button = rows(crawls, { resolveErrors: { "m:x1:b1": "Nothing happened" } }).get("m:x1:b1")!;
  assert.deepEqual(pageToShow(button, crawls as never), { url: PAGE, sourceUrl: "https://index.example/", nodeId: "m:x1:b1" });
});

test("a page with nothing on it, an error or a check offers itself; a sign-in does not", () => {
  const stuck = (answer: object | undefined, extra?: object) => rows([crawl(answer, extra)]).get("crawl:x1")!.stuck;
  assert.equal(stuck(response([])), true);
  assert.equal(stuck(undefined, { error: "timed out" }), true);
  assert.equal(stuck(response([element("a", {})], { gated: true, gate_type: "verification_gate" })), true);
  assert.equal(stuck(response([], { gated: true, gate_type: "login_gate" })), false);
  assert.equal(stuck(response([element("a", {})])), false);
  assert.equal(stuck(undefined, { loading: true }), false);
});

test("what the user reached is a file row under the row it came from", () => {
  const result = pageResult({ url: "https://files.example/tool.zip", page: "https://host.example/a1" });
  const row = rows([crawl(response([element("a1", {})]))], { resolutions: { "m:x1:a1": result } }).get("m:x1:a1/final")!;
  assert.deepEqual([row.type, row.label, row.url], ["file", "tool.zip", "https://files.example/tool.zip"]);
});

test("a download stopped at a page goes to Explore first; the browser stays possible", () => {
  const d = { status: "needs_user", user_action: "browser_handoff", url: PAGE, user_challenge: { url: PAGE, can_show_page: true } } as const;
  assert.equal(explorablePage(d), PAGE);
  assert.equal(browserPage(d), PAGE);
  assert.equal(explorablePage({ ...d, user_challenge: { url: PAGE } }), null);
  assert.equal(explorablePage({ ...d, status: "downloading" }), null);
  // A CAPTCHA stop keeps the page under `params`; while a solver works on it there is nothing to show yet.
  const captcha = { challenge_id: "c1", captcha_type: "browser_session", params: { url: PAGE, can_show_page: true } };
  assert.equal(explorablePage({ ...d, user_challenge: captcha }), PAGE);
  assert.equal(explorablePage({ ...d, user_challenge: { ...captcha, solver_active: true } }), null);
});
