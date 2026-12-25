// A mirror whose host wants a check or a pause right now is shown a little greyer, with a short reason. It stays selectable.
import type { RefusingHost } from "../../../api";
import type { ExploreNode } from "./exploreModel";

export const REFUSING_KEY = {
  captcha: "downloads.status.captcha",
  browser: "downloads.status.needsYou",
  sign_in: "errors.failure.login.title",
  cooldown: "errors.queueWait.host_cooldown",
} as const satisfies Record<RefusingHost["why"], string>;

const isMirror = (n: ExploreNode) => n.origin.kind === "matrix" && Boolean(n.origin.element.mirrors?.length) && Boolean(n.host);

export function mirrorHosts(tree: ExploreNode[]): string[] {
  const hosts = new Set<string>();
  const visit = (n: ExploreNode) => {
    if (isMirror(n)) hosts.add(n.host!);
    n.children.forEach(visit);
  };
  tree.forEach(visit);
  return [...hosts].sort();
}

export function refusingWhy(n: ExploreNode, refusing: Record<string, RefusingHost>): RefusingHost["why"] | undefined {
  return isMirror(n) ? refusing[n.host!]?.why : undefined;
}
