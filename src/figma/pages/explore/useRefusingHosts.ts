import { useEffect, useMemo, useState } from "react";
import { hostsRefusing, type RefusingHost } from "../../../api";
import { emitLog } from "../../../lib/telemetry";
import type { DownloadWithHistory } from "../../types";
import type { ExploreNode } from "./exploreModel";
import { mirrorHosts } from "./exploreRefusing";

/** Mirror hosts that ask for a check or a pause right now, as the engine knows them. */
export function useRefusingHosts(tree: ExploreNode[], downloads: DownloadWithHistory[], active: boolean) {
  const [refusing, setRefusing] = useState<Record<string, RefusingHost>>({});
  const [asks, setAsks] = useState(0);
  const hosts = useMemo(() => mirrorHosts(tree).join(" "), [tree]);
  // A download that starts or stops waiting is when a host's answer changes.
  const stopped = useMemo(() => downloads.filter((d) => d.status === "needs_user" || d.status === "error" || d.waitCode)
    .map((d) => `${d.id}:${d.status}:${d.waitCode ?? ""}:${d.user_challenge?.solver_active === true}`).join(" "), [downloads]);

  useEffect(() => {
    if (!active || !hosts) return;
    let current = true;
    let timer: number | undefined;
    hostsRefusing(hosts.split(" "))
      .then((found) => {
        if (!current) return;
        setRefusing(found);
        const ends = Object.values(found).flatMap((host) => (host.until ? [host.until * 1000 - Date.now()] : []));
        // The first pause to end brings its rows back.
        if (ends.length) timer = window.setTimeout(() => setAsks((n) => n + 1), Math.max(1000, Math.min(...ends) + 500));
      })
      .catch((error: unknown) => void emitLog("WARNING", "ui:explore", "Could not ask which hosts want a pause", {}, error));
    return () => { current = false; window.clearTimeout(timer); };
  }, [active, hosts, stopped, asks]);

  return refusing;
}
