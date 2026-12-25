import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import type { FollowEnd } from "../src/figma/pages/explore/useExploreData";

// The hook's file imports React and the window's API, so its rules are taken out and run by themselves.
const source = readFileSync(new URL("../src/figma/pages/explore/useExploreData.ts", import.meta.url), "utf8").replaceAll("\r\n", "\n");
const part = (pattern: RegExp) => source.match(pattern)![0].replace("export ", "");
const rules = [/const normalizeUrl = .*;/, /export function endsWhereItBegan[\s\S]*?\n}\n/, /export function pageAfterFollow[\s\S]*?\n}\n/].map(part).join("\n");
const pageAfterFollow = new Function(`${stripTypeScriptTypes(rules)}; return pageAfterFollow;`)() as (end: FollowEnd) => { url: string; sourceUrl: string } | null;

const PAGE = "https://games.example.test/game";
const LINK = "https://short.example.test/abc";
const HOST = "https://files.example.org/?xyz";
const hop = (input_url: string, output_url: string) => ({ input_url, output_url }) as never;
const browser = (over: Partial<FollowEnd> = {}, result: Partial<FollowEnd["result"]> = {}): FollowEnd => ({
  result: { final_url: HOST, hops: [], ...result }, autoExploreFinal: true, viaBrowser: true, target: PAGE, startedOn: PAGE, method: "GET", open: [PAGE], ...over });
const resolver = (over: Partial<FollowEnd> = {}, result: Partial<FollowEnd["result"]> = {}) =>
  browser({ viaBrowser: false, target: LINK, ...over }, result);

test("both ways of following open the page they end on", () => {
  assert.deepEqual(pageAfterFollow(browser()), { url: HOST, sourceUrl: PAGE });
  assert.deepEqual(pageAfterFollow(resolver()), { url: HOST, sourceUrl: LINK });
});

test("a page reached in steps is opened from the last of them", () => {
  const steps = [hop(PAGE, "https://games.example.test/step"), hop("https://games.example.test/step", HOST)];
  assert.equal(pageAfterFollow(browser({}, { hops: steps }))?.sourceUrl, "https://games.example.test/step");
  assert.equal(pageAfterFollow(browser({}, { hops: [hop(HOST, HOST)] }))?.sourceUrl, PAGE);
});

for (const [way, end] of [["browser", browser], ["resolver", resolver]] as const) {
  test(`following by ${way} keeps its exceptions`, () => {
    assert.equal(pageAfterFollow(end({ autoExploreFinal: false })), null);
    for (const result of [{ captcha: true }, { error: "refused" }, { direct_url: `${HOST}/a.zip` }, { filename: "a.zip" }, { parts: [{}] as never }, { final_url: "" }]) {
      assert.equal(pageAfterFollow(end({}, result)), null, JSON.stringify(result));
    }
    assert.equal(pageAfterFollow(end({}, { final_url: `${end().target}/#top` })), null, "same address");
    assert.equal(pageAfterFollow(end({ open: [PAGE, `${HOST}/`] })), null, "already open elsewhere");
    assert.deepEqual(pageAfterFollow(end({}, { parts: [] }))?.url, HOST);
  });
}

test("two files whose addresses differ only after the # are two pages", () => {
  const file = "https://files.example.org/#!one";
  assert.equal(pageAfterFollow(browser({ open: ["https://files.example.org/#!two"] }, { final_url: file }))?.url, file);
  assert.equal(pageAfterFollow(browser({ open: [file] }, { final_url: file })), null);
});

test("the page the button stands on is not opened again under it", () => {
  assert.equal(pageAfterFollow(browser({ target: LINK }, { final_url: PAGE })), null);
});

test("a form's answer is a page of its own, also at an address that is open", () => {
  const form = "https://games.example.test/download";
  assert.deepEqual(pageAfterFollow(resolver({ target: form, method: "POST", open: [PAGE, form] }, { final_url: form })), { url: form, sourceUrl: form });
});
