import { switchTaskHost } from "../api";
import { tr } from "../lib/i18nBridge";
import { hostName, otherHosts } from "../lib/otherHosts";
import { emitLog } from "../lib/telemetry";
import type { DownloadWithHistory } from "./types";
import { toast } from "./ui/Toasts";

/** Continue the stopped downloads among these from another host. */
export async function switchHost(tasks: DownloadWithHistory[], host: string): Promise<void> {
  const stopped = tasks.filter((d) => otherHosts(d).includes(host));
  const results = await Promise.allSettled(stopped.map((d) => switchTaskHost(d.id, host)));
  const failed = results.filter((result) => result.status === "rejected");
  if (!failed.length) return;
  void emitLog("WARNING", "ui:downloads", "Could not switch to another host", { host, failed: failed.length }, failed[0].reason);
  toast(tr("shellExt.useHostFailed", "Couldn't switch to {{host}}.", { host: hostName(host) }), { tone: "danger" });
}
