import assert from "node:assert/strict";
import { compileSearch, searchBarKeyAction } from "../src/figma/pages/explore/exploreSearch.ts";
import { buildTree, siteOf, walk, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import { classifyCrawlVisibility } from "../src/figma/pages/explore/explorePolicy.ts";
import {
  applySearch, bestTargetsUnder, buildRowOffsets, checkState, computeRowWindow, exploreEnterAction, exploreRowHeight, facetCounts, followablesUnder, initialView, isOpen, selectedFiles, selectedFollowables, selectedRemoveTargets, setChecked, visibleRows, type Row, type ViewState,
} from "../src/figma/pages/explore/exploreView.ts";

const el = (id: string, o: Record<string, unknown>) => ({
  id, tag: "a", text: id, target_url: `https://host.test/${id}`, host: "host.test", score: 50,
  category: "candidate", is_shortlink: false, ...o,
});

const data: ExploreData = {
  crawls: [{
    id: "c1", url: "https://blog.test/post", loading: false, headless: false, startedAt: 1,
    response: {
      url: "https://blog.test/post", title: "A post", total_elements: 5, ads_stripped: 2, used_headless: false, has_countdown_timer: false,
      elements: [
        el("movie", { target_url: "https://gofile.io/d/x/movie.mkv", filename_hint: "movie.mkv", file_kind: "video", score: 95, category: "high_utility" }),
        el("song", { target_url: "https://cdn.test/song.flac", file_kind: "music", score: 80, category: "high_utility" }),
        el("btn", { tag: "button", text: "Get Link", target_url: "https://short.test/abc", method: "POST",
          form_data: { link_key: "2b_3" }, file_kind: "archives", is_shortlink: true, score: 70 }),
        el("about", { target_url: "https://blog.test/about", category: "secondary", score: 5 }),
        el("p1", { target_url: "https://m.test/pack.part1.rar", file_kind: "archives", is_multipart: true, package_name: "pack", category: "high_utility" }),
        el("p2", { target_url: "https://m.test/pack.part2.rar", file_kind: "archives", is_multipart: true, package_name: "pack", category: "high_utility" }),
      ],
    } as never,
  }, {
    id: "c2", url: "https://short.test/abc", parentId: "m:c1:btn", loading: true, headless: true, startedAt: 2,
  }],
  resolutions: {}, resolveErrors: {}, resolving: new Set(),
  batches: [{
    batch_id: "b1", request_id: "r", protocol_version: "1", extension_origin: "x", page_origin: "https://yt.test", page_url: "https://yt.test/w",
    state: "pending", acknowledged: false, imported_task_ids: [], created_at: 0, updated_at: 0,
    candidates: [{ url: "https://cdn.yt.test/v.mp4", filename: "v.mp4", file_kind: "video", confidence: 0.9, size: 10 }],
  }],
  entries: [],
};

const tree = buildTree(data);
assert.equal(tree.length, 2, "a crawl and a capture at the top; the followed crawl is nested");
assert.equal(tree[0].via, "Explored");
assert.equal(tree[1].via, "Captured");

const ids: string[] = [];
walk(tree, (n) => ids.push(n.id));
assert.ok(ids.includes("crawl:c2"), "followed crawl hangs under the row it came from");
const btn = tree[0].children.flatMap((g) => g.children).find((n) => n.id === "m:c1:btn");
assert.equal(btn?.type, "button", "a POST mirror control with an archive hint must be followed");
assert.equal(btn?.children[0]?.id, "crawl:c2");
assert.equal(btn?.children[0]?.busy, "Opening in browser…");

// Files rated against a request: grouped by how sure the engine is, with gates as tags only.
const ratedTree = (chances: number[], extra: Record<string, unknown> = {}, gates: unknown[] = []) => buildTree({
  ...data, batches: [], crawls: [{
    id: "r1", url: "https://site.test/tool", loading: false, headless: false, startedAt: 1, request: "tool for mac",
    response: {
      url: "https://site.test/tool", title: "Tool", total_elements: 9, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
      pick: { request: "tool for mac", pages: ["https://site.test/tool"], stopped: "sure", files: chances.length, none: 0.1, gates },
      elements: [
        ...chances.map((chance, i) => el(`f${i}`, { target_url: `https://site.test/f${i}.zip`, file_kind: "archives", score: 10, chance, found_on: "https://site.test/get", ...extra })),
        el("unrated", { target_url: "https://site.test/z.zip", file_kind: "archives", score: 95, category: "high_utility", is_best: true }),
      ],
    } as never,
  }],
})[0].children;
// A download button the search found is shown for the person to press, on the page it was found on.
const withButton = buildTree({ ...data, batches: [], crawls: [{
  id: "b1", url: "https://site.test/tool", loading: false, headless: false, startedAt: 1, request: "tool for mac",
  response: { url: "https://site.test/tool", title: "Tool", total_elements: 1, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
    pick: { request: "tool for mac", pages: ["https://site.test/tool", "https://site.test/get"], stopped: "no_more_pages", files: 0, none: 1, gates: [], buttons: ["go"] },
    elements: [el("go", { tag: "button", target_url: "", text: "Free Download", found_on: "https://site.test/get" })] } as never,
}] })[0].children;
assert.equal(withButton[0].label, "Download buttons you can try");
assert.deepEqual(withButton[0].children.map((n) => [n.type, n.chance]), [["button", undefined]], "a button is offered without a made-up percentage");

const strong = ratedTree([0.91, 0.04, 0.02]);
assert.equal(strong[0].label, "Strong match");
assert.deepEqual(strong[0].children.map((n) => [n.match, Boolean(n.best)]), [[91, true]], "the chance is shown as is, not the old score");
assert.equal(strong[1].low, true, "unlikely files are folded away");
assert.ok(!strong.some((g) => g.label !== "Strong match" && g.children.some((n) => n.best)), "only the requested file may be starred");
const likely = ratedTree([0.62, 0.3, 0.05, 0.01]);
assert.equal(likely[0].label, "Likely match");
assert.equal(likely[0].children.length, 3);
assert.ok(!likely[0].children.some((n) => n.best), "below 85% nothing is starred");
assert.equal(ratedTree([0.4, 0.3])[0].label, "Not sure, please check");
const gated = ratedTree([0.91], {}, [{ url: "https://site.test/get", page_url: "https://site.test/get", chance: 0.8, gate_type: "captcha_gate" }]);
assert.equal(gated[0].children[0].tag?.text, "CAPTCHA");
assert.equal(gated[0].children[0].match, 91, "a CAPTCHA is a tag and never lowers the chance");
assert.equal(ratedTree([0.91], { supported_site: true })[0].children[0].tag?.text, "Supported site");
const parts = ratedTree([0.9, 0.9], { is_multipart: true, multipart_base: "pack" });
assert.equal(parts[0].children[0].type, "folder", "parts of one archive are one choice");
assert.equal(parts[0].children[0].children.length, 2);

const detected = tree[0].children.find((g) => g.label === "Detected downloads")!;
assert.equal(detected.children[0].type, "folder", "multi-part files are packaged");
assert.equal(detected.children[0].children.length, 2);
const song = detected.children.find((n) => n.label === "song.flac");
assert.equal(song?.kind, "audio", "engine 'music' shows as Audio");
assert.ok(detected.children.find((n) => n.label === "movie.mkv")?.best, "top score is starred");

// Filtering by kind keeps ancestors of matching files and drops the rest.
const videoOnly: ViewState = { ...initialView, kind: "video" };
const rows = visibleRows(tree, videoOnly).map((r) => r.node.label);
assert.ok(rows.includes("movie.mkv") && rows.includes("v.mp4") && !rows.includes("song.flac"));

// The search bar looks at everything a row shows, and takes filters.
const find = (query: string, more: Partial<ViewState> = {}) => {
  const view = applySearch(tree, { ...initialView, query, ...more });
  return visibleRows(tree, view).filter((r) => view.shown?.has(r.node.id)).map((r) => r.node.label);
};
assert.ok(find("movie mkv").includes("movie.mkv") && !find("movie mkv").includes("song.flac"), "every word must match");
assert.deepEqual(find("type:audio"), ["song.flac"]);
assert.deepEqual(find("ext:mkv,flac").sort(), ["movie.mkv", "song.flac"]);
assert.ok(find("get link").length > 0, "links and buttons are found, not only files");
assert.ok(!find("type:video -movie").includes("movie.mkv") && find("type:video -movie").includes("v.mp4"));
assert.ok(find('"a post"').includes("song.flac"), "finding a page by name shows what is on it");
assert.deepEqual(find("match:>90 type:video host:gofile"), ["movie.mkv"]);
assert.deepEqual(find("is:selected", { probe: { selected: (n) => n.label === "song.flac" } }), ["song.flac"]);
assert.equal(find("https://cdn.test/song.flac").includes("song.flac"), true, "a pasted address is text, not a filter");
assert.equal(find("no-such-thing").length, 0);
const halfTyped = applySearch(tree, { ...initialView, query: "size:>" });
assert.equal(halfTyped.shown, undefined, "a half-typed filter does not blank the list");
const sized = (size: number | null) => ({ id: "s", type: "file", label: "f", url: "u", size, children: [], origin: { kind: "none" } }) as ExploreNode;
assert.equal(compileSearch("size:>500mb").matches(sized(600 * 1024 ** 2)), true);
assert.equal(compileSearch("size:>500mb").matches(sized(null)), false, "an unknown size is not a match");
assert.equal(compileSearch("size:10-50mb").matches(sized(20 * 1024 ** 2)), true);
assert.equal(compileSearch("size:10-50mb").matches(sized(60 * 1024 ** 2)), false);

// Checking a parent during a search only takes what the search shows.
{
  const view = applySearch(tree, { ...initialView, query: "type:audio" });
  const picked = setChecked(new Set(), [tree[0]], true, view);
  assert.deepEqual(selectedFiles(tree, picked, view).map((n) => n.label), ["song.flac"]);
  assert.equal(checkState(tree[0], picked, view), "on");
}

// Checking a group checks every file under it; parents become tri-state.
let sel = setChecked(new Set(), [detected], true, initialView);
assert.equal(checkState(detected, sel, initialView), "on");
sel = setChecked(sel, [song!], false, initialView);
assert.equal(checkState(detected, sel, initialView), "mixed");
assert.deepEqual(selectedFiles(tree, sel, initialView).map((n) => n.label).sort(), ["movie.mkv", "pack.part1.rar", "pack.part2.rar"]);

// Facets count downloadable files only.
const facets = facetCounts(tree, initialView);
assert.equal(facets.kinds.all, 5);
assert.equal(facets.kinds.video, 2);

// Grouping by kind re-slices the same rows.
const byKind = visibleRows(tree, { ...initialView, groupBy: "kind" }).filter((r) => r.node.type === "group").map((r) => r.node.label);
assert.deepEqual(byKind.sort(), ["Archives", "Audio", "Video"]);

// A resolved shortlink ending at a host root is a link, not a file named after the host,
// and does not duplicate the destination URL as both a hop step and final child.
const resolved = buildTree({ ...data, crawls: [data.crawls[0]], batches: [], resolutions: {
  "m:c1:btn": { final_url: "https://1fichier.com/?abc", hops: [{ hop_number: 1, input_url: "https://short.test/abc", output_url: "https://1fichier.com/?abc", strategy: "redirect", status: "ok" }] },
} });
const resolvedBtn = resolved[0].children.flatMap((g) => g.children).find((n) => n.id === "m:c1:btn")!;
assert.equal(resolvedBtn.children.length, 1);
const finalNode = resolvedBtn.children.at(-1)!;
assert.equal(finalNode.type, "link");
assert.equal(finalNode.label, "1fichier.com/?abc");

// A followed button names its file from the server, and a stop says why.
const followed = (resolution: object) => buildTree({ ...data, crawls: [data.crawls[0]], batches: [], resolutions: { "m:c1:btn": resolution as never } })[0]
  .children.flatMap((g) => g.children).find((n) => n.id === "m:c1:btn")!;
const reached = followed({ final_url: "https://cdn.test/dl?id=9", direct_url: "https://cdn.test/dl?id=9", filename: "Game v1.2.zip",
  hops: [{ hop_number: 1, input_url: "https://a.test/", output_url: "https://cdn.test/dl?id=9", strategy: "clicked “Free Download”", status: "ok" }] });
assert.equal(reached.children.at(-1)!.label, "Game v1.2.zip");
assert.equal(reached.children.at(-1)!.type, "file");
const wrapper = followed({ final_url: "https://host.test/game.zip.html", hops: [] });
assert.equal(wrapper.children.at(-1)!.type, "link");
const stopped = followed({ final_url: "https://a.test/wait", hops: [], captcha: true, error: null });
assert.equal(stopped.tag?.tone, "warn");

// Captures of the same page merge into one row; noise is tucked away and low.
const batch = (id: string, cands: object[]) => ({ batch_id: id, request_id: id, protocol_version: "1", extension_origin: "x", page_origin: "https://rt.test",
  page_url: "https://rt.test/t=1", state: "pending", acknowledged: false, imported_task_ids: [], created_at: 1, updated_at: 1, candidates: cands as never });
const merged = buildTree({ ...data, crawls: [], batches: [
  batch("b1", [{ url: "https://cdn.test/1.mp4", filename: "1.mp4", file_kind: "video", confidence: 1 }]),
  batch("b2", [{ url: "https://cdn.test/1.mp4", filename: "1.mp4", file_kind: "video", confidence: 1 },
    { url: "https://x.challenges.cloudflare.com/c", file_kind: "other", confidence: 1, noise: "site infrastructure" }]),
] });
assert.equal(merged.length, 1);
assert.deepEqual(merged[0].batchIds, ["b1", "b2"]);
assert.equal(merged[0].children.filter((c) => c.type === "file").length, 1, "same address once");
const noiseGroup = merged[0].children.find((c) => c.type === "group")!;
assert.ok(noiseGroup.low && noiseGroup.children[0].low);
assert.equal(facetCounts(merged, initialView).kinds.all, 1, "noise is not counted in filters");

// Only promising branches start open.
assert.equal(isOpen(merged[0], initialView), true, "page with a 100% file opens");
assert.equal(isOpen(noiseGroup, initialView), false);
const possible = tree[0].children.find((g) => g.label === "Possible buttons")!;
assert.equal(isOpen(possible, initialView), false, "no high scorer inside, so collapsed");

// Several hosts can be shown at once.
const twoHosts = visibleRows(tree, { ...initialView, hosts: ["gofile.io", "cdn.yt.test"] }).filter((r) => r.node.type === "file").map((r) => r.node.label);
assert.deepEqual(twoHosts.sort(), ["movie.mkv", "v.mp4"]);

// Grouping by site: two pages on one site sit under one site header.
{
  assert.equal(siteOf("https://v3.rutrk.org/a"), "rutrk.org");
  assert.equal(siteOf("https://files.example.co.uk/x"), "example.co.uk");
  const twoPages = buildTree({ ...data, crawls: [], batches: [
    batch("p1", [{ url: "https://a.test/1.mp4", filename: "1.mp4", file_kind: "video", confidence: 1 }]),
    { ...batch("p2", [{ url: "https://b.test/2.mp4", filename: "2.mp4", file_kind: "video", confidence: 0.5 }]), page_url: "https://rt.test/other" },
  ] });
  const siteRows = visibleRows(twoPages, initialView);
  assert.equal(siteRows[0].node.type, "site");
  assert.equal(siteRows[0].node.children.length, 2);
  assert.equal(siteRows[1].depth, 1, "pages sit under the site");
}

// An index page with only post links shows them open, once each, as "Pages on this site".
{
  const idx = buildTree({ ...data, batches: [], crawls: [{ id: "i1", url: "https://blog.test/", loading: false, headless: false, startedAt: 1,
    response: { url: "https://blog.test/", title: "Blog", total_elements: 4, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements: [
      el("p1", { target_url: "https://www.blog.test/game-one-v1-2/", text: "Game One (V1.2)", category: "secondary", score: 15 }),
      el("p1b", { target_url: "https://www.blog.test/game-one-v1-2/", text: "Game One (V1.2) full title", category: "secondary", score: 15 }),
      el("cat", { target_url: "https://www.blog.test/category/games/", text: "Category", category: "secondary", score: 0 }),
      el("ext", { target_url: "https://elsewhere.test/x", text: "Some other long link", category: "secondary", score: 0 }),
    ] } as never }] });
  const posts = idx[0].children.find((g) => g.label.startsWith("Pages on this site"))!;
  assert.equal(posts.children.length, 1, "thumbnail and title link collapse to one");
  assert.equal(posts.children[0].label, "Game One (V1.2) full title");
  assert.equal(isOpen(posts, initialView), true);
}

// Option A: a release mirrored on several hosters nests as Release / <Host>, in ranked
// order, with only the ranker's winner starred; optional packs and page chrome stay out.
{
  const stem = "Cyberpunk_2077_--_fitgirl-repacks.site_--_";
  const parts = (host: string, n: number, extra: Record<string, unknown> = {}) =>
    Array.from({ length: n }, (_, i) => el(`${host}-${i + 1}`, {
      target_url: `https://${host}/f${i}`, host, mirror_host: host, filename_hint: `${stem}.part${String(i + 1).padStart(2, "0")}.rar`,
      file_kind: "archives", is_multipart: true, package_name: stem, logical_group_id: "g-core", payload_role: "core_payload",
      category: "high_utility", score: 90, ...extra,
    }));
  const optional = (host: string) => el(`${host}-es`, {
    target_url: `https://${host}/es`, host, mirror_host: host, filename_hint: "fg-selective-spanish-vo.bin",
    file_kind: "archives", payload_role: "selective_language", category: "high_utility", score: 100,
  });
  const fg = buildTree({ ...data, batches: [], crawls: [{ id: "fg", url: "https://fitgirl-repacks.site/cyberpunk-2077/", loading: false, headless: false, startedAt: 1,
    response: { url: "https://fitgirl-repacks.site/cyberpunk-2077/", title: "Cyberpunk 2077", total_elements: 0, ads_stripped: 0, used_headless: false, has_countdown_timer: false, elements: [
      optional("datanodes.to"), optional("fuckingfast.co"),
      ...parts("datanodes.to", 3), ...parts("fuckingfast.co", 3, { score: 95 }).map((e, i) => (i === 0 ? { ...e, is_best: true } : e)),
      ...parts("filekeeper.net", 2, { package_name: "Cyberpunk_2077_-_fitgirl-repacks.site_-_" }),
      el("rdr2", { tag: "img", target_url: "https://fitgirl-repacks.site/rdr2.jpg", file_kind: "images", dom_region: "aside", is_chrome: true, category: "high_utility", score: 95 }),
    ] } as never }] });
  const det = fg[0].children.find((g) => g.label === "Detected downloads")!;
  assert.equal(det.children.length, 1, "three mirrors of one release make one folder; sidebar covers are not detected");
  const release = det.children[0];
  assert.deepEqual(release.children.map((m) => m.label), ["fuckingfast.co", "datanodes.to", "filekeeper.net"], "winner first, never reversed");
  assert.deepEqual(release.children.map((m) => m.children.length), [3, 3, 2], "parts stay with their own hoster");
  const starred: string[] = [];
  walk(fg, (n) => { if (n.best) starred.push(n.id); });
  assert.deepEqual(starred.filter((id) => id.includes("/pkg:")), ["fg/pkg:g-core/fuckingfast.co"], "only the top core mirror is starred");
  assert.ok(!starred.some((id) => id.includes("-es")), "a language pack is never the best match");
  const opt = fg[0].children.find((g) => g.label === "Optional & Language Packs")!;
  assert.equal(isOpen(opt, initialView), false, "optional packs start collapsed");
  assert.deepEqual(opt.children.map((f) => f.label).sort(), ["datanodes.to", "fuckingfast.co"], "one subfolder per hoster");
  assert.ok(!fg[0].children.filter((g) => g.label !== "Other links").flatMap((g) => g.children).some((n) => n.label.includes("rdr2")),
    "sidebar chrome is only in Other links");
}

// Linked-parts mirrors (e.g. bluemediafiles wrappers with file_kind="other") remain selectable and actionable as a group.
{
  const linked = (host: string, best = false) => Array.from({ length: 3 }, (_, i) => el(`${host}-${i + 1}`, {
    target_url: `https://bluemediafiles.com/url-generator.php?part=${host}-${i + 1}`,
    text: `Part ${i + 1}`,
    host: "bluemediafiles.com",
    mirror_host: host,
    file_kind: "other",
    is_multipart: true,
    multipart_format: "linked_parts",
    multipart_part: i + 1,
    multipart_total: 3,
    package_name: "Attack on Titan 3",
    logical_group_id: "row:megaup",
    payload_role: "core_payload",
    category: "high_utility",
    score: 98,
    is_best: best,
  }));
  const igg = buildTree({ ...data, batches: [], crawls: [{ id: "igg", url: "https://igg-games.com/aot3.html", loading: false, headless: false, startedAt: 1,
    response: { url: "https://igg-games.com/aot3.html", title: "Attack on Titan 3", total_elements: 6, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
      elements: [...linked("megaup.net", true), ...linked("1fichier", false)] } as never }] });
  const det = igg[0].children.find((g) => g.label === "Detected downloads")!;
  const megaup = det.children[0].children.find((m) => m.label === "megaup.net")!;
  assert.equal(followablesUnder(megaup, initialView).length, 3);
  let sel = setChecked(new Set(), [megaup], true, initialView);
  assert.equal(checkState(megaup, sel, initialView), "on");
  assert.equal(selectedFollowables(igg, sel, initialView).length, 3);
  sel = setChecked(sel, [megaup.children[0]], false, initialView);
  assert.equal(checkState(megaup, sel, initialView), "mixed");
  assert.equal(selectedFollowables(igg, sel, initialView).length, 2);
}

// Ctrl+A / Select All -> Delete removes topmost selected headers (site/source/group)
// without leaving empty parent shells behind or duplicating child deletions.
{
  const allRows = visibleRows(tree, initialView);
  const allSelected = setChecked(new Set(), allRows.map((r) => r.node), true, initialView);
  const removeRoots = selectedRemoveTargets(allRows, allSelected);
  assert.deepEqual(removeRoots.map((n) => n.id), tree.map((r) => r.id));
  const childOnly = allRows.find((r) => r.node.label === "song.flac")!;
  assert.deepEqual(selectedRemoveTargets(allRows, new Set([childOnly.node.id])).map((n) => n.label), ["song.flac"]);
}

// Score-0 UI buttons (search, filter, save preferences) stay in "Other links", never "Possible buttons".
{
  const uiChrome = buildTree({
    ...data,
    batches: [],
    crawls: [{
      id: "ui-btn",
      url: "https://example.test/post",
      loading: false,
      headless: false,
      startedAt: 1,
      response: {
        url: "https://example.test/post",
        title: "Post",
        total_elements: 2,
        ads_stripped: 0,
        used_headless: false,
        has_countdown_timer: false,
        elements: [
          el("search", { tag: "button", text: "🔍", target_url: "", host: "", score: 0, category: "secondary" }),
          el("real-btn", { tag: "button", text: "Download", target_url: "", host: "", score: 50, category: "candidate" }),
          el("js-anchor", { tag: "a", text: "Link 1", target_url: "", host: "", score: 50, category: "candidate", followable: true, element_id: "link1" }),
        ],
      } as never,
    }],
  });
  const promising = uiChrome[0].children.find((g) => g.label === "No confident download detected — possible next steps");
  const possible = uiChrome[0].children.find((g) => g.label === "Possible buttons");
  const otherGroup = uiChrome[0].children.find((g) => g.label === "Other links");
  assert.deepEqual(promising?.children.map((n) => n.id), ["m:ui-btn:real-btn", "m:ui-btn:js-anchor"]);
  assert.equal(promising?.children[1]?.type, "button", "href-less JS <a> must be typed as button so Follow clicks it instead of re-crawling the page");
  assert.equal(possible, undefined);
  assert.deepEqual(otherGroup?.children.map((n) => n.id), ["m:ui-btn:search"]);
}

// Pressing Enter in the Explore search bar on a text query never jumps into results or triggers downloads.
{
  assert.equal(searchBarKeyAction("Enter", "link 1", true), "noop");
  assert.equal(searchBarKeyAction("Enter", "", true), "noop");
  assert.equal(searchBarKeyAction("Enter", "https://ddlbase.com/buffalo-66", true), "explore");
  assert.equal(searchBarKeyAction("ArrowDown", "link 1", true), "enter-results");
  assert.equal(searchBarKeyAction("ArrowDown", "link 1", false), null);
  assert.equal(searchBarKeyAction("Escape", "link 1", true), "clear");
  assert.equal(searchBarKeyAction("Escape", "", true), null);
}

// Pressing Enter on container/header rows in the Explore tree only toggles expand/collapse, never bulk-downloads.
{
  const sourceNode = tree[0];
  const groupNode = detected;
  const folderNode = detected.children[0];
  const fileNode = song!;
  const otherFile = detected.children.find((n) => n.label === "movie.mkv")!;
  const multiSelection = [fileNode, otherFile];

  assert.equal(exploreEnterAction(sourceNode, multiSelection), "toggle-open");
  assert.equal(exploreEnterAction(groupNode, multiSelection), "toggle-open");
  assert.equal(exploreEnterAction(folderNode, multiSelection), "toggle-open");
  assert.equal(exploreEnterAction({ ...sourceNode, type: "site" }, multiSelection), "toggle-open");
  assert.equal(exploreEnterAction(fileNode, []), "primary");
  assert.equal(exploreEnterAction(fileNode, [fileNode]), "primary");
  assert.equal(exploreEnterAction(fileNode, multiSelection), "download-selection");
  assert.equal(exploreEnterAction(btn!, multiSelection), "primary");
}

// "Download best match" on an ad page with no files never queues its adverts, social links or close button.
{
  const page = (elements: unknown[]) => buildTree({ ...data, batches: [], crawls: [{
    id: "ad", url: "https://anchoreth.com/r-adsh", loading: false, headless: false, startedAt: 1,
    response: { url: "https://anchoreth.com/r-adsh", title: "Safe Link", elements } as never,
  }] })[0];
  const leftovers = [
    el("store", { target_url: "https://chromewebstore.google.com/detail/x", category: "secondary", score: 0, followable: true }),
    el("close", { tag: "button", text: "\u00d7", target_url: "", category: "secondary", score: 0, followable: true }),
    el("social", { target_url: "https://www.instagram.com/adshrink.it/", category: "secondary", score: 0, followable: true }),
  ];
  const adPage = page(leftovers);
  assert.equal(followablesUnder(adPage, initialView).length, 3, "the links stay visible and can still be picked by hand");
  assert.deepEqual(bestTargetsUnder(adPage, initialView), []);
  const starred = page([...leftovers,
    el("mirror", { target_url: "https://vikingfile.com/f/a", category: "high_utility", score: 95, followable: true, is_best: true })]);
  assert.deepEqual(bestTargetsUnder(starred, initialView).map((n) => n.url), ["https://vikingfile.com/f/a"]);
  assert.ok(bestTargetsUnder(tree[0], initialView).length > 0, "pages with files still download them");
}

// Row windowing math: exact heights, cumulative offsets, binary-search slice, and spacer sum === total height.
{
  const makeRow = (type: ExploreNode["type"], depth: number, idx: number): Row => ({
    node: { id: `r${idx}`, type, label: `r${idx}`, children: [], origin: { kind: "none" } },
    depth,
    parent: null,
    flat: false,
  });
  const sample: Row[] = [
    makeRow("site", 0, 0),
    makeRow("source", 1, 1),
    makeRow("group", 2, 2),
    ...Array.from({ length: 200 }, (_, i) => makeRow("file", 3, i + 3)),
  ];
  assert.equal(exploreRowHeight(sample[0]), 46);
  assert.equal(exploreRowHeight(sample[1]), 36);
  assert.equal(exploreRowHeight(sample[2]), 26);
  assert.equal(exploreRowHeight(sample[3]), 30);

  const offsets = buildRowOffsets(sample);
  assert.equal(offsets.length, sample.length + 1);
  assert.equal(offsets[0], 0);
  const totalHeight = offsets[offsets.length - 1];
  assert.equal(totalHeight, 46 + 36 + 26 + 200 * 30);

  const topWin = computeRowWindow(offsets, 0, 300, 5);
  assert.equal(topWin.start, 0);
  assert.equal(topWin.topPad, 0);
  assert.ok(topWin.end < 30, "top window only mounts visible rows + overscan");
  const renderedHeightTop = offsets[topWin.end] - offsets[topWin.start];
  assert.equal(topWin.topPad + renderedHeightTop + topWin.bottomPad, totalHeight);

  const midWin = computeRowWindow(offsets, 3000, 300, 5);
  assert.ok(midWin.start > 80 && midWin.end < 130);
  const renderedHeightMid = offsets[midWin.end] - offsets[midWin.start];
  assert.equal(midWin.topPad + renderedHeightMid + midWin.bottomPad, totalHeight);

  const emptyWin = computeRowWindow([0], 0, 300, 5);
  assert.deepEqual(emptyWin, { start: 0, end: 0, topPad: 0, bottomPad: 0 });
}

// Low-confidence visibility guardrail (Track #12):
// Successful explicit crawls must surface discovered links even when nothing hits high_utility,
// without inflating their score or starring them.
{
  const lowOnlyData: ExploreData = {
    crawls: [{
      id: "parent", url: "https://anime.test/show", loading: false, headless: false, startedAt: 1,
      response: {
        url: "https://anime.test/show", title: "Show", total_elements: 2, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [
          el("hsa1", { text: "HSA DD", target_url: "https://locker.test/ep1-6", host: "locker.test", score: 27, category: "secondary", followable: true }),
          el("nav1", { text: "Home", target_url: "https://anime.test/", host: "anime.test", score: 5, category: "secondary", is_chrome: true, followable: true }),
        ],
      } as never,
    }, {
      id: "child", url: "https://locker.test/ep1-6", parentId: "m:parent:hsa1", loading: false, headless: false, startedAt: 2,
      response: {
        url: "https://locker.test/ep1-6", title: "Episodes 1-6", total_elements: 2, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [
          el("ep1", { text: "HSA 1", target_url: "https://hub.test/drive/1", host: "hub.test", score: 9, category: "secondary", followable: true }),
          el("ep2", { text: "HSA 1", target_url: "https://hub.test/drive/2", host: "hub.test", score: 10, category: "secondary", followable: true }),
        ],
      } as never,
    }],
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  };
  const lowTree = buildTree(lowOnlyData);
  const lowRows = visibleRows(lowTree, { ...initialView, showLow: false }).map((r) => r.node);
  assert.ok(lowRows.some((n) => n.id === "m:parent:hsa1"), "low-confidence non-chrome link stays visible");
  assert.ok(!lowRows.some((n) => n.id === "m:parent:nav1"), "chrome noise stays collapsed/hidden");
  assert.ok(lowRows.some((n) => n.id === "m:child:ep1") && lowRows.some((n) => n.id === "m:child:ep2"), "followed low-confidence crawl opens and reveals its links");
  assert.ok(lowRows.some((n) => n.type === "group" && n.label.startsWith("No confident download detected")), "communicates low confidence explicitly");
  const ep1 = lowRows.find((n) => n.id === "m:child:ep1")!;
  assert.equal(ep1.match, 9, "visibility never inflates confidence score");
  assert.ok(!ep1.best, "visibility never stars a low-confidence link");

  // Low-confidence candidate buttons also stay visible with honest label.
  const lowCandData: ExploreData = {
    crawls: [{
      id: "cand1", url: "https://site.test/dl", loading: false, headless: false, startedAt: 1,
      response: {
        url: "https://site.test/dl", title: "Page", total_elements: 1, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [el("b1", { text: "Mirror 1", target_url: "https://m.test/1", score: 25, category: "candidate", followable: true })],
      } as never,
    }],
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  };
  const candRows = visibleRows(buildTree(lowCandData), { ...initialView, showLow: false }).map((r) => r.node);
  assert.ok(candRows.some((n) => n.id === "m:cand1:b1"), "low-confidence candidate button stays visible");
  assert.equal(candRows.find((n) => n.id === "m:cand1:b1")?.match, 25);
  assert.ok(!candRows.find((n) => n.id === "m:cand1:b1")?.best);

  // pikahd.co shape: stray candidate posters/homepage must NOT bury a repeated external-host cluster (>= 3 links),
  // while internal secondary links stay collapsed inside Other links.
  const clusterData: ExploreData = {
    crawls: [{
      id: "pika", url: "https://new.pikahd.test/show", loading: false, headless: false, startedAt: 1,
      response: {
        url: "https://new.pikahd.test/show", title: "Show", total_elements: 9, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [
          el("poster", { text: "Download Poster", target_url: "https://img.cdn.test/p.jpg", host: "img.cdn.test", file_kind: "pictures", score: 45, category: "candidate" }),
          el("home", { text: "Site Home", target_url: "https://new.pikahd.test/", host: "new.pikahd.test", score: 42, category: "candidate", followable: true }),
          el("pic1", { text: "shot1", target_url: "https://catimg.test/1.jpg", host: "catimg.test", file_kind: "pictures", score: 29, category: "secondary", followable: true }),
          el("pic2", { text: "shot2", target_url: "https://catimg.test/2.jpg", host: "catimg.test", file_kind: "pictures", score: 29, category: "secondary", followable: true }),
          el("pic3", { text: "shot3", target_url: "https://catimg.test/3.jpg", host: "catimg.test", file_kind: "pictures", score: 29, category: "secondary", followable: true }),
          el("int1", { text: "Cat 1", target_url: "https://new.pikahd.test/cat/1", host: "new.pikahd.test", score: 20, category: "secondary", followable: true }),
          el("int2", { text: "Cat 2", target_url: "https://new.pikahd.test/cat/2", host: "new.pikahd.test", score: 20, category: "secondary", followable: true }),
          el("int3", { text: "Cat 3", target_url: "https://new.pikahd.test/cat/3", host: "new.pikahd.test", score: 20, category: "secondary", followable: true }),
          ...Array.from({ length: 28 }, (_, i) => el(`km${i + 1}`, {
            text: i < 4 ? "1080p x264" : "720p HEVC",
            target_url: `https://links.kmhd.test/file/${i + 1}`,
            host: "links.kmhd.test",
            score: i < 4 ? 16 : 6,
            category: "secondary",
            followable: true,
          })),
        ],
      } as never,
    }],
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  };
  const clusterRows = visibleRows(buildTree(clusterData), { ...initialView, showLow: false }).map((r) => r.node);
  const shownKm = clusterRows.filter((n) => n.id.startsWith("m:pika:km"));
  assert.equal(shownKm.length, 28, "all 28 external cluster links surface without screenshots displacing them");
  assert.ok(!clusterRows.some((n) => n.id === "m:pika:pic1"), "pictures stay out of surfaced external cluster");
  assert.ok(!clusterRows.some((n) => n.id === "m:pika:int1"), "internal secondary cluster stays collapsed");
  assert.equal(clusterRows.find((n) => n.id === "m:pika:km5")?.match, 6, "true low score preserved");
  assert.ok(!clusterRows.find((n) => n.id === "m:pika:km1")?.best, "never stars low-confidence cluster");

  // Active search bug: searching "1080p" and clicking a matching link that opens a locked page
  // containing "Click to Unlock Links" (zero "1080p" matches) must keep the unlock button visible.
  const searchNestedTree = buildTree({
    crawls: [{
      id: "s1", url: "https://new.pikahd.test/show", loading: false, headless: false, startedAt: 1,
      response: {
        url: "https://new.pikahd.test/show", title: "Show", total_elements: 1, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [el("k1", { text: "1080p HEVC", target_url: "https://links.kmhd.test/file/1", host: "links.kmhd.test", score: 16, category: "secondary", followable: true })],
      } as never,
    }, {
      id: "s2", url: "https://links.kmhd.test/locked", parentId: "m:s1:k1", loading: false, headless: false, startedAt: 2,
      response: {
        url: "https://links.kmhd.test/locked", title: "", total_elements: 1, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [el("unlock", { tag: "button", text: "Click to Unlock Links", target_url: "https://links.kmhd.test/locked", method: "POST", host: "links.kmhd.test", score: 55, category: "candidate", followable: true })],
      } as never,
    }],
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  });
  const searchView = applySearch(searchNestedTree, { ...initialView, query: "1080p" });
  const searchLabels = visibleRows(searchNestedTree, searchView).map((r) => r.node.label);
  assert.ok(searchLabels.some((l) => l.includes("Click to Unlock Links")), `expected unlock button visible during search, got: ${searchLabels.join(", ")}`);

  // Step 4: Dead-link badge excludes 404 mirror from bestTargetsUnder and surfaces section_heading on identical "Download" rows
  const deadAndHeadingData: ExploreData = {
    crawls: [{
      id: "dh1", url: "https://hub.test/show", loading: false, headless: false, startedAt: 1,
      response: {
        url: "https://hub.test/show", title: "Show", total_elements: 3, ads_stripped: 0, used_headless: false, has_countdown_timer: false,
        elements: [
          el("dead1", { text: "Download", section_heading: "Episode 1", target_url: "https://share.test/gone", host: "share.test", score: 90, category: "high_utility", is_best: true, followable: true }),
          el("live1", { text: "Download", section_heading: "Episode 1", target_url: "https://cdn.test/ep1.mkv", host: "cdn.test", score: 82, category: "high_utility", file_kind: "video", followable: false }),
          el("live2", { text: "Download", section_heading: "Episode 2", target_url: "https://locker.test/ep2", host: "locker.test", score: 60, category: "candidate", followable: true }),
        ],
      } as never,
    }],
    fileDetails: {
      "https://share.test/gone": { name: "", size: null, files: 0, kind: "", dead: true, status: 404, error: "File not found" },
    },
    resolutions: {}, resolveErrors: {}, resolving: new Set(), batches: [], entries: [],
  };
  const dhTree = buildTree(deadAndHeadingData);
  const allNodes: ExploreNode[] = [];
  const collectAll = (ns: ExploreNode[]) => { for (const x of ns) { allNodes.push(x); collectAll(x.children); } };
  collectAll(dhTree);
  const deadNode = allNodes.find((n) => n.id === "m:dh1:dead1")!;
  assert.equal(deadNode.tag?.text, "Dead (404)", "404 FileDetails renders Dead (404) badge");
  assert.equal(deadNode.followable, false, "dead link is marked unfollowable");
  assert.equal(deadNode.best, false, "dead link loses star");
  const targets = bestTargetsUnder(dhTree[0], initialView);
  assert.ok(!targets.some((t) => t.id === "m:dh1:dead1"), "dead link excluded from bestTargetsUnder");
  assert.ok(targets.some((t) => t.id === "m:dh1:live1"), "surviving mirror selected as best target");
  const ep2Node = allNodes.find((n) => n.id === "m:dh1:live2")!;
  assert.ok(ep2Node.sub?.includes("Episode 2"), `section_heading disambiguates identical Download rows, got: ${ep2Node.sub}`);
}

// V7 Track #12: Explicit Visibility / Recommendation / Automation UI policy tiers
{
  const rec = classifyCrawlVisibility(true, 92, false);
  assert.equal(rec.band, "recommended");
  assert.equal(rec.recommended, true);
  assert.equal(rec.autoEligible, true);

  const mid = classifyCrawlVisibility(false, 74, true);
  assert.equal(mid.band, "recommended");
  assert.equal(mid.recommended, true);
  assert.equal(mid.autoEligible, false);

  const poss = classifyCrawlVisibility(false, 42, true);
  assert.equal(poss.band, "possible");
  assert.equal(poss.recommended, false);
  assert.equal(poss.autoEligible, false);

  const low = classifyCrawlVisibility(false, 9, false);
  assert.equal(low.band, "low");
  assert.equal(low.recommended, false);
  assert.equal(low.autoEligible, false);
}

console.log("Explore model tests passed");
