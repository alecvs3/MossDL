// Right-click menus for Explore rows. Each entry calls back into the page,
// which does the engine work; this file only decides what makes sense where.
import { ic } from "../../icons";
import type { MenuEntry } from "../../ui/ActionMenu";
import { KINDS } from "../../../lib/fileKinds";
import { tr } from "../../../lib/i18nBridge";
import type { ExploreNode } from "./exploreModel";
import { isDownloadable, isFollowableTarget, type CheckState } from "./exploreView";

export interface MenuActions {
  download: (nodes: ExploreNode[], opts?: { pickFolder?: boolean; includeLinks?: boolean }) => void;
  follow: (n: ExploreNode, headless?: boolean) => void;
  followMany: (nodes: ExploreNode[], headless?: boolean) => void;
  reexplore: (n: ExploreNode, headless: boolean) => void;
  copy: (text: string, what: string) => void;
  openExternal: (url: string) => void;
  /** Show the row's page inside MossDL; undefined when the row has none. */
  showPage: (n: ExploreNode) => (() => void) | undefined;
  setChecked: (nodes: ExploreNode[], on: boolean) => void;
  selectWhere: (pred: (n: ExploreNode) => boolean) => void;
  filterKind: (kind: string) => void;
  filterHost: (host: string) => void;
  toggleOpen: (n: ExploreNode, open?: boolean) => void;
  openAll: (n: ExploreNode, open: boolean) => void;
  remove: (nodes: ExploreNode[]) => void;
  /** Stream captures (HLS/DASH/media): pick a quality and merge. */
  media: (n: ExploreNode) => void;
  /** Show what an archive holds; `parts` are its links in order. */
  preview: (parts: ExploreNode[]) => void;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function exploreMenu(n: ExploreNode, ctx: {
  actions: MenuActions;
  open: boolean;
  check: CheckState;
  files: ExploreNode[];
  followables: ExploreNode[];
  selection: ExploreNode[];
  followSelection: ExploreNode[];
  bestTargets: ExploreNode[];
  queued: (n: ExploreNode) => boolean;
  mediaEligible: (n: ExploreNode) => boolean;
  /** The parts of the one archive these rows are, or null. */
  archive: (nodes: ExploreNode[]) => ExploreNode[] | null;
}): MenuEntry[] {
  const { actions: a, open, check, files, followables, selection, followSelection } = ctx;
  const combinedSelection = [...selection, ...followSelection];
  const hasMixedOrFiles = selection.length > 0;
  const selNoun = hasMixedOrFiles ? "file" : "part";
  const preview = (nodes: ExploreNode[]): MenuEntry[] => {
    const parts = ctx.archive(nodes);
    return parts ? [{ label: "Preview contents…", icon: ic.kindArchive, onSelect: () => a.preview(parts) }] : [];
  };

  // Right-clicking inside a multi-row selection acts on the whole selection.
  if (combinedSelection.length > 1 && combinedSelection.some((s) => s.id === n.id)) {
    return [
      { heading: plural(combinedSelection.length, `selected ${selNoun}`) },
      { label: `Add ${plural(combinedSelection.length, selNoun)} to Downloads`, icon: ic.download, kbd: "Enter", onSelect: () => a.download(combinedSelection, { includeLinks: true }) },
      { label: "Download to folder…", icon: ic.folder, onSelect: () => a.download(combinedSelection, { pickFolder: true, includeLinks: true }) },
      ...preview(combinedSelection),
      ...(followSelection.length ? [
        { label: `Follow ${plural(followSelection.length, "link")}`, icon: ic.play, onSelect: () => a.followMany(followSelection) },
        { label: `Follow ${plural(followSelection.length, "link")} in browser`, icon: ic.globe, onSelect: () => a.followMany(followSelection, true) },
      ] : []),
      "-",
      { label: `Copy ${plural(combinedSelection.length, "address")}`, icon: ic.copy, kbd: "Ctrl+C", onSelect: () => a.copy(combinedSelection.map((s) => s.url).join("\n"), "addresses") },
      { label: "Copy file names", onSelect: () => a.copy(combinedSelection.map((s) => s.label).join("\n"), "file names") },
      "-",
      { label: "Clear selection", kbd: "Esc", onSelect: () => a.setChecked(combinedSelection, false) },
      { label: `Remove ${plural(combinedSelection.length, "row")} from Explore`, icon: ic.trash, kbd: "Del", danger: true, onSelect: () => a.remove(combinedSelection) },
    ];
  }

  const show = a.showPage(n);
  const page: MenuEntry[] = show ? [{ label: tr("exploreExt.pageShow", "Show the page"), icon: ic.eye, onSelect: show }] : [];

  const expand: MenuEntry[] = n.children.length ? [
    { label: open ? "Collapse" : "Expand", icon: open ? ic.collapse : ic.expand, kbd: open ? "←" : "→", onSelect: () => a.toggleOpen(n) },
    { label: "Expand everything below", kbd: "*", onSelect: () => a.openAll(n, true) },
  ] : [];
  const select: MenuEntry = { label: check === "on" ? "Unselect" : "Select", kbd: "Space", onSelect: () => a.setChecked([n], check !== "on") };

  if (isDownloadable(n)) {
    const kind = n.kind && KINDS[n.kind] ? KINDS[n.kind] : null;
    return [
      { label: ctx.queued(n) ? "Add to Downloads again" : "Add to Downloads", icon: ic.download, kbd: "Enter", onSelect: () => a.download([n]) },
      { label: "Download to folder…", icon: ic.folder, onSelect: () => a.download([n], { pickFolder: true }) },
      ...preview([n]),
      ...(ctx.mediaEligible(n) ? [{ label: "Choose quality and merge streams…", icon: ic.layers, onSelect: () => a.media(n) }] : []),
      "-",
      select,
      ...(kind ? [
        { label: `Select all ${kind.label.toLowerCase()}`, onSelect: () => a.selectWhere((x) => x.kind === n.kind) },
        { label: `Show only ${kind.label.toLowerCase()}`, icon: ic.sliders, onSelect: () => a.filterKind(n.kind!) },
      ] : []),
      ...(n.host ? [
        { label: `Select everything from ${n.host}`, onSelect: () => a.selectWhere((x) => x.host === n.host) },
        { label: `Show ${n.host} in the filter`, icon: ic.sliders, onSelect: () => a.filterHost(n.host!) },
      ] : []),
      "-",
      { label: "Copy address", icon: ic.copy, kbd: "Ctrl+C", onSelect: () => a.copy(n.url!, "address") },
      { label: "Copy file name", onSelect: () => a.copy(n.label, "file name") },
      { label: "Open in browser", icon: ic.externalLink, onSelect: () => a.openExternal(n.url!) },
      "-",
      { label: "Remove from Explore", icon: ic.trash, kbd: "Del", danger: true, onSelect: () => a.remove([n]) },
    ];
  }

  if (n.type === "source" || n.type === "site") {
    const { bestTargets } = ctx;
    const allTargets = files.length ? files : followables;
    return [
      { label: "Download best match", icon: ic.download, disabled: !bestTargets.length, onSelect: () => bestTargets.length && a.download(bestTargets, { includeLinks: true }) },
      { label: `Download all ${plural(allTargets.length, files.length ? "file" : "part")}`, disabled: !allTargets.length, onSelect: () => a.download(allTargets, { includeLinks: true }) },
      ...(files.length === 0 && followables.length > 0 ? [
        { label: `Follow all ${plural(followables.length, "link")}`, icon: ic.play, onSelect: () => a.followMany(followables) },
      ] : []),
      "-",
      ...expand,
      { label: "Collapse everything below", onSelect: () => a.openAll(n, false) },
      select,
      "-",
      ...(n.origin.kind === "crawl" ? [
        { label: "Explore again", icon: ic.refreshCw, onSelect: () => a.reexplore(n, false) },
        { label: "Explore again in browser", icon: ic.globe, onSelect: () => a.reexplore(n, true) },
      ] : []),
      ...page,
      ...(n.url ? [
        { label: "Open page in browser", icon: ic.externalLink, onSelect: () => a.openExternal(n.url!) },
        { label: "Copy page address", icon: ic.copy, onSelect: () => a.copy(n.url!, "page address") },
      ] : []),
      "-",
      { label: "Remove from Explore", icon: ic.trash, kbd: "Del", danger: true, onSelect: () => a.remove([n]) },
    ];
  }

  if (n.type === "group") {
    const allTargets = files.length ? files : followables;
    return [
      ...expand,
      "-",
      { label: `Select all in “${n.label}”`, kbd: "Space", onSelect: () => a.setChecked([n], true) },
      { label: `Download all ${plural(allTargets.length, files.length ? "file" : "link")}`, icon: ic.download, disabled: !allTargets.length, onSelect: () => a.download(allTargets, { includeLinks: true }) },
      ...preview(allTargets),
      { label: "Copy all addresses", icon: ic.copy, disabled: !allTargets.length, onSelect: () => a.copy(allTargets.map((f) => f.url).join("\n"), "addresses") },
    ];
  }

  // Buttons, steps, mirrors and folders.
  const folderTargets = files.length ? files : followables;
  const folderNoun = files.length ? "file" : "part";
  return [
    ...(n.followable ? [
      { label: n.children.length ? "Follow again" : "Follow", icon: ic.play, kbd: "Enter", onSelect: () => a.follow(n) },
      { label: "Follow in browser", icon: ic.globe, onSelect: () => a.follow(n, true) },
      ...(isFollowableTarget(n) ? [
        { label: "Add to Downloads", icon: ic.download, onSelect: () => a.download([n], { includeLinks: true }) },
        ...preview([n]),
      ] : []),
    ] : []),
    ...(folderTargets.length ? [
      { label: `Download all ${plural(folderTargets.length, folderNoun)}`, icon: ic.download, onSelect: () => a.download(folderTargets, { includeLinks: true }) },
      { label: "Download all to folder…", icon: ic.folder, onSelect: () => a.download(folderTargets, { pickFolder: true, includeLinks: true }) },
      ...(n.followable ? [] : preview(folderTargets)),
      ...(files.length === 0 && followables.length > 0 ? [
        { label: `Follow all ${plural(followables.length, "part")}`, icon: ic.play, onSelect: () => a.followMany(followables) },
        { label: "Follow all in browser", icon: ic.globe, onSelect: () => a.followMany(followables, true) },
      ] : []),
    ] : []),
    ...expand,
    select,
    "-",
    ...page,
    ...(n.url ? [
      { label: "Copy address", icon: ic.copy, kbd: "Ctrl+C", onSelect: () => a.copy(n.url!, "address") },
      { label: "Open in browser", icon: ic.externalLink, onSelect: () => a.openExternal(n.url!) },
    ] : []),
    { label: "Remove from Explore", icon: ic.trash, kbd: "Del", danger: true, onSelect: () => a.remove([n]) },
  ];
}
