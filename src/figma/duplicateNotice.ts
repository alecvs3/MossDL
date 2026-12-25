// One message per user action about links that were already in Downloads, however many there were.
import { revealInFolder, useAsOtherHost, type Task } from "../api";
import { tr } from "../lib/i18nBridge";
import { hostName } from "../lib/otherHosts";
import { emitLog } from "../lib/telemetry";
import { summarizeDuplicates, type KnownDownload } from "./duplicateSummary";
import { toast } from "./ui/Toasts";

let open = 0;
let known: KnownDownload[] = [];
let show: (ids: string[]) => void = () => undefined;

/** The window that can bring downloads into view. */
export function setShowDownloads(handler: (ids: string[]) => void): void {
  show = handler;
}

/** Everything added until the returned function runs is one action. Actions may overlap. */
export function beginAdding(): () => void {
  open += 1;
  return () => {
    open -= 1;
    if (open) return;
    const found = known;
    known = [];
    if (found.length) announce(found);
  };
}

export async function asOneAction<T>(run: () => Promise<T>): Promise<T> {
  const done = beginAdding();
  try {
    return await run();
  } finally {
    done();
  }
}

/** `again` adds the same link once more, next to the download that has it. */
export function noteDuplicate(task: Task, again: () => unknown): void {
  if (task.duplicate) known.push({ task, again });
}

function announce(found: KnownDownload[]): void {
  const { message, path, ids, again } = summarizeDuplicates(found);
  toast(message, {
    duration: 8000,
    action: path
      ? { label: tr("shellExt.showInFolder", "Show in folder"), run: () => void revealInFolder(path).catch(cannot("Could not show a file")) }
      : { label: tr("routesExt.show", "Show"), run: () => show(ids) },
    also: again && {
      label: path ? tr("shellExt.dupDownloadAgain", "Download again") : tr("shellExt.addUrlAddAnyway", "Add anyway"),
      run: () => void asOneAction(() => Promise.allSettled(again.map((run) => run()))),
    },
  });
}

/** The new download has the name and size of a stopped one: offer to make it that one's other host. */
export function suggestSameFile(task: Task): void {
  const same = task.same_file;
  if (!same) return;
  toast(tr("shellExt.dupSameFile", "Same name and size as a download from {{host}}: {{name}}", { host: hostName(same.host), name: same.name }), {
    duration: 8000,
    action: {
      label: tr("shellExt.dupUseAsBackup", "Use as backup host"),
      run: () => joinAsOtherHost(task.id, same.task_id),
    },
  });
}

export function joinAsOtherHost(id: string, into: string): void {
  void useAsOtherHost(id, into).catch(cannot("Could not join two downloads"));
}

const cannot = (what: string) => (error: unknown) => {
  void emitLog("WARNING", "ui:downloads", what, {}, error);
  toast(error instanceof Error ? error.message : String(error), { tone: "danger" });
};
