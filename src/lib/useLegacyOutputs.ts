import { useEffect, useState } from "react";
import { listArchiveJobs, type Task } from "../api";
import { completedOutputs, finishedExtraction } from "./extractionFolders";
import { toast } from "../figma/ui/Toasts";

/** One native read for legacy completions, independent of snapshot tick frequency. */
export function useLegacyOutputs(tasks: Task[], history: Task[]) {
  const [outputs, setOutputs] = useState(new Map<string, string>());
  const ids = [...tasks, ...history].filter(t => finishedExtraction(t) && !t.stage_detail?.output_directory)
    .map(t => t.id).sort().join(",");
  useEffect(() => {
    if (!ids) return;
    let active = true;
    void listArchiveJobs().then(jobs => {
      if (active) setOutputs(completedOutputs(jobs));
    }, () => {
      if (active) toast("Could not load extracted folder locations", { tone: "danger" });
    });
    return () => { active = false; };
  }, [ids]);
  return outputs;
}
