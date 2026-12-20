import assert from "node:assert/strict";
import { compileSearch, searchBarKeyAction } from "../src/figma/pages/explore/exploreSearch.ts";
import { buildTree, siteOf, walk, type ExploreData, type ExploreNode } from "../src/figma/pages/explore/exploreModel.ts";
import {
  applySearch, buildRowOffsets, checkState, computeRowWindow, exploreEnterAction, exploreRowHeight, facetCounts, followablesUnder, initialView, isOpen, selectedFiles, selectedFollowables, selectedRemoveTargets, setChecked, visibleRows, type Row, type ViewState,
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
  const promising = uiChrome[0].children.find((g) => g.label === "Most promising");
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

console.log("Explore model tests passed");
