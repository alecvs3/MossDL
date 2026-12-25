// Several links behind one followed button. The engine decides whether they are the parts of one
// file (`is_multipart`); then they sit in one folder, else each is a row of its own.
import type { MatrixElement, ShortlinkResolutionResult } from "../../../api";
import { displayKind, extensionOf } from "../../../lib/fileKinds.ts";
import type { ExploreNode } from "./exploreModel.ts";

export const isPackage = (parts: MatrixElement[]): boolean => parts.length > 1 && parts.every((part) => part.is_multipart);

/** Rows for the links found behind `button`, which keep its page (for the referring page and passwords). */
export function partRows(buttonId: string, button: MatrixElement, crawlId: string, parts: MatrixElement[], match?: number): ExploreNode[] {
  return parts.map((part, i) => {
    const name = part.filename_hint ?? "";
    return {
      id: `${buttonId}/part:${i + 1}`, type: name ? "file" : "link", label: name || part.target_url.replace(/^https?:\/\/(www\.)?/, ""),
      url: part.target_url, host: part.host, match, sizeText: part.size_hint || undefined,
      kind: name ? displayKind(part.file_kind) : undefined, ext: extensionOf(name), followable: !name,
      children: [], origin: { kind: "matrix", element: { ...part, found_on: button.found_on }, crawlId },
    };
  });
}

/** A followed button with everything it led to. */
export function withParts(button: ExploreNode, found: ShortlinkResolutionResult): ExploreNode {
  if (button.origin.kind !== "matrix" || !found.parts) return button;
  const { element, crawlId } = button.origin;
  const rows = partRows(button.id, element, crawlId, found.parts, button.match);
  const count = `${rows.length} ${isPackage(found.parts) ? "parts" : "separate links"}`;
  const children: ExploreNode[] = isPackage(found.parts) ? [{
    id: `${button.id}/parts`, type: "folder", label: found.parts[0].package_name || rows[0].label, sub: count, host: rows[0].host,
    kind: "archives", match: button.match, openByDefault: true, children: rows, origin: { kind: "none" },
  }] : rows;
  return { ...button, children, followable: false, terminalReason: undefined, busy: undefined, openByDefault: true, tag: { tone: "ok", text: count } };
}
